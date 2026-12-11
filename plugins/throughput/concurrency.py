"""Fleet concurrency guidance tied to live `hermes-llm` headroom + net positive `val/Mtok`.

Computes a hysteresis-damped `recommended_max_in_progress` target driven by:
1. Live `hermes-llm` subscription headroom & account/provider route health (`/admin/v1/accounts`,
   `/v1/router/status`, `/healthz` via `store._hermes_llm_request`), preserving the
   `pool_llm_headroom` wire dict keys `{headroom_pct, healthy_routes, cooled_down_routes, total_routes, source}`
   expected by `desktop-plugins/throughput/breakdowns.js`.
2. Trailing Net Product Value per million tokens (`val_per_mtok`) from `value_series`.
3. Hermes/meta overhead ratio (`overhead_ratio_pct`).
4. Active pacing cap & slotgate allowances.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Mapping, Optional

from . import store as store_mod
from .store import _load_helper_vars

_AURORA_CP_CACHE: Optional[dict[str, Any]] = None
_AURORA_CP_CHECKED = False

GUIDANCE_FILE = "concurrency-guidance.json"
SUBSCRIPTION_PROVIDERS = ("anthropic", "openai-codex", "xai-oauth")

DEFAULT_MIN_SLOTS = 2
DEFAULT_BASE_SLOTS = 6
DEFAULT_MAX_SLOTS = 16

CRITICAL_HEADROOM_PCT = 15.0
LOW_HEADROOM_PCT = 30.0
EXPAND_HEADROOM_PCT = 40.0
INTERACTIVE_FLOOR_PCT = 20.0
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
HTTP_TIMEOUT_S = 0.75


def guidance_path(root: Path) -> Path:
    return Path(root) / "cache" / "throughput" / GUIDANCE_FILE


def _finite(val: Any) -> Optional[float]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _positive_int(val: Any, default: int = 1) -> int:
    num = _finite(val)
    return default if num is None else max(1, int(num))


def _env_int(name: str, default: int, *, lo: int = 0, hi: int = 64) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        return default
    return max(lo, min(hi, v))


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


def _parse_hermes_llm_accounts(accounts: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Compute fleet headroom across subscription accounts from `hermes-llm` `/admin/v1/accounts`."""
    by_prov: dict[str, list[dict[str, Any]]] = {}
    for acct in accounts:
        if not isinstance(acct, dict) or acct.get("status") == "archived":
            continue
        prov = str(acct.get("provider") or "").strip().lower()
        if not prov:
            continue
        if acct.get("billing_kind") == "metered" and prov not in SUBSCRIPTION_PROVIDERS:
            continue
        by_prov.setdefault(prov, []).append(acct)
    if not by_prov:
        return None

    providers_out: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    healthy = 0
    cooled = 0
    total = 0

    for prov in sorted(by_prov):
        rows = by_prov[prov]
        enabled = [a for a in rows if a.get("status") != "paused"]
        if not enabled:
            continue
        scores: list[float] = []
        active_count = 0
        for a in enabled:
            st = str(a.get("status") or "active")
            if st != "active":
                scores.append(0.0)
                continue
            hs = _finite(a.get("headroom_score"))
            if hs is not None:
                pct = max(0.0, min(100.0, hs * 100.0 if hs <= 1.0 else hs))
            else:
                q = a.get("quota_snapshot") if isinstance(a.get("quota_snapshot"), dict) else {}
                r5 = _finite(q.get("remaining_5h_pct"))
                r7 = _finite(q.get("remaining_7d_pct"))
                if r5 is None and r7 is None:
                    pct = 85.0
                else:
                    f5 = max(0.0, min(1.0, (100.0 if r5 is None else r5) / 100.0))
                    f7 = max(0.0, min(1.0, (100.0 if r7 is None else r7) / 100.0))
                    pct = f5 * f7 * 100.0
            if pct > 0.0:
                active_count += 1
            scores.append(pct)

        hr_pct = sum(scores) / len(scores) if scores else 0.0
        is_cooled = active_count == 0 or hr_pct <= 0.0
        total += 1
        if is_cooled:
            cooled += 1
        else:
            healthy += 1
        weight = float(len(enabled))
        weighted_sum += hr_pct * weight
        weight_total += weight
        providers_out[prov] = {
            "headroom_pct": round(hr_pct, 1),
            "accounts": len(enabled),
            "active_accounts": active_count,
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
        "source": "hermes_llm_vault",
    }


def _parse_hermes_llm_router_status(data: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Compute fleet headroom from `hermes-llm` `GET /v1/router/status`."""
    provs = data.get("providers")
    if not isinstance(provs, dict) or not provs:
        return None
    pacing = data.get("pacing") if isinstance(data.get("pacing"), dict) else {}
    paused_bg = pacing.get("mode") == "pause_background"

    providers_out: dict[str, dict[str, Any]] = {}
    weighted_sum = 0.0
    weight_total = 0.0
    healthy = 0
    cooled = 0
    total = 0

    for prov, info in sorted(provs.items()):
        if not isinstance(info, dict):
            continue
        p_name = str(prov).strip().lower()
        if p_name not in SUBSCRIPTION_PROVIDERS and len(provs) > len(SUBSCRIPTION_PROVIDERS):
            # Prefer subscription pools for subscription headroom when both subscription and metered exist.
            if any(sp in provs for sp in SUBSCRIPTION_PROVIDERS):
                continue
        tot_accts = int(info.get("total") or 0)
        if tot_accts <= 0:
            continue
        act_accts = int(info.get("active") or 0)
        max_hr = _finite(info.get("max_headroom"))
        hr_pct = 0.0 if act_accts <= 0 else (85.0 if max_hr is None else max(0.0, min(100.0, max_hr * 100.0 if max_hr <= 1.0 else max_hr)))
        if paused_bg:
            hr_pct = min(hr_pct, INTERACTIVE_FLOOR_PCT)
        is_cooled = act_accts <= 0 or hr_pct <= 0.0
        total += 1
        if is_cooled:
            cooled += 1
        else:
            healthy += 1
        weighted_sum += hr_pct * tot_accts
        weight_total += tot_accts
        providers_out[p_name] = {
            "headroom_pct": round(hr_pct, 1),
            "accounts": tot_accts,
            "active_accounts": act_accts,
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
        "source": "hermes_llm",
    }


def _parse_hermes_llm_healthz(data: dict[str, Any]) -> Optional[dict[str, Any]]:
    tot = int(data.get("total_accounts") or 0)
    if tot <= 0 or not data.get("ok"):
        return None
    act = max(0, min(tot, int(data.get("active_accounts") or 0)))
    cooled = max(0, tot - act)
    hr_pct = round(100.0 * act / tot, 1)
    return {
        "headroom_pct": hr_pct,
        "healthy_routes": act,
        "cooled_down_routes": cooled,
        "total_routes": tot,
        "providers": {},
        "source": "hermes_llm_healthz",
    }


def _probe_hermes_llm_headroom(timeout: float = HTTP_TIMEOUT_S) -> Optional[dict[str, Any]]:
    url = store_mod.active_hermes_llm_url()
    if url is None:
        return None
    try:
        accts_res = store_mod._hermes_llm_request(url, "GET", "/admin/v1/accounts", timeout=timeout)
        if isinstance(accts_res, dict) and isinstance(accts_res.get("accounts"), list):
            parsed = _parse_hermes_llm_accounts(accts_res["accounts"])
            if parsed is not None:
                return parsed
    except Exception:
        pass
    try:
        st_res = store_mod._hermes_llm_request(url, "GET", "/v1/router/status", timeout=timeout)
        if isinstance(st_res, dict):
            parsed = _parse_hermes_llm_router_status(st_res)
            if parsed is not None:
                return parsed
    except Exception:
        pass
    try:
        hz_res = store_mod._hermes_llm_request(url, "GET", "/healthz", timeout=timeout)
        if isinstance(hz_res, dict):
            return _parse_hermes_llm_healthz(hz_res)
    except Exception:
        pass
    return None


def _parse_aurora_headroom(cooldown_payload: dict[str, Any], now: float) -> Optional[dict[str, Any]]:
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
    """Read live `hermes-llm` headroom, preserving the `pool_llm_headroom` wire dict keys."""
    _ = pacing_file
    cur_now = time.time() if now is None else float(now)
    result: Optional[dict[str, Any]] = None
    cd: Optional[dict[str, Any]] = None

    if probe_http:
        result = _probe_hermes_llm_headroom()
        cd = _probe_aurora_cooldowns(Path(root))
        if result is None and cd is not None:
            result = _parse_aurora_headroom(cd, cur_now)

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
    target = guidance_path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".guidance.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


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

    if sg_cap is not None and raw_target > sg_cap:
        raw_target = sg_cap
        reason = f"{reason}; capped by slotgate allowance ({sg_cap})"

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
    try:
        from . import value_series, value_store

        vpath = value_store.value_path(root)
        vs = value_store.ValueStore(vpath)
        ts = store_mod.Store(series_db) if series_db is not None else store_mod.Store(store_mod.series_path(root))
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
    """Evaluate live fleet concurrency guidance for `root`."""
    _ = hub_db
    cur_now = time.time() if now is None else float(now)
    root_p = Path(root)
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
