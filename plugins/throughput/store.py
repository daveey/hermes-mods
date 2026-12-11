"""Aurora-only per-minute throughput series (the path identifies the home/namespace).

One row per (gateway, metric, minute). ``value`` is the count in that minute; NULL means the minute was
not sampled (gateway offline, sampler down, a gap too long to spread). A gateway "reports" a metric when it
has any row for it inside the retention window; one that never reported has no rows, and the API returns
``null`` for its whole series rather than zeros.

Counter baselines (``counters``) survive a restart so a short sampler outage is spread over the minutes it
covered instead of being lost.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

DEFAULT_HERMES_LLM_URL = "http://127.0.0.1:8765"
_LLM_PROBE_TTL_S = 30.0
_LLM_HORIZON_TTL_S = 60.0
_llm_probe_lock = threading.Lock()
_llm_probe_cache: dict[str, tuple[float, bool]] = {}
_llm_horizon_cache: dict[str, tuple[float, Optional[int], set[tuple[str, str]]]] = {}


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
    return g or "unattributed"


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


def _clear_llm_caches(base_url: str) -> None:
    key = base_url.rstrip("/")
    with _llm_probe_lock:
        _llm_probe_cache.pop(key, None)
        _llm_horizon_cache.pop(key, None)


def _resolve_llm_horizon(base_url: str, ref_until: int) -> tuple[Optional[int], set[tuple[str, str]]]:
    """Return ``(first_llm_minute, reporting_token_pairs)`` cached for 60 s per base_url."""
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


def mirror_pacing(payload: dict[str, Any]) -> bool:
    """Best-effort mirror of operator throttle/pacing/burst mutations to hermes-llm PUT /admin/v1/pacing."""
    url = _explicit_hermes_llm_url()
    if url is None:
        if os.environ.get("HERMES_THROUGHPUT_USE_HERMES_LLM", "").strip() == "0" or os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        if not _probe_hermes_llm(DEFAULT_HERMES_LLM_URL):
            return False
        url = DEFAULT_HERMES_LLM_URL
    try:
        _hermes_llm_request(url, "PUT", "/admin/v1/pacing", payload=payload, timeout=1.5)
        return True
    except Exception:
        return False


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


def _is_token_metric(metric: str) -> bool:
    return metric in ("tokens_io", "tokens_cache") or metric.startswith(("tokens_io:", "tokens_cache:"))

_AURORA_GUARD: Optional[dict[str, Any]] = None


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


_B5_CONFIG_HELPER: Optional[dict[str, Any]] = None


def _aurora_throughput_config(path: Path) -> Optional[tuple[str, str, str]]:
    # Permanent cutover admission is shared with the other B5 stores; the
    # shared Aurora helper still owns env parsing and the HTTP transport.
    import os
    global _B5_CONFIG_HELPER
    if _B5_CONFIG_HELPER is None:
        _B5_CONFIG_HELPER = _load_helper_vars(Path(__file__).with_name("sqlite_cp.py"))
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

RETENTION_S = 8 * 24 * 3600
SPREAD_MAX_MIN = 5  # a gap of up to this many minutes is spread evenly; longer gaps are stored as missing

def minute_of(t: float) -> int:
    return int(t // 60) * 60


def spread(m_prev: int, m_now: int, delta: Optional[float]) -> list[tuple[int, Optional[float]]]:
    """Rows for the minutes ``[m_prev, m_now)`` that a delta measured between two samples covers.

    One minute: the whole delta. Up to SPREAD_MAX_MIN minutes: split evenly. Longer, or no delta: every
    minute is missing (None), never 0."""
    n = (m_now - m_prev) // 60
    if n <= 0:
        return []
    if delta is None or n > SPREAD_MAX_MIN:
        first = max(m_prev, m_now - RETENTION_S)  # never write gap rows older than the retention window
        return [(m, None) for m in range(first, m_now, 60)]
    return [(m_prev + 60 * i, delta / n) for i in range(n)]


RESERVED_MODELS = ("other", "unreported")
MODEL_KINDS = ("tokens_io", "tokens_cache")
MAX_MODELS = 64  # per reading: a hostile or buggy registry map cannot create unbounded series



def model_name(model) -> str:
    """Normalize blank names; retain the wire's reserved overflow bucket ``other``.

    ``unreported`` is also reserved by the API. Normalization is idempotent because registry
    baselines and stored deltas pass through this helper independently.
    """
    return str(model).strip()[:128] or "unknown"


def apportion(scalar: float, models: Optional[dict]) -> tuple[dict, float]:
    """Split one scalar delta into per-model deltas plus ``unreported``, always summing to ``scalar``.

    The scalar counter is the authority. Models short of it leave the rest as ``unreported``; models above it
    (per-model cumulative churn: a deleted session removes more model tokens than scalar tokens, a reset in
    one counter) are scaled down proportionally, ``unreported`` 0. Missing/empty ``models`` -> all unreported."""
    scalar = max(0.0, float(scalar))
    parts = {m: float(v) for m, v in (models or {}).items() if v and v > 0}
    total = sum(parts.values())
    if total > scalar:
        f = scalar / total if total else 0.0
        return {m: v * f for m, v in parts.items()}, 0.0
    return parts, scalar - total


def counter_delta(prev: float, cur: float) -> float:
    """A monotonic counter's increase; a decrease means the counter was reset (or rows were deleted): 0."""
    d = cur - prev
    return d if d > 0 else 0.0


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        has_env_llm = _explicit_hermes_llm_url() is not None and bool(os.environ.get("HERMES_LLM_URL", "").strip())
        try:
            self._aurora = _aurora_throughput_config(self.path)
        except RuntimeError:
            if not has_env_llm:
                raise
            self._aurora = None
        if self._aurora is None and not has_env_llm:
            raise RuntimeError("Aurora throughput configuration required")

    def _cp_is_default(self) -> bool:
        return "_cp" not in self.__dict__ and getattr(type(self), "_cp", None) is _DEFAULT_STORE_CP

    def _has_cp(self) -> bool:
        return self._aurora is not None or not self._cp_is_default()

    def _hermes_llm_source(self) -> tuple[Optional[str], bool]:
        """Return ``(base_url, explicit)`` when reads should source token series from hermes-llm."""
        explicit = _explicit_hermes_llm_url()
        if explicit is not None:
            return explicit, True
        if (os.environ.get("HERMES_THROUGHPUT_USE_HERMES_LLM", "").strip() == "0"
                or os.environ.get("PYTEST_CURRENT_TEST")
                or not self._cp_is_default()):
            return None, False
        if _probe_hermes_llm(DEFAULT_HERMES_LLM_URL):
            return DEFAULT_HERMES_LLM_URL, False
        return None, False

    def _cp(self, method: str, endpoint: str, *, payload: Optional[dict[str, Any]] = None,
            params: Optional[dict[str, Any]] = None):
        assert self._aurora is not None
        base_url, token, ns = self._aurora
        return _cp_request(
            base_url,
            token,
            method,
            endpoint,
            payload={"namespace": ns, **payload} if payload is not None else None,
            params={"namespace": ns, **params} if params is not None else None,
        )

    # --- writes -------------------------------------------------------------------------------------
    def put(self, gateway: str, metric: str, rows: Iterable[tuple[int, Optional[float]]], *, replace: bool = True):
        """Write minute rows. ``replace=False`` keeps an existing non-NULL value (a gap fill never erases data)."""
        rows = list(rows)
        if not rows:
            return
        self._cp("POST", "/v1/stores/throughput/put", payload={
            "gateway": gateway,
            "metric": metric,
            "rows": [[int(m), v] for m, v in rows],
            "replace": bool(replace),
        })
        return

    def record_delta(self, gateway: str, metric: str, m_prev: int, m_now: int, delta: Optional[float]):
        rows = spread(m_prev, m_now, delta)
        self.put(gateway, metric, [r for r in rows if r[1] is not None])
        self.put(gateway, metric, [r for r in rows if r[1] is None], replace=False)

    def record_models(self, gateway: str, kind: str, m_prev: int, m_now: int, scalar: Optional[float],
                      models: Optional[dict]):
        """Per-model rows for ``[m_prev, m_now)`` next to a scalar delta: ``<kind>:<model>`` rows (non-zero only)
        plus ``<kind>:unreported``, written for every sampled minute (0 included) as the sampled-minute marker of
        the model view. ``scalar`` None (long gap): only missing ``unreported`` rows, never 0. Minutes before
        deployment get no rows: model history starts at deployment."""
        if scalar is None:
            self.record_delta(gateway, f"{kind}:unreported", m_prev, m_now, None)
            return
        normalized = {}
        for key, value in (models or {}).items():
            name = model_name(key)
            normalized[name] = normalized.get(name, 0.0) + value
        parts, unreported = apportion(scalar, normalized)
        unreported += parts.pop("unreported", 0.0)
        for model, v in parts.items():
            self.record_delta(gateway, f"{kind}:{model}", m_prev, m_now, v)
        self.record_delta(gateway, f"{kind}:unreported", m_prev, m_now, unreported)

    def observe_token_counter(self, gateway: str, kind: str, minute: int, value: float, at: Optional[float],
                              models: Optional[dict]):
        """``observe_counter`` for a token scalar plus its per-model cumulative counters (``models`` {model: value};
        None/empty when the machine reports no model map). A model baseline is used only when taken at the scalar's
        previous baseline minute, so a model that is new, came back after being absent, or follows a period without
        a map starts from a baseline (its tokens stay in ``unreported``) instead of a stale cumulative."""
        self._cp("POST", "/v1/stores/throughput/observe-token-counter", payload={
            "gateway": gateway,
            "kind": kind,
            "minute": int(minute),
            "value": float(value),
            "at": at,
            "models": dict(models) if models else None,
        })
        return

    def observe_counter(self, gateway: str, metric: str, minute: int, value: float, at: Optional[float] = None):
        """Feed one cumulative counter reading. The first reading is only a baseline (no row). A reading whose
        report time ``at`` equals the baseline's is stale (the machine stopped reporting): nothing is written now,
        and the gap logic decides on the next fresh reading."""
        self._cp("POST", "/v1/stores/throughput/observe-counter", payload={
            "gateway": gateway,
            "metric": metric,
            "minute": int(minute),
            "value": float(value),
            "at": at,
        })
        return

    def get_meta(self, key: str) -> Optional[str]:
        res = self._cp("GET", f"/v1/stores/throughput/meta/{urllib.parse.quote(key, safe='')}", params={})
        return res.get("value")

    def set_meta(self, key: str, value: str):
        self._cp("PUT", f"/v1/stores/throughput/meta/{urllib.parse.quote(key, safe='')}",
                 payload={"value": str(value)})
        return

    def prune(self, now: float):
        self._cp("POST", "/v1/stores/throughput/prune", payload={"cutoff": int(now) - RETENTION_S})
        return

    # --- reads --------------------------------------------------------------------------------------
    def _cp_optional_read(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self._has_cp():
            return {}
        try:
            res = self._cp("GET", endpoint, params=params)
            return res if isinstance(res, dict) else {}
        except Exception:
            return {}

    def reporters(self, now: float) -> set[tuple[str, str]]:
        """(gateway, metric) pairs with any row in the retention window."""
        cutoff = int(now) - RETENTION_S
        llm_url, _explicit = self._hermes_llm_source()
        if llm_url is not None:
            try:
                llm_res = _hermes_llm_request(llm_url, "GET", "/v1/stats/throughput-store/reporters",
                                              params={"cutoff": cutoff})
                token_reps = {
                    (_normalize_llm_gateway(g), str(m))
                    for g, m in llm_res.get("reporters", [])
                    if _is_token_metric(str(m))
                }
                cp_res = self._cp_optional_read("/v1/stores/throughput/reporters", {"cutoff": cutoff})
                other_reps = {(g, m) for g, m in cp_res.get("reporters", []) if not _is_token_metric(str(m))}
                return token_reps | other_reps
            except Exception:
                _clear_llm_caches(llm_url)
                if not self._has_cp():
                    return set()
        res = self._cp("GET", "/v1/stores/throughput/reporters", params={"cutoff": cutoff})
        return {(g, m) for g, m in res.get("reporters", [])}

    def bucketed(self, since: int, until: int, bucket_s: int) -> dict[tuple[str, str], list[Optional[float]]]:
        """``{(gateway, metric): [sum per bucket]}`` over ``[since, until)``; a bucket with no sampled minute is
        None (missing), a bucket with some sampled minutes sums those."""
        return self.bucketed_sampled(since, until, bucket_s)[0]

    def bucketed_sampled(self, since: int, until: int, bucket_s: int):
        """``(sums, sampled)``: ``bucketed`` plus ``{(gateway, metric): [sampled minutes per bucket]}``, so a
        partly sampled bucket's rate can be its sum over the sampled minutes, not over the whole bucket.

        Aggregation is performed by the control plane (or hermes-llm for token metrics), not a local SQL reader."""
        since_i, until_i, bucket_i = int(since), int(until), int(bucket_s)
        n = max(0, (until_i - since_i) // bucket_i)
        bucket_cap = max(1, bucket_i // 60)
        out: dict[tuple[str, str], list[Optional[float]]] = {}
        cover: dict[tuple[str, str], list[int]] = {}
        params = {"since": since_i, "until": until_i, "bucket_s": bucket_i}
        llm_url, _explicit = self._hermes_llm_source()
        if llm_url is not None:
            try:
                llm_res = _hermes_llm_request(llm_url, "GET", "/v1/stats/throughput-store/bucketed-sampled",
                                              params=params)
                first_min, token_reps = _resolve_llm_horizon(llm_url, until_i)
                cp_res = self._cp_optional_read("/v1/stores/throughput/bucketed-sampled", params)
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
                        cand = since_i + bi * bucket_i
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
                for g, m, b, total, sampled in cp_res.get("rows", []):
                    if _is_token_metric(str(m)):
                        continue
                    arr = out.setdefault((g, m), [None] * n)
                    cov = cover.setdefault((g, m), [0] * n)
                    bi = int(b)
                    if 0 <= bi < n and sampled:
                        arr[bi] = float(total)
                        cov[bi] = int(sampled)
                return out, cover
            except Exception:
                _clear_llm_caches(llm_url)
                out.clear()
                cover.clear()
                if not self._has_cp():
                    return {}, {}
        res = self._cp("GET", "/v1/stores/throughput/bucketed-sampled", params=params)
        for g, m, b, total, sampled in res.get("rows", []):
            arr = out.setdefault((g, m), [None] * n)
            cov = cover.setdefault((g, m), [0] * n)
            if 0 <= b < n and sampled:
                arr[b] = float(total)
                cov[b] = int(sampled)
        return out, cover

    def model_minutes(self, since: int, until: int) -> dict:
        """``{kind: {model: {minute: tokens summed over gateways}}}`` over ``[since, until)`` for the model rows
        (``unreported`` included: it marks the sampled minutes). Minutes where every gateway's row is NULL are
        absent."""
        since_i, until_i = int(since), int(until)
        params = {"since": since_i, "until": until_i}
        llm_url, _explicit = self._hermes_llm_source()
        if llm_url is not None:
            try:
                res = _hermes_llm_request(llm_url, "GET", "/v1/stats/throughput-store/model-minutes", params=params)
                first_min, token_reps = _resolve_llm_horizon(llm_url, until_i)
                kinds = res.get("kinds", {})
                shaped = {
                    k: {
                        model: {int(minute): float(total) for minute, total in mins.items()}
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
                if not self._has_cp():
                    return {k: {} for k in MODEL_KINDS}
        res = self._cp("GET", "/v1/stores/throughput/model-minutes", params=params)
        kinds = res.get("kinds", {})
        return {
            k: {
                model: {int(minute): float(total) for minute, total in mins.items()}
                for model, mins in kinds.get(k, {}).items()
            }
            for k in MODEL_KINDS
        }


_DEFAULT_STORE_CP = Store._cp
