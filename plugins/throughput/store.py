"""Pure hermes-llm per-minute token throughput store & pacing client.

Reads per-minute token series (`tokens_io`, `tokens_cache`, and per-model minutes) from `hermes-llm`
(`/v1/stats/throughput-store/*`), densifies sparse ledger minutes from the earliest observed `hermes-llm`
minute forward, normalizes reporter hostnames (mapping generic pool tokens `worker-pool` / `worker` /
`unknown` to `unattributed`), and reads/updates operator pacing via `/admin/v1/pacing` + `/v1/router/status`.
Session metrics (`sess_in`, `sess_out`) return no rows so `series.build` emits valid `null` series keys
for `desktop-plugins/throughput`.
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping, Optional

DEFAULT_HERMES_LLM_URL = "http://127.0.0.1:8765"
RETENTION_S = 8 * 24 * 3600
RESERVED_MODELS = ("other", "unreported")
MODEL_KINDS = ("tokens_io", "tokens_cache")
GENERIC_POOL_HOSTS = frozenset({"", "unknown", "worker", "worker-pool", "unattributed"})

_LLM_PROBE_TTL_S = 30.0
_LLM_HORIZON_TTL_S = 60.0
_llm_probe_lock = threading.Lock()
_llm_probe_cache: dict[str, tuple[float, bool]] = {}
_llm_horizon_cache: dict[str, tuple[float, Optional[int], set[tuple[str, str]]]] = {}


def minute_of(t: float) -> int:
    return int(t // 60) * 60


def model_name(model: Any) -> str:
    """Normalize blank model names; preserve wire overflow buckets `other` and `unreported`."""
    return str(model).strip()[:128] or "unknown"


def hermes_root() -> Path:
    try:
        from hermes_constants import get_default_hermes_root
        return Path(get_default_hermes_root())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def series_path(root: Path) -> Path:
    return Path(root) / "cache" / "throughput" / "series.sqlite"


def eligible_process(argv: Optional[list[str]] = None, env: Optional[Mapping[str, str]] = None) -> bool:
    """Long-lived server processes only: `hermes gateway`, `hermes serve`, `hermes dashboard`."""
    argv = list(sys.argv if argv is None else argv)
    env = os.environ if env is None else env
    if (
        env.get("HERMES_KANBAN_TASK")
        or env.get("HERMES_KANBAN_WORKER_TASK")
        or env.get("HERMES_CONTROL_PLANE_RUN_ID")
        or env.get("HERMES_WORKER_RUN_ID")
        or env.get("HERMES_VETTER_RUN")
        or "--idle-exit" in argv
    ):
        return False
    hermes_home = str(env.get("HERMES_HOME") or "").replace("\\", "/")
    if "/hermes-worker/work/" in hermes_home or "/hermes-work/" in hermes_home:
        return False
    role = next((a for a in argv[1:] if not a.startswith("-")), "")
    return role in ("gateway", "serve", "dashboard")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _NoRedirectHandler(),
)


def _normalize_hermes_llm_url(raw: str) -> str:
    s = str(raw or "").strip()
    u = urllib.parse.urlsplit(s)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError(f"Invalid HERMES_LLM_URL: {raw!r}")
    try:
        _ = u.port
    except ValueError as exc:
        raise ValueError(f"Invalid HERMES_LLM_URL port: {raw!r}") from exc
    path = u.path.rstrip("/")
    if path == "/v1" or path.endswith("/v1"):
        path = path[:-3]
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path, "", "")).rstrip("/")


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _normalize_llm_gateway(raw: str) -> str:
    g = str(raw or "").strip()
    if g.startswith("hub:gw:"):
        g = g[len("hub:gw:"):]
    if "." in g and not _is_ip_literal(g):
        g = g.split(".", 1)[0]
    if g.startswith("hermes-") and len(g) > len("hermes-"):
        g = g[len("hermes-"):]
    if not g or g.lower() in GENERIC_POOL_HOSTS:
        return "unattributed"
    return g


def local_name(_store: Any = None, reg: Optional[Mapping[str, Any]] = None) -> str:
    me = (reg or {}).get("me") if isinstance(reg, Mapping) else None
    if me:
        return str(me)
    host = socket.gethostname().split(".")[0]
    norm = _normalize_llm_gateway(host)
    return "local" if norm == "unattributed" else norm


def _hermes_llm_token() -> str:
    tok = os.environ.get("HERMES_LLM_TOKEN", "").strip()
    if tok:
        return tok
    try:
        return (Path.home() / ".config" / "hermes-llm" / "token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _explicit_hermes_llm_url() -> Optional[str]:
    if os.environ.get("HERMES_THROUGHPUT_USE_HERMES_LLM", "").strip() == "0":
        return None
    raw = os.environ.get("HERMES_LLM_URL", "").strip()
    if raw:
        try:
            return _normalize_hermes_llm_url(raw)
        except ValueError:
            return None
    if os.environ.get("HERMES_THROUGHPUT_USE_HERMES_LLM", "").strip() == "1":
        return DEFAULT_HERMES_LLM_URL
    return None


def resolve_hermes_llm_url() -> str:
    raw = os.environ.get("HERMES_LLM_URL", "").strip()
    return _normalize_hermes_llm_url(raw) if raw else DEFAULT_HERMES_LLM_URL


def active_hermes_llm_url() -> Optional[str]:
    explicit = _explicit_hermes_llm_url()
    if explicit is not None:
        return explicit
    if os.environ.get("HERMES_THROUGHPUT_USE_HERMES_LLM", "").strip() == "0" or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    return DEFAULT_HERMES_LLM_URL if _probe_hermes_llm(DEFAULT_HERMES_LLM_URL) else None


def _open_llm_url(req: urllib.request.Request, timeout: float):
    if getattr(urllib.request.urlopen, "__module__", "") == "urllib.request":
        return _NO_REDIRECT_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _hermes_llm_request(base_url: str, method: str, endpoint: str, *, payload: Optional[dict[str, Any]] = None,
                        params: Optional[dict[str, Any]] = None, timeout: float = 5.0) -> Any:
    norm_base = _normalize_hermes_llm_url(base_url)
    url = f"{norm_base}{endpoint}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    headers = {"Accept": "application/json"}
    tok = _hermes_llm_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with _open_llm_url(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8")) if raw else {}


def _clear_llm_caches(base_url: Optional[str] = None) -> None:
    with _llm_probe_lock:
        if base_url is None:
            _llm_probe_cache.clear()
            _llm_horizon_cache.clear()
        else:
            key = base_url.rstrip("/")
            _llm_probe_cache.pop(key, None)
            _llm_horizon_cache.pop(key, None)


def _is_token_metric(metric: str) -> bool:
    return metric in ("tokens_io", "tokens_cache") or metric.startswith(("tokens_io:", "tokens_cache:"))


def _resolve_llm_horizon(base_url: str, ref_until: int) -> tuple[Optional[int], set[tuple[str, str]]]:
    """Return `(first_llm_minute, reporting_token_pairs)` cached for 60 s per base_url."""
    key = _normalize_hermes_llm_url(base_url)
    now_m = time.monotonic()
    with _llm_probe_lock:
        hit = _llm_horizon_cache.get(key)
        if hit is not None and now_m - hit[0] < _LLM_HORIZON_TTL_S:
            return hit[1], set(hit[2])
    cutoff = int(ref_until) - RETENTION_S
    rep_res = _hermes_llm_request(key, "GET", "/v1/stats/throughput-store/reporters", params={"cutoff": cutoff})
    token_reps = {
        (_normalize_llm_gateway(g), str(m))
        for g, m in rep_res.get("reporters", [])
        if _is_token_metric(str(m))
    }
    first_min: Optional[int] = None
    if token_reps:
        scan_since = (cutoff // 3600) * 3600
        scan_until = ((int(ref_until) + 3599) // 3600) * 3600
        if scan_until > scan_since:
            h_res = _hermes_llm_request(
                key, "GET", "/v1/stats/throughput-store/bucketed-sampled",
                params={"since": scan_since, "until": scan_until, "bucket_s": 3600},
            )
            min_h = min(
                (int(b) for _g, m, b, _tot, samp in h_res.get("rows", [])
                 if _is_token_metric(str(m)) and samp and int(b) >= 0),
                default=None,
            )
            if min_h is not None:
                h_lo = scan_since + min_h * 3600
                m_res = _hermes_llm_request(
                    key, "GET", "/v1/stats/throughput-store/bucketed-sampled",
                    params={"since": h_lo, "until": h_lo + 3600, "bucket_s": 60},
                )
                min_m = min(
                    (int(b) for _g, m, b, _tot, samp in m_res.get("rows", [])
                     if _is_token_metric(str(m)) and samp and 0 <= int(b) < 60),
                    default=None,
                )
                first_min = (h_lo + min_m * 60) if min_m is not None else h_lo
    with _llm_probe_lock:
        _llm_horizon_cache[key] = (time.monotonic(), first_min, set(token_reps))
    return first_min, token_reps


def _probe_hermes_llm(base_url: str = DEFAULT_HERMES_LLM_URL) -> bool:
    key = base_url.rstrip("/")
    now = time.monotonic()
    with _llm_probe_lock:
        hit = _llm_probe_cache.get(key)
        if hit is not None and now - hit[0] < _LLM_PROBE_TTL_S:
            return hit[1]
    ok = False
    try:
        res = _hermes_llm_request(key, "GET", "/healthz", timeout=0.5)
        ok = isinstance(res, dict) and bool(res.get("ok"))
    except Exception:
        ok = False
    with _llm_probe_lock:
        _llm_probe_cache[key] = (time.monotonic(), ok)
    return ok


def get_router_status(base_url: Optional[str] = None, timeout: float = 1.5) -> Optional[dict[str, Any]]:
    url = base_url or active_hermes_llm_url()
    if url is None:
        return None
    try:
        res = _hermes_llm_request(url, "GET", "/v1/router/status", timeout=timeout)
        return res if isinstance(res, dict) else None
    except Exception:
        return None


def get_vault_accounts(base_url: Optional[str] = None, timeout: float = 1.5) -> Optional[list[dict[str, Any]]]:
    url = base_url or active_hermes_llm_url()
    if url is None:
        return None
    try:
        res = _hermes_llm_request(url, "GET", "/admin/v1/accounts", timeout=timeout)
        accts = res.get("accounts") if isinstance(res, dict) else None
        return [a for a in accts if isinstance(a, dict)] if isinstance(accts, list) else None
    except Exception:
        return None


def get_pacing(base_url: Optional[str] = None, timeout: float = 1.5) -> Optional[dict[str, Any]]:
    url = base_url or active_hermes_llm_url()
    if url is None:
        return None
    try:
        res = _hermes_llm_request(url, "GET", "/admin/v1/pacing", timeout=timeout)
        if isinstance(res, dict) and "mode" in res:
            return res
    except Exception:
        pass
    st = get_router_status(url, timeout=timeout)
    pacing = (st or {}).get("pacing")
    return pacing if isinstance(pacing, dict) else None


def put_pacing(payload: dict[str, Any], *, base_url: Optional[str] = None, timeout: float = 1.5) -> Optional[dict[str, Any]]:
    url = base_url or active_hermes_llm_url()
    if url is None:
        return None
    try:
        res = _hermes_llm_request(url, "PUT", "/admin/v1/pacing", payload=payload, timeout=timeout)
        return res if isinstance(res, dict) else None
    except Exception:
        return None


def mirror_pacing(payload: dict[str, Any]) -> bool:
    """Update operator pacing/throttle/burst policy on hermes-llm `PUT /admin/v1/pacing`."""
    return put_pacing(payload) is not None


def pacing_for_cap(cap_per_min: Optional[float], *, pacing_off: bool = False) -> dict[str, Any]:
    if cap_per_min is None:
        return {"mode": "unlimited" if pacing_off else "auto_budget"}
    if cap_per_min <= 0:
        return {"mode": "pause_background", "manual_tok_per_min": 0}
    return {"mode": "manual_cap", "manual_tok_per_min": max(1, int(round(float(cap_per_min))))}


def pacing_for_throttle(percent: float, *, pacing_off: bool = False,
                        ref_per_s: Optional[float] = None) -> dict[str, Any]:
    if percent >= 100:
        return {"mode": "pause_background"}
    if percent <= 0:
        return {"mode": "unlimited" if pacing_off else "auto_budget"}
    if ref_per_s and ref_per_s > 0:
        tpm = max(1, int(round((1.0 - float(percent) / 100.0) * float(ref_per_s) * 60.0)))
        return {"mode": "manual_cap", "manual_tok_per_min": tpm}
    return {"mode": "auto_budget"}


SUBSCRIPTION_POOLS = ("anthropic", "openai-codex", "xai-oauth")


def parse_iso_epoch(val: Any) -> Optional[float]:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val) if val == val else None
    if not isinstance(val, str) or not val.strip():
        return None
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def provider_of_model(model: str) -> Optional[str]:
    m = str(model or "").strip().lower()
    if not m or m in ("other", "unreported", "unknown"):
        return None
    if "/" in m:
        pfx, rest = m.split("/", 1)
        if pfx in ("anthropic", "claude"):
            return "anthropic"
        if pfx in ("openai", "codex"):
            return "openai-codex"
        if pfx in ("x-ai", "xai"):
            return "xai-oauth"
        if pfx in ("google", "gemini"):
            return "gemini"
        m = rest
    if m.startswith(("claude", "opus", "sonnet", "haiku", "fable")):
        return "anthropic"
    if m.startswith(("gpt-", "o1", "o3", "o4", "codex")):
        return "openai-codex"
    if m.startswith("grok"):
        return "xai-oauth"
    if m.startswith("gemini"):
        return "gemini"
    return None


def reference_rate_per_s(store: Any, now: float) -> float:
    """Peak 15-min `tokens_io` rate (tok/s) over trailing 24h from `hermes-llm`, defaulting to 1000.0 tok/s."""
    try:
        until = (int(now) // 60) * 60
        sums = store.bucketed(until - 86400, until, 900)
        by_bucket: dict[int, float] = {}
        for (_gw, metric), arr in sums.items():
            if metric != "tokens_io":
                continue
            for idx, val in enumerate(arr):
                if val is not None and val > 0:
                    by_bucket[idx] = by_bucket.get(idx, 0.0) + float(val)
        if by_bucket:
            peak = max(by_bucket.values()) / 900.0
            if peak > 0:
                return round(peak, 2)
    except Exception:
        pass
    return 1000.0


def pools_from_hermes_llm(accounts: Optional[list[dict[str, Any]]], st_body: Optional[dict[str, Any]],
                          pacing_mode: str) -> list[dict[str, Any]]:
    pools_out: list[dict[str, Any]] = []
    if accounts:
        by_prov: dict[str, list[dict[str, Any]]] = {}
        for a in accounts:
            if not isinstance(a, dict) or a.get("status") == "archived":
                continue
            prov = str(a.get("provider") or "").strip().lower()
            if prov in SUBSCRIPTION_POOLS:
                by_prov.setdefault(prov, []).append(a)
        for prov in SUBSCRIPTION_POOLS:
            rows = by_prov.get(prov)
            if not rows:
                continue
            total = len(rows)
            exhausted = 0
            rem_sum = 0.0
            tpm_sum = 0.0
            next_resets: list[float] = []
            for a in rows:
                status = str(a.get("status") or "active")
                q = a.get("quota_snapshot") if isinstance(a.get("quota_snapshot"), dict) else {}
                r7, r5 = q.get("remaining_7d_pct"), q.get("remaining_5h_pct")
                rem_pct = float(r7) if isinstance(r7, (int, float)) else (100.0 if status == "active" else 0.0)
                is_exh = (
                    status in ("cooldown", "paused", "needs_reauth")
                    or (isinstance(r7, (int, float)) and r7 <= 0)
                    or (isinstance(r5, (int, float)) and r5 <= 0)
                )
                if is_exh:
                    exhausted += 1
                else:
                    rem_sum += max(0.0, min(100.0, rem_pct))
                tpm = a.get("tok_per_min")
                if isinstance(tpm, (int, float)) and tpm > 0:
                    tpm_sum += float(tpm)
                for rk in ("resets_7d_at", "resets_5h_at", "cooldown_until", "paused_until"):
                    ts = parse_iso_epoch(q.get(rk) if rk.startswith("resets_") else a.get(rk))
                    if ts is not None:
                        next_resets.append(ts)
            runway_s = round((rem_sum / 100.0 * 50_000_000.0) / (tpm_sum / 60.0)) if tpm_sum > 0 and rem_sum > 0 else None
            pools_out.append({
                "provider": prov, "accounts": total, "exhausted": exhausted, "remaining_pct": round(rem_sum, 1),
                "runway_s": runway_s, "next_reset_at": min(next_resets) if next_resets else None,
                "pacing": "held" if (exhausted >= total or pacing_mode == "pause_background") else "ok",
            })
        return pools_out

    provs = (st_body or {}).get("providers") if isinstance(st_body, dict) else None
    if isinstance(provs, dict):
        for prov in SUBSCRIPTION_POOLS:
            info = provs.get(prov)
            if not isinstance(info, dict) or int(info.get("total") or 0) <= 0:
                continue
            total = int(info["total"])
            active = max(0, min(total, int(info.get("active") or 0)))
            max_hr = info.get("max_headroom")
            rem = round(float(max_hr) * 100.0 * active, 1) if isinstance(max_hr, (int, float)) else float(active * 100)
            pools_out.append({
                "provider": prov, "accounts": total, "exhausted": total - active, "remaining_pct": rem,
                "runway_s": None, "next_reset_at": None,
                "pacing": "held" if (active == 0 or pacing_mode == "pause_background") else "ok",
            })
    return pools_out


def burst_from_pacing(pacing: Mapping[str, Any], now: float) -> Optional[dict[str, Any]]:
    if pacing.get("mode") != "burst":
        return None
    factor = pacing.get("burst_multiplier")
    until = parse_iso_epoch(pacing.get("burst_until"))
    if not isinstance(factor, (int, float)) or factor <= 1.0 or until is None or until <= now:
        return None
    set_at = parse_iso_epoch(pacing.get("updated_at")) or pacing.get("set_at") or now
    return {"active": True, "factor": float(factor), "until": until, "remaining_s": max(0.0, until - now), "set_at": float(set_at)}


def provider_history(store: Any, now: float) -> dict[str, Any]:
    until = (int(now) // 3600) * 3600
    since = until - 7 * 86400
    n = (until - since) // 3600
    t_arr = [since + i * 3600 for i in range(n)]
    mins = store.model_minutes(since, until)
    per_prov: dict[str, list[float]] = {}
    for model, per_m in (mins.get("tokens_io") or {}).items():
        prov = provider_of_model(model)
        if prov is None:
            continue
        buckets = per_prov.setdefault(prov, [0.0] * n)
        for minute, val in per_m.items():
            if since <= minute < until and val > 0:
                buckets[(minute - since) // 3600] += float(val)
    providers: dict[str, dict[str, list[float]]] = {}
    for prov, buckets in sorted(per_prov.items()):
        cum, running = [], 0.0
        for v in buckets:
            running += v
            cum.append(round(running, 1))
        providers[prov] = {"rate": [round(v / 3600.0, 2) for v in buckets], "cumulative": cum}
    return {"since": since, "until": until, "bucket_s": 3600, "t": t_arr, "providers": providers}


def build_budget_overview(pacing: Mapping[str, Any], st_body: Optional[dict[str, Any]],
                          accounts: Optional[list[dict[str, Any]]], history_fn: Any, *,
                          now: float, factor: Optional[float] = None, hours: Optional[float] = None,
                          projection_only: bool = False) -> dict[str, Any]:
    rates = ((st_body or {}).get("summary") or {}).get("rates") or {}
    global_rate_s = round(float(rates["io_tok_per_min_1m"]) / 60.0, 2) if isinstance(rates.get("io_tok_per_min_1m"), (int, float)) else 0.0
    computed_at = parse_iso_epoch(pacing.get("updated_at")) or now
    burst = burst_from_pacing(pacing, now)
    pools: dict[str, dict[str, Any]] = {}
    for row in pools_from_hermes_llm(accounts, st_body, str(pacing.get("mode") or "auto_budget")):
        rem_tok = round(float(row["remaining_pct"]) / 100.0 * 50_000_000.0, 1)
        rate_s = round(rem_tok / float(row["runway_s"]), 2) if row.get("runway_s") else 0.0
        pools[row["provider"]] = {
            "accounts": row["accounts"], "rate_tokens_per_s": rate_s,
            "remaining_tokens": rem_tok, "at_reserve": row["pacing"] == "held",
        }
    projection = None
    if factor is not None and hours is not None:
        dur_s = hours * 3600.0
        proj_pools: dict[str, dict[str, Any]] = {}
        for prov, info in pools.items():
            r_now = float(info.get("rate_tokens_per_s") or 0.0)
            extra = max(0.0, (factor - 1.0) * r_now * dur_s)
            rem = float(info.get("remaining_tokens") or 0.0)
            proj_pools[prov] = {
                "rate_now": r_now if r_now > 0 else None,
                "rate_after": round(max(0.0, (rem - factor * r_now * dur_s) / max(3600.0, 7 * 86400.0 - dur_s)), 2) if r_now > 0 else None,
                "extra_tokens": round(extra, 1), "earlier_s": round(extra / r_now, 1) if r_now > 0 else None,
                "exhausts_during_burst_at": (now + rem / (factor * r_now)) if (r_now > 0 and factor * r_now * dur_s >= rem) else None,
                "exceeds_5h_cap": False, "rate_cap_5h": None,
            }
        projection = {"factor": factor, "hours": hours, "pools": proj_pools}
    if projection_only:
        return {"now": now, "computed_at": computed_at, "burst": burst, "projection": projection}
    return {
        "now": now, "computed_at": computed_at, "margin_s": 0, "global_rate_tokens_per_s": global_rate_s,
        "pools": pools, "events": [], "curve": {}, "history": history_fn(), "burst": burst, "projection": projection,
    }


# --- Aurora CP helper loaders (shared with cards.py, spend_api.py, sweeper_series.py, value_store.py) ---
_AURORA_GUARD: Optional[dict[str, Any]] = None
_B5_CONFIG_HELPER: Optional[dict[str, Any]] = None


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


def _aurora_guard() -> dict[str, Any]:
    global _AURORA_GUARD
    if _AURORA_GUARD is None:
        _AURORA_GUARD = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "aurora_cp.py"))
    return _AURORA_GUARD


def _aurora_throughput_config(path: Path) -> Optional[tuple[str, str, str]]:
    global _B5_CONFIG_HELPER
    if _B5_CONFIG_HELPER is None:
        _B5_CONFIG_HELPER = _load_helper_vars(Path(__file__).with_name("pg_bridge.py"))
    relative = "cache/throughput/series.sqlite"
    cfg = _B5_CONFIG_HELPER["config"](path, relative, "HERMES_AURORA_THROUGHPUT", require_token=True)
    if cfg is None:
        raise RuntimeError("Aurora throughput configuration required")
    namespace = os.environ.get("HERMES_AURORA_STORE_NAMESPACE", "").strip() or _B5_CONFIG_HELPER["namespace"](path, relative)
    return cfg[0], cfg[1], namespace


def _cp_request(base_url: str, token: str, method: str, endpoint: str, payload=None, params=None, timeout: float = 15.0):
    return _aurora_guard()["request_json"](
        base_url,
        token,
        method,
        endpoint,
        params=params,
        body=payload,
        timeout=timeout,
    )


class Store:
    """Pure hermes-llm token series reader (no `/v1/stores/throughput/*` calls)."""

    def __init__(self, path: Optional[Path] = None, *, base_url: Optional[str] = None):
        self.path = Path(path) if path is not None else series_path(hermes_root())
        self._explicit_base_url = _normalize_hermes_llm_url(base_url) if base_url else None
        has_env_llm = self._explicit_base_url is not None or (
            _explicit_hermes_llm_url() is not None and bool(os.environ.get("HERMES_LLM_URL", "").strip())
        )
        try:
            self._aurora = _aurora_throughput_config(self.path)
        except RuntimeError:
            if not has_env_llm:
                raise
            self._aurora = None
        if self._aurora is None and not has_env_llm:
            raise RuntimeError("Aurora throughput configuration required")

    def _hermes_llm_url(self) -> Optional[str]:
        if self._explicit_base_url is not None:
            return self._explicit_base_url
        return active_hermes_llm_url()

    def reporters(self, now: float) -> set[tuple[str, str]]:
        """`(gateway, metric)` token pairs recorded in `hermes-llm` within the retention window."""
        llm_url = self._hermes_llm_url()
        if llm_url is None:
            return set()
        cutoff = int(now) - RETENTION_S
        try:
            llm_res = _hermes_llm_request(llm_url, "GET", "/v1/stats/throughput-store/reporters",
                                          params={"cutoff": cutoff})
            return {
                (_normalize_llm_gateway(g), str(m))
                for g, m in llm_res.get("reporters", [])
                if _is_token_metric(str(m))
            }
        except Exception:
            _clear_llm_caches(llm_url)
            return set()

    def bucketed(self, since: int, until: int, bucket_s: int) -> dict[tuple[str, str], list[Optional[float]]]:
        return self.bucketed_sampled(since, until, bucket_s)[0]

    def bucketed_sampled(self, since: int, until: int, bucket_s: int):
        """`(sums, sampled)` over `[since, until)` from `hermes-llm`, returning `{}` for `sess_in`/`sess_out`."""
        since_i, until_i, bucket_i = int(since), int(until), int(bucket_s)
        n = max(0, (until_i - since_i) // bucket_i)
        bucket_cap = max(1, bucket_i // 60)
        llm_url = self._hermes_llm_url()
        if llm_url is None:
            return {}, {}
        out: dict[tuple[str, str], list[Optional[float]]] = {}
        cover: dict[tuple[str, str], list[int]] = {}
        params = {"since": since_i, "until": until_i, "bucket_s": bucket_i}
        try:
            llm_res = _hermes_llm_request(llm_url, "GET", "/v1/stats/throughput-store/bucketed-sampled",
                                          params=params)
            first_min, token_reps = _resolve_llm_horizon(llm_url, until_i)
            obs_min: Optional[int] = None
            for g, m, b, total, sampled in llm_res.get("rows", []):
                ms = str(m)
                if not _is_token_metric(ms):
                    continue
                gn = _normalize_llm_gateway(g)
                token_reps.add((gn, ms))
                arr = out.setdefault((gn, ms), [None] * n)
                cov = cover.setdefault((gn, ms), [0] * n)
                bi = int(b)
                if 0 <= bi < n and sampled:
                    arr[bi] = (arr[bi] or 0.0) + float(total)
                    cov[bi] = min(bucket_cap, cov[bi] + int(sampled))
                    b_hi = min(until_i, since_i + (bi + 1) * bucket_i)
                    cand = max(since_i + bi * bucket_i, b_hi - cov[bi] * 60)
                    obs_min = cand if obs_min is None else min(obs_min, cand)
            if obs_min is not None and (first_min is None or obs_min < first_min):
                first_min = obs_min
            if first_min is not None and n > 0:
                for pair in token_reps:
                    arr = out.setdefault(pair, [None] * n)
                    cov = cover.setdefault(pair, [0] * n)
                    for bi in range(n):
                        b_lo = since_i + bi * bucket_i
                        b_hi = min(until_i, b_lo + bucket_i)
                        covered_m = max(0, (b_hi - max(b_lo, first_min)) // 60)
                        if covered_m > 0:
                            cov[bi] = max(cov[bi], covered_m)
                            if arr[bi] is None:
                                arr[bi] = 0.0
            return out, cover
        except Exception:
            _clear_llm_caches(llm_url)
            return {}, {}

    def model_minutes(self, since: int, until: int) -> dict:
        """`{kind: {model: {minute: tokens}}}` over `[since, until)` from `hermes-llm`."""
        since_i, until_i = int(since), int(until)
        llm_url = self._hermes_llm_url()
        if llm_url is None:
            return {k: {} for k in MODEL_KINDS}
        params = {"since": since_i, "until": until_i}
        try:
            res = _hermes_llm_request(llm_url, "GET", "/v1/stats/throughput-store/model-minutes", params=params)
            first_min, token_reps = _resolve_llm_horizon(llm_url, until_i)
            kinds = res.get("kinds", {})
            shaped = {
                k: {
                    model_name(model): {int(minute): float(total) for minute, total in mins.items()}
                    for model, mins in kinds.get(k, {}).items()
                }
                for k in MODEL_KINDS
            }
            obs_mins = [m for k in MODEL_KINDS for mins in shaped[k].values() for m in mins]
            if obs_mins:
                earliest_obs = min(obs_mins)
                first_min = earliest_obs if first_min is None else min(first_min, earliest_obs)
            if first_min is not None and (token_reps or obs_mins):
                lo_m = max((since_i // 60) * 60, (first_min // 60) * 60)
                hi_m = (until_i // 60) * 60
                if hi_m > lo_m:
                    for k in MODEL_KINDS:
                        unrep = shaped[k].setdefault("unreported", {})
                        for m in range(lo_m, hi_m, 60):
                            unrep.setdefault(m, 0.0)
            return shaped
        except Exception:
            _clear_llm_caches(llm_url)
            return {k: {} for k in MODEL_KINDS}
