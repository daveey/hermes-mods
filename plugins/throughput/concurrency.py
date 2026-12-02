"""Fleet concurrency guidance tied to live ``pool-llm`` headroom + net positive ``val/Mtok``.

Replaces ad-hoc manual slot oscillation (4 <-> 16 slots by feel) with a deterministic,
hysteresis-damped ``recommended_max_in_progress`` target driven by:
1. Live ``pool-llm`` subscription headroom & route cooldown state (from local ``pool-llm``
   ``/v1/router/status``, ``llm_pacing.json`` v2/runway snapshots, and optional Aurora
   ``/v1/routes/cooldowns``).
2. Trailing Net Product Value per million tokens (``val_per_mtok``) from ``value_series``.
3. Hermes/meta overhead ratio (``overhead_ratio_pct``) so the fleet never scales up to
   churn review/replan/probe/alarm ceremony.
4. Active token throttle & ``slotgate`` allowances.

State is persisted to ``<root>/cache/throughput/concurrency-guidance.json`` on sampler
ticks (``persist=True``) so step damping and deadband hysteresis prevent 4 <-> 16 flapping,
while dashboard API reads pass ``persist=False`` so UI refreshes never accelerate stepping.
"""
from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import runway, throttle

_AURORA_CP_CACHE: Optional[dict[str, Any]] = None
_AURORA_CP_CHECKED = False

GUIDANCE_FILE = "concurrency-guidance.json"
SUBSCRIPTION_PROVIDERS = ("anthropic", "openai-codex", "xai-oauth")

DEFAULT_MIN_SLOTS = 2
DEFAULT_BASE_SLOTS = 6
DEFAULT_MAX_SLOTS = 16

CRITICAL_HEADROOM_PCT = 15.0
LOW_HEADROOM_PCT = 30.0       # aligns with pool-llm BACKGROUND_SHED_THRESHOLD (30%)
EXPAND_HEADROOM_PCT = 40.0
INTERACTIVE_FLOOR_PCT = 20.0  # aligns with pool-llm INTERACTIVE_FLOOR (20%)
HIGH_OVERHEAD_PCT = 75.0
SEVERE_OVERHEAD_PCT = 85.0
MODERATE_OVERHEAD_PCT = 50.0
POSITIVE_VAL_PER_MTOK = 0.5

MAX_STEP_UP = 2
MAX_STEP_DOWN = 2
MAX_STEP_DOWN_CRITICAL = 4
DEADBAND_SLOTS = 1
HYSTERESIS_EXPIRE_S = 1800.0
PACING_STALE_S = 1800.0
HTTP_TIMEOUT_S = 0.5


def guidance_path(root: Path) -> Path:
    return Path(root) / "cache" / "throughput" / GUIDANCE_FILE


def _finite(val: Any) -> Optional[float]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _env_int(name: str, default: int, *, lo: int = 0, hi: int = 64) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, v))


def _probe_pool_llm_http(root: Path, timeout: float = HTTP_TIMEOUT_S) -> Optional[dict[str, Any]]:
    """Query local ``pool-llm`` ``GET /v1/router/status`` when explicitly configured or token exists."""
    base_url = os.environ.get("HERMES_POOL_LLM_URL", "").strip().rstrip("/")
    token_path = Path(root) / "pool-llm" / "serve.token"
    if not base_url and not token_path.is_file():
        return None
    if not base_url:
        port = os.environ.get("HERMES_POOL_LLM_PORT", "8765").strip() or "8765"
        base_url = f"http://127.0.0.1:{port}"
    token = os.environ.get("HERMES_POOL_LLM_TOKEN", "").strip()
    if not token and token_path.is_file():
        try:
            token = token_path.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["x-api-key"] = token
    for path in ("/v1/router/status", "/status"):
        try:
            req = Request(base_url + path, headers=headers)
            with urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and isinstance(data.get("pools"), dict):
                    return data
        except HTTPError as exc:
            if exc.code == 404:
                continue
            break
        except Exception:
            break
    return None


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


def _load_aurora_cp() -> Optional[dict[str, Any]]:
    global _AURORA_CP_CACHE, _AURORA_CP_CHECKED
    if not _AURORA_CP_CHECKED:
        _AURORA_CP_CHECKED = True
        cp_file = Path(__file__).resolve().parents[1] / "aurora_cp.py"
        if cp_file.is_file():
            try:
                _AURORA_CP_CACHE = _load_helper_vars(str(cp_file))
            except Exception:
                _AURORA_CP_CACHE = None
    return _AURORA_CP_CACHE


def _probe_aurora_cooldowns(root: Path, timeout: float = HTTP_TIMEOUT_S) -> Optional[dict[str, Any]]:
    """Optionally read Aurora Control Plane ``/v1/routes/cooldowns`` if Aurora is enabled."""
    if os.environ.get("HERMES_AURORA_COOLDOWNS", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    cp = _load_aurora_cp()
    if cp is None:
        return None
    try:
        cfg = cp["config"](root)
        if cfg is None:
            return None
        return cp["get"](cfg[0], cfg[1], "/v1/routes/cooldowns", timeout=timeout)
    except Exception:
        return None


def _parse_pacing_v2(raw: dict[str, Any], now: float) -> Optional[dict[str, Any]]:
    """Compute per-provider headroom from ``llm_pacing.json`` using ``router_v2``'s exact formula."""
    v2 = raw.get("v2") if isinstance(raw.get("v2"), dict) else {}
    v2_pools = v2.get("pools") if isinstance(v2.get("pools"), dict) else {}
    if not v2_pools:
        return None
    providers_out: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    healthy = 0
    cooled = 0
    total = 0

    provider_names = list(dict.fromkeys((*SUBSCRIPTION_PROVIDERS, *sorted(v2_pools.keys()))))
    for prov in provider_names:
        v2_entry = v2_pools.get(prov)
        if not isinstance(v2_entry, dict):
            continue
        legacy_entry = raw.get(prov) if isinstance(raw.get(prov), dict) else {}
        pace_dict = legacy_entry.get("pace") if isinstance(legacy_entry.get("pace"), dict) else {}
        pace_state = str(pace_dict.get("state") or "unknown").lower()

        read_at = _finite(v2_entry.get("read_at"))
        if read_at is None:
            read_at = _finite(v2.get("computed_at"))
        if read_at is None:
            read_at = _finite(legacy_entry.get("read_at"))
        stale = read_at is None or (now - read_at > PACING_STALE_S)
        if stale:
            continue

        acct_windows: dict[str, dict[str, float]] = {}
        for row in v2_entry.get("accounts") or ():
            if not isinstance(row, dict):
                continue
            aid = str(row.get("id") or "").strip()
            kind = str(row.get("kind") or "").strip()
            used = _finite(row.get("used"))
            if not aid or kind not in ("five_hour", "seven_day") or used is None:
                continue
            acct_windows.setdefault(aid, {})[kind] = max(0.0, min(100.0, used))

        at_reserve = bool(v2_entry.get("at_reserve")) or pace_state == "held"
        if acct_windows:
            scores = [
                (1.0 - w.get("seven_day", 0.0) / 100.0) * (1.0 - w.get("five_hour", 0.0) / 100.0) * 100.0
                for w in acct_windows.values()
            ]
            hr_pct = sum(scores) / len(scores)
            if at_reserve:
                hr_pct = min(hr_pct, INTERACTIVE_FLOOR_PCT)
            weight = float(len(acct_windows))
        elif at_reserve:
            hr_pct = 0.0
            weight = 1.0
        else:
            continue

        total += 1
        is_cooled = at_reserve or pace_state == "held" or hr_pct <= 0.0
        if is_cooled:
            cooled += 1
        else:
            healthy += 1
        weighted_sum += hr_pct * weight
        weight_total += weight
        providers_out[prov] = {
            "headroom_pct": round(hr_pct, 1),
            "accounts": len(acct_windows),
            "at_reserve": at_reserve,
            "pace_state": pace_state,
            "cooled_down": is_cooled,
        }

    if total == 0:
        return None
    fleet_hr = round(weighted_sum / weight_total, 1) if weight_total > 0 else 0.0
    return {
        "headroom_pct": fleet_hr,
        "healthy_routes": healthy,
        "cooled_down_routes": cooled,
        "total_routes": total,
        "providers": providers_out,
        "source": "llm_pacing_v2",
    }


def _parse_runway_pools(pacing_file: Path, now: float) -> Optional[dict[str, Any]]:
    """Fallback headroom reader using ``runway.pools`` (weekly remaining % across accounts)."""
    plist = runway.pools(pacing_file, now)
    if not plist:
        return None
    providers_out: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    healthy = 0
    cooled = 0
    total = 0

    for p in plist:
        prov = str(p.get("provider") or "")
        accounts = int(p.get("accounts") or 0)
        rem = _finite(p.get("remaining_pct"))
        if not prov or accounts <= 0 or rem is None:
            continue
        hr_pct = max(0.0, min(100.0, rem / float(accounts)))
        pace_state = str(p.get("pacing") or "unknown").lower()
        exhausted = int(p.get("exhausted") or 0)
        all_exhausted = exhausted >= accounts
        is_cooled = all_exhausted or pace_state == "held" or hr_pct <= 0.0
        if is_cooled:
            hr_pct = min(hr_pct, 0.0 if all_exhausted else INTERACTIVE_FLOOR_PCT)
            cooled += 1
        else:
            healthy += 1
        total += 1
        weighted_sum += hr_pct * accounts
        weight_total += accounts
        providers_out[prov] = {
            "headroom_pct": round(hr_pct, 1),
            "accounts": accounts,
            "exhausted": exhausted,
            "pace_state": pace_state,
            "cooled_down": is_cooled,
        }

    if total == 0:
        return None
    fleet_hr = round(weighted_sum / weight_total, 1) if weight_total > 0 else 0.0
    return {
        "headroom_pct": fleet_hr,
        "healthy_routes": healthy,
        "cooled_down_routes": cooled,
        "total_routes": total,
        "providers": providers_out,
        "source": "llm_pacing_runway",
    }


def _parse_pool_llm_status(data: dict[str, Any]) -> Optional[dict[str, Any]]:
    pools = data.get("pools")
    if not isinstance(pools, dict) or not pools:
        return None
    breakers = data.get("circuit_breaker") if isinstance(data.get("circuit_breaker"), dict) else {}
    open_breaker_provs = {
        str(k).split(":", 1)[0]
        for k, v in breakers.items()
        if isinstance(v, dict) and v.get("open") is True
    }
    providers_out: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    healthy = 0
    cooled = 0
    total = 0

    for prov, info in sorted(pools.items()):
        if not isinstance(info, dict):
            continue
        if info.get("stale") is True:
            continue
        hr_pct = _finite(info.get("headroom_pct"))
        if hr_pct is None:
            hr_frac = _finite(info.get("headroom"))
            hr_pct = None if hr_frac is None else hr_frac * 100.0
        if hr_pct is None:
            continue
        hr_pct = max(0.0, min(100.0, hr_pct))
        accounts = max(1, int(info.get("accounts") or 1))
        at_reserve = bool(info.get("at_reserve"))
        pace_state = str(info.get("pace_state") or "unknown").lower()
        breaker_open = prov in open_breaker_provs
        is_cooled = breaker_open or at_reserve or pace_state == "held" or hr_pct <= 0.0
        eff_hr = 0.0 if breaker_open else (min(hr_pct, INTERACTIVE_FLOOR_PCT) if at_reserve else hr_pct)
        total += 1
        if is_cooled:
            cooled += 1
        else:
            healthy += 1
        weighted_sum += eff_hr * accounts
        weight_total += accounts
        providers_out[prov] = {
            "headroom_pct": round(eff_hr, 1),
            "accounts": accounts,
            "at_reserve": at_reserve,
            "pace_state": pace_state,
            "breaker_open": breaker_open,
            "cooled_down": is_cooled,
        }

    if total == 0:
        return None
    fleet_hr = round(weighted_sum / weight_total, 1) if weight_total > 0 else 0.0
    return {
        "headroom_pct": fleet_hr,
        "healthy_routes": healthy,
        "cooled_down_routes": cooled,
        "total_routes": total,
        "providers": providers_out,
        "source": "pool_llm_http",
    }


def _positive_int(val: Any, default: int = 1) -> int:
    num = _finite(val)
    if num is None:
        return default
    return max(1, int(num))


def _parse_pool_llm_live_availability(data: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Fallback when ``pool-llm`` HTTP is live with ``stale=true`` pacing but exposes ``live_availability``."""
    pools = data.get("pools")
    if not isinstance(pools, dict) or not pools:
        return None
    breakers = data.get("circuit_breaker") if isinstance(data.get("circuit_breaker"), dict) else {}
    open_breaker_provs = {
        str(k).split(":", 1)[0]
        for k, v in breakers.items()
        if isinstance(v, dict) and v.get("open") is True
    }
    providers_out: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    healthy = 0
    cooled = 0
    total = 0

    for prov, info in sorted(pools.items()):
        if not isinstance(info, dict):
            continue
        avail = _finite(info.get("live_availability"))
        if avail is None:
            continue
        hr_pct = max(0.0, min(100.0, avail * 100.0 if avail <= 1.0 else avail))
        accounts = _positive_int(info.get("accounts"), default=1)
        at_reserve = bool(info.get("at_reserve"))
        pace_state = str(info.get("pace_state") or "unknown").lower()
        breaker_open = prov in open_breaker_provs
        is_cooled = breaker_open or at_reserve or pace_state == "held" or hr_pct <= 0.0
        eff_hr = (
            0.0
            if breaker_open
            else (min(hr_pct, INTERACTIVE_FLOOR_PCT) if (at_reserve or pace_state == "held") else hr_pct)
        )
        total += 1
        if is_cooled:
            cooled += 1
        else:
            healthy += 1
        weighted_sum += eff_hr * accounts
        weight_total += accounts
        providers_out[prov] = {
            "headroom_pct": round(eff_hr, 1),
            "accounts": accounts,
            "at_reserve": at_reserve,
            "pace_state": pace_state,
            "breaker_open": breaker_open,
            "cooled_down": is_cooled,
            "stale": bool(info.get("stale")),
        }

    if total == 0:
        return None
    fleet_hr = round(weighted_sum / weight_total, 1) if weight_total > 0 else 0.0
    return {
        "headroom_pct": fleet_hr,
        "healthy_routes": healthy,
        "cooled_down_routes": cooled,
        "total_routes": total,
        "providers": providers_out,
        "source": "pool_llm_live_availability",
    }


def _parse_iso_ts(val: Any) -> Optional[float]:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return float(val)
    if not isinstance(val, str) or not val.strip():
        return None
    try:
        dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _parse_aurora_headroom(cooldown_payload: dict[str, Any], now: float) -> Optional[dict[str, Any]]:
    """Parse fleet headroom published to Aurora ``/v1/routes/cooldowns`` (``headroom`` array)."""
    rows = cooldown_payload.get("headroom")
    if not isinstance(rows, list) or not rows:
        return None
    providers_out: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    healthy = 0
    cooled = 0
    total = 0

    for item in rows:
        if not isinstance(item, dict):
            continue
        prov = str(item.get("provider") or "").strip().lower()
        hr_val = _finite(item.get("headroom"))
        if not prov or hr_val is None:
            continue
        updated_at = _parse_iso_ts(item.get("updated_at"))
        if updated_at is not None and now - updated_at > PACING_STALE_S:
            continue
        hr_pct = max(0.0, min(100.0, hr_val * 100.0 if hr_val <= 1.0 else hr_val))
        raw = item.get("raw_json") if isinstance(item.get("raw_json"), dict) else {}
        acct_raw = raw.get("account_count") if raw.get("account_count") is not None else raw.get("accounts")
        accounts = _positive_int(acct_raw, default=1)
        at_reserve = bool(raw.get("at_reserve"))
        pace_state = str(raw.get("pace_state") or "unknown").lower()
        is_cooled = at_reserve or pace_state == "held" or hr_pct <= 0.0
        eff_hr = min(hr_pct, INTERACTIVE_FLOOR_PCT) if (at_reserve or pace_state == "held") else hr_pct
        total += 1
        if is_cooled:
            cooled += 1
        else:
            healthy += 1
        weighted_sum += eff_hr * accounts
        weight_total += accounts
        providers_out[prov] = {
            "headroom_pct": round(eff_hr, 1),
            "accounts": accounts,
            "at_reserve": at_reserve,
            "pace_state": pace_state,
            "cooled_down": is_cooled,
        }

    if total == 0:
        return None
    fleet_hr = round(weighted_sum / weight_total, 1) if weight_total > 0 else 0.0
    return {
        "headroom_pct": fleet_hr,
        "healthy_routes": healthy,
        "cooled_down_routes": cooled,
        "total_routes": total,
        "providers": providers_out,
        "source": "aurora_headroom",
    }


def _apply_aurora_cooldowns(base: dict[str, Any], cooldown_payload: dict[str, Any], now: float) -> dict[str, Any]:
    raw_list = cooldown_payload.get("cooldowns") or cooldown_payload.get("routes") or []
    if not isinstance(raw_list, list) or not raw_list:
        return base
    active_provs: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        until = _finite(item.get("until") or item.get("expires_at") or item.get("cooldown_until"))
        if until is not None and until <= now:
            continue
        if item.get("active") is False:
            continue
        prov = str(item.get("provider") or item.get("route") or "").strip().lower()
        if prov:
            active_provs.add(prov.split(":", 1)[0])
    if not active_provs:
        return base

    out = {
        **base,
        "providers": {k: dict(v) for k, v in (base.get("providers") or {}).items()},
    }
    if out["providers"]:
        healthy = 0
        cooled = 0
        w_sum = 0.0
        w_tot = 0.0
        for prov, info in out["providers"].items():
            accts = max(1, int(info.get("accounts") or 1))
            if prov in active_provs:
                info["cooled_down"] = True
                info["aurora_cooldown"] = True
                info["headroom_pct"] = 0.0
            if info.get("cooled_down"):
                cooled += 1
            else:
                healthy += 1
            w_sum += float(info.get("headroom_pct") or 0.0) * accts
            w_tot += accts
        out["healthy_routes"] = healthy
        out["cooled_down_routes"] = cooled
        out["total_routes"] = len(out["providers"])
        out["headroom_pct"] = round(w_sum / w_tot, 1) if w_tot > 0 else 0.0
        out["source"] = f"{out['source']}+aurora_cooldowns"
    else:
        out["cooled_down_routes"] = len(active_provs)
        out["total_routes"] = max(out.get("total_routes", 0), len(active_provs))
        out["healthy_routes"] = max(0, out["total_routes"] - out["cooled_down_routes"])
        out["headroom_pct"] = 0.0 if out["healthy_routes"] == 0 else out.get("headroom_pct")
        out["source"] = "aurora_cooldowns"
    return out


def read_pool_llm_headroom(
    root: Path,
    now: Optional[float] = None,
    *,
    probe_http: bool = True,
    pacing_file: Optional[Path] = None,
) -> dict[str, Any]:
    """Read live ``pool-llm`` headroom with fast timeout & graceful fallback."""
    cur_now = time.time() if now is None else float(now)
    result: Optional[dict[str, Any]] = None
    http_data: Optional[dict[str, Any]] = None

    if probe_http:
        http_data = _probe_pool_llm_http(Path(root))
        if http_data is not None:
            result = _parse_pool_llm_status(http_data)

    if result is None:
        candidates = [Path(pacing_file)] if pacing_file is not None else [
            Path(root) / "llm_pacing.json",
            runway.pacing_path(Path(root)),
        ]
        seen: set[Path] = set()
        for path in candidates:
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, dict):
                result = _parse_pacing_v2(raw, cur_now)
            if result is None:
                result = _parse_runway_pools(path, cur_now)
            if result is not None:
                break

    cd: Optional[dict[str, Any]] = None
    if probe_http:
        cd = _probe_aurora_cooldowns(Path(root))
        if result is None and cd is not None:
            result = _parse_aurora_headroom(cd, cur_now)

    if result is None and http_data is not None:
        result = _parse_pool_llm_live_availability(http_data)

    if result is None:
        result = {
            "headroom_pct": None,
            "healthy_routes": 0,
            "cooled_down_routes": 0,
            "total_routes": 0,
            "providers": {},
            "source": "unavailable",
        }

    if cd is not None:
        result = _apply_aurora_cooldowns(result, cd, cur_now)

    return result


def read_previous_guidance(root: Path, now: float) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(guidance_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    at = _finite(data.get("at"))
    rec = data.get("recommended")
    if at is None or isinstance(rec, bool) or not isinstance(rec, int):
        return None
    if not -60.0 <= now - at <= HYSTERESIS_EXPIRE_S:
        return None
    return data


def write_guidance_state(root: Path, state: dict[str, Any]) -> None:
    throttle._write_json(guidance_path(root), state)


def compute_guidance(
    *,
    pool_llm_headroom: Mapping[str, Any],
    val_per_mtok: Optional[float],
    overhead_ratio_pct: Optional[float],
    throttle_holding: bool = False,
    cap_per_s: Optional[float] = None,
    slotgate_allowed: Optional[int] = None,
    prev_state: Optional[Mapping[str, Any]] = None,
    min_slots: int = DEFAULT_MIN_SLOTS,
    base_slots: int = DEFAULT_BASE_SLOTS,
    max_slots: int = DEFAULT_MAX_SLOTS,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Pure deterministic concurrency recommendation with anti-oscillation hysteresis."""
    cur_now = time.time() if now is None else float(now)
    min_s = max(1, int(min_slots))
    max_s = max(min_s, int(max_slots))
    base_s = max(min_s, min(max_s, int(base_slots)))

    hr_pct = _finite(pool_llm_headroom.get("headroom_pct"))
    healthy_routes = int(pool_llm_headroom.get("healthy_routes") or 0)
    cooled_routes = int(pool_llm_headroom.get("cooled_down_routes") or 0)
    total_routes = int(pool_llm_headroom.get("total_routes") or 0)
    vpm = _finite(val_per_mtok)
    ov_pct = _finite(overhead_ratio_pct)
    cap = _finite(cap_per_s)
    sg_cap = None if (slotgate_allowed is None or isinstance(slotgate_allowed, bool)) else max(0, int(slotgate_allowed))

    all_cooled = total_routes > 0 and healthy_routes == 0 and cooled_routes > 0

    # 1. Determine raw target and policy regime.
    if cap is not None and cap <= 0.0:
        raw_target = 0
        state = "hold_zero_cap"
        reason = "token cap is 0 — holding all card starts"
    elif (
        (hr_pct is not None and hr_pct < CRITICAL_HEADROOM_PCT)
        or all_cooled
        or (throttle_holding and hr_pct is not None and hr_pct < 25.0)
    ):
        raw_target = min_s
        state = "contract_critical_headroom"
        if all_cooled:
            reason = f"all {total_routes} pool-llm routes cooled down/at reserve — contracting to floor ({min_s})"
        else:
            hr_s = "?" if hr_pct is None else f"{hr_pct:.0f}%"
            reason = f"pool-llm headroom critical ({hr_s} < {CRITICAL_HEADROOM_PCT:.0f}%) — contracting to floor ({min_s})"
    elif vpm is not None and vpm <= 0.0:
        defensive = min_s if vpm <= -1.0 else min(4, base_s, max(min_s, 3 if vpm < 0.0 else 4))
        raw_target = max(min_s, min(max_s, defensive))
        state = "contract_negative_value"
        reason = f"non-positive net product value ({vpm:+.2f} val/Mtok) — contracting to defensive floor ({raw_target})"
    elif ov_pct is not None and ov_pct >= HIGH_OVERHEAD_PCT:
        ov_cap = min(base_s, max(min_s, 4)) if ov_pct >= SEVERE_OVERHEAD_PCT else base_s
        if hr_pct is not None and hr_pct < LOW_HEADROOM_PCT:
            ov_cap = min(ov_cap, max(min_s, 4))
        raw_target = max(min_s, min(max_s, ov_cap))
        state = "cap_high_overhead"
        reason = f"meta/overhead ratio {ov_pct:.0f}% >= {HIGH_OVERHEAD_PCT:.0f}% — capping at {raw_target} slots"
    elif hr_pct is not None and hr_pct < LOW_HEADROOM_PCT:
        raw_target = max(min_s, min(base_s, 4))
        state = "contract_low_headroom"
        reason = f"pool-llm headroom tight ({hr_pct:.0f}% < {LOW_HEADROOM_PCT:.0f}%) — contracting to {raw_target} slots"
    elif (
        not throttle_holding
        and hr_pct is not None
        and hr_pct >= EXPAND_HEADROOM_PCT
        and vpm is not None
        and vpm > POSITIVE_VAL_PER_MTOK
    ):
        h_norm = min(1.0, max(0.0, (hr_pct - EXPAND_HEADROOM_PCT) / 50.0))
        v_norm = min(1.0, max(0.25, vpm / 5.0))
        span = max(0, max_s - base_s)
        extra = max(2.0, span * (0.65 * h_norm + 0.35 * v_norm)) if span > 0 else 0.0
        target = int(round(base_s + extra))
        if ov_pct is not None and ov_pct >= MODERATE_OVERHEAD_PCT:
            target = min(target, base_s + span // 2)
        raw_target = max(min(max_s, base_s + 1), min(max_s, target))
        state = "expand"
        reason = f"healthy headroom ({hr_pct:.0f}%) + positive value ({vpm:+.2f} val/Mtok) — expanding toward {raw_target}"
    else:
        raw_target = max(min_s, min(base_s, 4)) if throttle_holding else base_s
        state = "steady"
        if throttle_holding:
            reason = f"token throttle holding — holding at {raw_target} slots"
        elif hr_pct is None:
            reason = f"pool-llm headroom unavailable — steady at base ({raw_target})"
        elif vpm is None:
            reason = f"awaiting scored val/Mtok (headroom {hr_pct:.0f}%) — steady at base ({raw_target})"
        elif hr_pct < EXPAND_HEADROOM_PCT:
            reason = f"moderate headroom ({hr_pct:.0f}%) — steady at base ({raw_target})"
        else:
            reason = f"marginal net value ({vpm:+.2f} val/Mtok <= +{POSITIVE_VAL_PER_MTOK:.1f}) — steady at base ({raw_target})"

    # 2. Respect active slotgate allowance cap.
    if sg_cap is not None and raw_target > sg_cap:
        raw_target = sg_cap
        reason = f"{reason}; capped by slotgate allowance ({sg_cap})"

    # 3. Anti-oscillation hysteresis + step damping against fresh prior recommendation.
    prev_rec: Optional[int] = None
    if isinstance(prev_state, Mapping):
        pr = prev_state.get("recommended")
        pat = _finite(prev_state.get("at"))
        if isinstance(pr, int) and not isinstance(pr, bool):
            if pat is None or -60.0 <= cur_now - pat <= HYSTERESIS_EXPIRE_S:
                prev_rec = pr

    recommended = raw_target
    hysteresis_applied = False
    if prev_rec is not None and state != "hold_zero_cap":
        critical_contract = state in ("contract_critical_headroom", "contract_negative_value")
        step_down = MAX_STEP_DOWN_CRITICAL if critical_contract else MAX_STEP_DOWN
        if raw_target > prev_rec + MAX_STEP_UP:
            recommended = prev_rec + MAX_STEP_UP
            hysteresis_applied = True
        elif raw_target < prev_rec - step_down:
            recommended = prev_rec - step_down
            hysteresis_applied = True
        elif abs(raw_target - prev_rec) <= DEADBAND_SLOTS and not critical_contract and raw_target != prev_rec:
            recommended = prev_rec
            hysteresis_applied = True

    floor = 0 if (state == "hold_zero_cap" or (sg_cap is not None and sg_cap == 0)) else min_s
    recommended = max(floor, min(max_s, recommended))
    if sg_cap is not None:
        recommended = min(recommended, sg_cap)

    return {
        "recommended_max_in_progress": int(recommended),
        "raw_target": int(raw_target),
        "min_slots": min_s,
        "base_slots": base_s,
        "max_slots": max_s,
        "state": state,
        "reason": reason,
        "pool_llm_headroom": dict(pool_llm_headroom),
        "val_per_mtok": None if vpm is None else round(vpm, 2),
        "overhead_ratio_pct": None if ov_pct is None else round(ov_pct, 1),
        "slotgate_cap": sg_cap,
        "previous_recommended": prev_rec,
        "hysteresis_applied": hysteresis_applied,
        "at": cur_now,
    }


def _read_value_signals(root: Path, series_db: Optional[Path], now: float) -> tuple[Optional[float], Optional[float]]:
    """Read trailing ``(val_per_mtok, overhead_ratio_pct)`` from ``value.sqlite`` + ``series.sqlite``."""
    try:
        from . import store as store_mod
        from . import value_series, value_store

        vpath = value_store.value_path(root)
        if not vpath.is_file():
            return None, None
        vs = value_store.ValueStore(vpath)
        has_ts = series_db is not None and (
            store_mod._aurora_throughput_config(Path(series_db)) is not None or Path(series_db).is_file()
        )
        ts = store_mod.Store(series_db) if has_ts else None
        chip = value_series.chip_summary(vs, token_store=ts, now=now)
        return chip.get("val_per_mtok"), chip.get("overhead_ratio_pct")
    except Exception:
        return None, None


def evaluate(
    root: Path,
    series_db: Optional[Path] = None,
    *,
    hub_db: Optional[Path] = None,
    now: Optional[float] = None,
    throttle_status: Optional[Mapping[str, Any]] = None,
    value_summary: Optional[Mapping[str, Any]] = None,
    product_summary: Optional[Mapping[str, Any]] = None,
    slotgate_allowed: Optional[int] = None,
    persist: bool = False,
    probe_http: bool = True,
    pacing_file: Optional[Path] = None,
    min_slots: Optional[int] = None,
    base_slots: Optional[int] = None,
    max_slots: Optional[int] = None,
) -> dict[str, Any]:
    """Evaluate live fleet concurrency guidance for ``root``."""
    cur_now = time.time() if now is None else float(now)
    root_p = Path(root)

    if throttle_status is None and series_db is not None:
        try:
            throttle_status = throttle.status(root_p, Path(series_db), cur_now, hub_db)
        except Exception:
            throttle_status = {}
    st = throttle_status or {}

    val_per_mtok: Optional[float] = None
    overhead_ratio_pct: Optional[float] = None
    if isinstance(value_summary, Mapping):
        val_per_mtok = _finite(value_summary.get("val_per_mtok"))
        overhead_ratio_pct = _finite(value_summary.get("overhead_ratio_pct"))
    if isinstance(product_summary, Mapping):
        if overhead_ratio_pct is None:
            overhead_ratio_pct = _finite(product_summary.get("overhead_ratio_pct"))
        if val_per_mtok is None:
            val_per_mtok = _finite(product_summary.get("val_per_mtok"))
    if val_per_mtok is None and overhead_ratio_pct is None:
        val_per_mtok, overhead_ratio_pct = _read_value_signals(root_p, series_db, cur_now)

    headroom = read_pool_llm_headroom(root_p, cur_now, probe_http=probe_http, pacing_file=pacing_file)
    prev = read_previous_guidance(root_p, cur_now)

    eff_min = DEFAULT_MIN_SLOTS if min_slots is None else min_slots
    eff_base = DEFAULT_BASE_SLOTS if base_slots is None else base_slots
    eff_max = DEFAULT_MAX_SLOTS if max_slots is None else max_slots
    if min_slots is None:
        eff_min = _env_int("HERMES_CONCURRENCY_MIN_SLOTS", eff_min, lo=1, hi=32)
    if base_slots is None:
        eff_base = _env_int("HERMES_CONCURRENCY_BASE_SLOTS", eff_base, lo=1, hi=32)
    if max_slots is None:
        eff_max = _env_int("HERMES_CONCURRENCY_MAX_SLOTS", eff_max, lo=1, hi=64)

    guidance = compute_guidance(
        pool_llm_headroom=headroom,
        val_per_mtok=val_per_mtok,
        overhead_ratio_pct=overhead_ratio_pct,
        throttle_holding=bool(st.get("holding")),
        cap_per_s=_finite(st.get("cap_per_s")),
        slotgate_allowed=slotgate_allowed,
        prev_state=prev,
        min_slots=eff_min,
        base_slots=eff_base,
        max_slots=eff_max,
        now=cur_now,
    )

    if persist:
        try:
            write_guidance_state(
                root_p,
                {
                    "recommended": guidance["recommended_max_in_progress"],
                    "raw_target": guidance["raw_target"],
                    "state": guidance["state"],
                    "at": cur_now,
                },
            )
        except OSError:
            pass

    return guidance
