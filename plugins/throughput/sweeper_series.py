"""Sweeper & context compression time-series and summary builder for the Throughput UI.

Queries VictoriaMetrics (``http://127.0.0.1:8428`` on ``hermes-hub`` or ``HERMES_VICTORIA_URL``)
for bucketed ``agy_sweeper_*``, ``hermes_compaction_*``, and ``hermes_session_rotat*`` series
over ``[since, until)`` aligned to ``series.RANGES`` (``1h``, ``6h``, ``24h``, ``7d``).

Falls back cleanly to local ``~/.local/state/agy-sweeper/{telemetry_summary.json,events.jsonl}``,
``<hermes_root>/session-rotate/metrics.json``, and ``<hermes_root>/cache/compaction_telemetry.json``
when VictoriaMetrics is unreachable (e.g. local MacBook offline mode), and respects pytest live-network
isolation so unit tests never reach production endpoints unless explicitly injected.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from .series import RANGES
from .store import _aurora_guard, minute_of

DEFAULT_VM_URL = "http://127.0.0.1:8428"
ACTION_KINDS = (
    "prestage_handoff",
    "auto_resume_transient",
    "completion_nudge",
    "auto_rotate_session",
    "model_fallback_503",
)


def _finite(val: Any, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _step_window_expr(bucket_s: int) -> str:
    if bucket_s % 3600 == 0:
        return f"{max(1, bucket_s // 3600)}h"
    if bucket_s % 60 == 0:
        return f"{max(1, bucket_s // 60)}m"
    return f"{max(1, bucket_s)}s"


def _vm_url_default() -> Optional[str]:
    guard = _aurora_guard()
    if guard["pytest_live_aurora_blocked"]():
        return None
    raw = os.environ.get("HERMES_VICTORIA_URL", "").strip()
    return (raw or DEFAULT_VM_URL).rstrip("/")


def _default_fetch_json(url: str, timeout: float = 4.0) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _align_range_series(
    result_list: List[Dict[str, Any]],
    since: int,
    bucket_s: int,
    n_buckets: int,
    *,
    mode: str = "sum",
) -> List[float]:
    out = [0.0] * n_buckets
    seen = [False] * n_buckets
    for series in result_list or ():
        for pair in series.get("values") or ():
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            ts = int(_finite(pair[0], -1))
            val = _finite(pair[1], 0.0)
            # Prometheus range step at t=since+k*bucket_s represents increase over (t-step, t] -> bucket k-1 for counters,
            # or gauge reading inside bucket k.
            idx = ((ts - since) // bucket_s) - (1 if mode == "increase" and ts > since else 0)
            if 0 <= idx < n_buckets:
                if mode == "max":
                    out[idx] = max(out[idx], val) if seen[idx] else val
                else:
                    out[idx] += max(0.0, val)
                seen[idx] = True
    return [round(v, 2) for v in out]


def _read_json_file(path: Path) -> Dict[str, Any]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _parse_event_ts(raw: Any) -> Optional[float]:
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(raw) else None
    if isinstance(raw, str) and raw.strip():
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(s).timestamp()
        except ValueError:
            return None
    return None


def _build_from_vm(
    vm_url: str,
    range_key: str,
    since: int,
    until: int,
    bucket_s: int,
    n_buckets: int,
    fetch_json: Callable[[str], Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    step_expr = _step_window_expr(bucket_s)

    def q_range(expr: str) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({
            "query": expr,
            "start": since + bucket_s,
            "end": until,
            "step": bucket_s,
        })
        body = fetch_json(f"{vm_url}/api/v1/query_range?{qs}")
        return (body.get("data") or {}).get("result") or []

    def q_instant(expr: str) -> List[Dict[str, Any]]:
        qs = urllib.parse.urlencode({"query": expr, "time": until})
        body = fetch_json(f"{vm_url}/api/v1/query?{qs}")
        return (body.get("data") or {}).get("result") or []

    queries = {
        "sweeps": f"sum(increase(agy_sweeper_sweeps_total[{step_expr}]))",
        "actions": f"sum by (action) (increase(agy_sweeper_actions_total[{step_expr}]))",
        "compactions": f"sum(increase(hermes_compactions_total[{step_expr}]))",
        "rotations": f"sum(increase(hermes_session_rotations_total[{step_expr}]))",
        "tok_compacted": f"sum(increase(hermes_compaction_tokens_reclaimed_total[{step_expr}]))",
        "tok_rotated": f"sum(increase(hermes_session_rotation_tokens_saved_total[{step_expr}]))",
        "tok_agy_rotated": f"sum(increase(agy_sweeper_rotated_tokens_reclaimed_total[{step_expr}]))",
        "tok_agy_prestaged": "max(agy_sweeper_prestaged_tokens)",
        "instant": '{__name__=~"agy_sweeper_.*|hermes_compaction.*|hermes_session_rotat.*"}',
    }

    results: Dict[str, Any] = {}
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = {
                k: pool.submit(q_instant if k == "instant" else q_range, expr)
                for k, expr in queries.items()
            }
            for k, fut in futs.items():
                results[k] = fut.result(timeout=5.0)
    except Exception:
        return None

    instant_rows = results.get("instant") or []
    if not instant_rows and not results.get("sweeps"):
        return None

    sweeps = _align_range_series(results["sweeps"], since, bucket_s, n_buckets, mode="increase")
    compactions = _align_range_series(results["compactions"], since, bucket_s, n_buckets, mode="increase")
    rotations = _align_range_series(results["rotations"], since, bucket_s, n_buckets, mode="increase")
    tok_compacted = _align_range_series(results["tok_compacted"], since, bucket_s, n_buckets, mode="increase")
    tok_rotated = _align_range_series(results["tok_rotated"], since, bucket_s, n_buckets, mode="increase")
    tok_agy_rotated = _align_range_series(results["tok_agy_rotated"], since, bucket_s, n_buckets, mode="increase")
    tok_agy_prestaged = _align_range_series(results["tok_agy_prestaged"], since, bucket_s, n_buckets, mode="max")

    actions_by_kind: Dict[str, List[float]] = {k: [0.0] * n_buckets for k in ACTION_KINDS}
    for row in results.get("actions") or ():
        act = str((row.get("metric") or {}).get("action") or "").strip()
        if not act:
            continue
        arr = _align_range_series([row], since, bucket_s, n_buckets, mode="increase")
        if act in actions_by_kind:
            actions_by_kind[act] = [round(a + b, 2) for a, b in zip(actions_by_kind[act], arr)]
        else:
            actions_by_kind[act] = arr

    actions_by_kind["hermes_compaction"] = compactions
    actions_by_kind["session_rotate"] = rotations

    # Parse instant gauges/counters for headline summary KPIs
    inst_max: Dict[str, float] = {}
    inst_sum: Dict[str, float] = {}
    monitored_total = 0.0
    for row in instant_rows:
        metric = row.get("metric") or {}
        name = str(metric.get("__name__") or "")
        val = _finite((row.get("value") or [0, 0])[1], 0.0)
        if name == "agy_sweeper_sessions_monitored":
            monitored_total += val
        inst_max[name] = max(inst_max.get(name, 0.0), val)
        inst_sum[name] = inst_sum.get(name, 0.0) + val

    hermes_compacted_total = round(inst_sum.get("hermes_compaction_tokens_reclaimed_total", 0.0))
    hermes_rotated_total = round(inst_sum.get("hermes_session_rotation_tokens_saved_total", 0.0))
    agy_rotated_total = round(inst_sum.get("agy_sweeper_rotated_tokens_reclaimed_total", 0.0))
    agy_prestaged_tokens = round(inst_max.get("agy_sweeper_prestaged_tokens", 0.0))
    window_reclaimed = round(sum(tok_compacted) + sum(tok_rotated) + sum(tok_agy_rotated))
    window_actions = round(sum(sum(v) for v in actions_by_kind.values()))

    summary = {
        "source": "victoriametrics",
        "agy_up": inst_max.get("agy_sweeper_up", 0.0) >= 1.0,
        "sweep_interval_s": round(inst_max.get("agy_sweeper_sweep_interval_seconds", 0.0), 1) or None,
        "last_sweep_duration_s": round(inst_max.get("agy_sweeper_sweep_duration_seconds", 0.0), 1) or None,
        "sweeps_total": round(inst_sum.get("agy_sweeper_sweeps_total", 0.0)),
        "sweeps_in_window": round(sum(sweeps)),
        "sessions_monitored": round(monitored_total),
        "window_reclaimed_tokens": window_reclaimed,
        "total_reclaimed_tokens": hermes_compacted_total + hermes_rotated_total + agy_rotated_total,
        "hermes_compacted_tokens_total": hermes_compacted_total,
        "hermes_rotated_tokens_total": hermes_rotated_total,
        "agy_rotated_tokens_total": agy_rotated_total,
        "agy_prestaged_tokens": agy_prestaged_tokens,
        "agy_prestaged_handoffs": round(inst_max.get("agy_sweeper_prestaged_handoffs", 0.0)),
        "agy_sessions_affected": round(inst_max.get("agy_sweeper_sessions_affected", 0.0)),
        "hermes_compaction_sessions_affected": round(inst_sum.get("hermes_compaction_sessions_affected", 0.0)),
        "hermes_rotation_sessions_affected": round(inst_sum.get("hermes_session_rotation_sessions_affected", 0.0)),
        "agy_hits_avg": round(inst_max.get("agy_sweeper_session_hits_avg", 0.0), 2) or None,
        "agy_hits_max": round(inst_max.get("agy_sweeper_session_hits_max", 0.0)),
        "hermes_hits_avg": round(inst_max.get("hermes_compaction_session_hits_avg", 0.0), 2) or None,
        "hermes_hits_max": round(
            max(
                inst_max.get("hermes_compaction_session_hits_max", 0.0),
                inst_max.get("hermes_session_rotation_session_hits_max", 0.0),
            )
        ),
        "compactions_total": round(inst_sum.get("hermes_compactions_total", 0.0)),
        "rotations_total": round(inst_sum.get("hermes_session_rotations_total", 0.0)),
        "window_actions": window_actions,
        "grafana_uid": "hermes-sweeper",
    }

    return {
        "ok": True,
        "range": range_key,
        "since": since,
        "now": until,
        "bucket_s": bucket_s,
        "has_series": True,
        "sweeps": sweeps,
        "actions": actions_by_kind,
        "tokens": {
            "hermes_compacted": tok_compacted,
            "hermes_rotated": tok_rotated,
            "agy_rotated": tok_agy_rotated,
            "agy_prestaged": tok_agy_prestaged,
        },
        "summary": summary,
    }


def build(
    range_key: str,
    root: Optional[Path] = None,
    *,
    now: Optional[float] = None,
    vm_url: Optional[str] = None,
    agy_state_dir: Optional[Path] = None,
    fetch_json: Callable[[str], Dict[str, Any]] = _default_fetch_json,
) -> Dict[str, Any]:
    if range_key not in RANGES:
        raise ValueError(f"range must be one of {', '.join(RANGES)}")
    minutes, bucket_s = RANGES[range_key]
    until = minute_of(time.time() if now is None else now)
    since = until - minutes * 60
    n_buckets = (until - since) // bucket_s

    resolved_vm = vm_url if vm_url is not None else _vm_url_default()
    if resolved_vm:
        vm_payload = _build_from_vm(resolved_vm.rstrip("/"), range_key, since, until, bucket_s, n_buckets, fetch_json)
        if vm_payload is not None:
            return vm_payload

    # Local fallback from state files (MacBook offline or test fixture)
    guard = _aurora_guard()
    blocked = guard["pytest_live_aurora_blocked"]()
    hermes_root = Path(root) if root is not None else (Path.home() / ".hermes")
    if agy_state_dir is not None:
        agy_dir: Optional[Path] = Path(agy_state_dir)
    elif not blocked:
        agy_dir = Path.home() / ".local" / "state" / "agy-sweeper"
    else:
        agy_dir = None

    agy_sum = _read_json_file(agy_dir / "telemetry_summary.json") if agy_dir else {}
    rot_sum = _read_json_file(hermes_root / "session-rotate" / "metrics.json")
    comp_sum = _read_json_file(hermes_root / "cache" / "compaction_telemetry.json")

    actions_by_kind: Dict[str, List[float]] = {k: [0.0] * n_buckets for k in (*ACTION_KINDS, "hermes_compaction", "session_rotate")}
    tok_rotated = [0.0] * n_buckets
    tok_agy_rotated = [0.0] * n_buckets

    if agy_dir and (agy_dir / "events.jsonl").is_file():
        try:
            for line in (agy_dir / "events.jsonl").read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                ev = json.loads(line)
                ts = _parse_event_ts(ev.get("ts") or ev.get("at") or ev.get("timestamp"))
                act = str(ev.get("action") or "")
                if ts is None or not (since <= ts < until):
                    continue
                idx = int((ts - since) // bucket_s)
                if 0 <= idx < n_buckets and act in actions_by_kind:
                    actions_by_kind[act][idx] += 1.0
                    if act == "auto_rotate_session":
                        tok_agy_rotated[idx] += _finite(ev.get("tokens_saved") or ev.get("prompt_tokens"), 0.0)
        except (OSError, ValueError):
            pass

    for info in (rot_sum.get("per_session") or {}).values():
        if not isinstance(info, dict):
            continue
        ts = _parse_event_ts(info.get("at"))
        if ts is not None and since <= ts < until:
            idx = int((ts - since) // bucket_s)
            if 0 <= idx < n_buckets:
                rots = _finite(info.get("rotations"), 0.0)
                if rots > 0:
                    actions_by_kind["session_rotate"][idx] += rots
                    tok_rotated[idx] += _finite(info.get("tokens_saved"), 0.0)

    sweep_iv = _finite(agy_sum.get("sweep_interval_s"), 0.0)
    sweeps = [round(bucket_s / sweep_iv, 1) if sweep_iv > 0 else 0.0] * n_buckets if agy_sum else [0.0] * n_buckets
    prestaged_tok = _finite(agy_sum.get("prestaged_tokens"), 0.0)
    tok_agy_prestaged = [prestaged_tok] * n_buckets if prestaged_tok > 0 else [0.0] * n_buckets
    tok_compacted = [0.0] * n_buckets

    hermes_compacted_total = round(_finite(comp_sum.get("tokens_reclaimed_total"), 0.0))
    hermes_rotated_total = round(_finite(rot_sum.get("rotation_tokens_saved_total"), 0.0))
    agy_rotated_total = round(_finite(agy_sum.get("rotations_tokens_saved_total"), 0.0))
    hits_obj = agy_sum.get("session_hits") if isinstance(agy_sum.get("session_hits"), dict) else {}
    has_any = bool(agy_sum or rot_sum or comp_sum)

    summary = {
        "source": "local",
        "agy_up": bool(agy_sum),
        "sweep_interval_s": round(sweep_iv, 1) if sweep_iv > 0 else None,
        "last_sweep_duration_s": round(_finite(agy_sum.get("last_sweep_duration_s"), 0.0), 1) or None,
        "sweeps_total": round(_finite(agy_sum.get("sweeps_total"), 0.0)),
        "sweeps_in_window": round(sum(sweeps)),
        "sessions_monitored": round(_finite(agy_sum.get("sessions_monitored"), 0.0)),
        "window_reclaimed_tokens": round(sum(tok_rotated) + sum(tok_agy_rotated)),
        "total_reclaimed_tokens": hermes_compacted_total + hermes_rotated_total + agy_rotated_total,
        "hermes_compacted_tokens_total": hermes_compacted_total,
        "hermes_rotated_tokens_total": hermes_rotated_total,
        "agy_rotated_tokens_total": agy_rotated_total,
        "agy_prestaged_tokens": round(prestaged_tok),
        "agy_prestaged_handoffs": round(_finite(agy_sum.get("prestaged_handoffs"), 0.0)),
        "agy_sessions_affected": round(_finite(agy_sum.get("sessions_affected"), 0.0)),
        "hermes_compaction_sessions_affected": round(_finite(comp_sum.get("sessions_affected"), 0.0)),
        "hermes_rotation_sessions_affected": round(_finite(rot_sum.get("sessions_affected"), 0.0)),
        "agy_hits_avg": round(_finite(hits_obj.get("avg"), 0.0), 2) or None,
        "agy_hits_max": round(_finite(hits_obj.get("max"), 0.0)),
        "hermes_hits_avg": round(_finite(comp_sum.get("session_hits_avg") or rot_sum.get("session_hits_avg"), 0.0), 2) or None,
        "hermes_hits_max": round(
            max(
                _finite(comp_sum.get("session_hits_max"), 0.0),
                _finite(rot_sum.get("session_hits_max"), 0.0),
            )
        ),
        "compactions_total": round(_finite(comp_sum.get("compactions_total"), 0.0)),
        "rotations_total": round(_finite(rot_sum.get("rotations_total"), 0.0)),
        "window_actions": round(sum(sum(v) for v in actions_by_kind.values())),
        "grafana_uid": "hermes-sweeper",
    }

    return {
        "ok": True,
        "range": range_key,
        "since": since,
        "now": until,
        "bucket_s": bucket_s,
        "has_series": has_any,
        "sweeps": sweeps,
        "actions": actions_by_kind,
        "tokens": {
            "hermes_compacted": tok_compacted,
            "hermes_rotated": tok_rotated,
            "agy_rotated": tok_agy_rotated,
            "agy_prestaged": tok_agy_prestaged,
        },
        "summary": summary,
    }
