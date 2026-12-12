"""12-hour hourly problematic-worker history for the runners fleet status bar."""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
from typing import Any
import urllib.parse
import urllib.request

TROUBLE_HOURS = 12
HOUR_MS = 3_600_000
_HEALTHY_SENTINELS = frozenset({'ok', 'healthy', 'pass', 'passed', 'clear', 'none', 'false'})
_BAD_HG_STATUSES = frozenset({'blocked', 'tripped', 'failed', 'unhealthy', 'error'})
_history_lock = threading.Lock()
_history_buckets: dict[int, int] = {}
_history_loaded = False
_vm_lock = threading.Lock()
_vm_cache: dict[str, Any] = {'at': 0.0, 'buckets': {}}


def _history_path() -> Path:
    return Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes') / 'cache' / 'runners-trouble-history.json'


def _is_non_healthy_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip()) and val.strip().lower() not in _HEALTHY_SENTINELS


def is_machine_problematic(m: dict[str, Any], now_ms: int) -> bool:
    """Return True if a gateway machine row has an active trouble matching frontend workerTroubles."""
    if not isinstance(m, dict):
        return False
    state = m.get('state')
    if state in ('stopped', 'asleep', 'unknown', 'launching'):
        return False
    hold_reason = m.get('hold_reason')
    if isinstance(hold_reason, str) and hold_reason.startswith('worker-scaler: enrolling '):
        return False
    if state == 'lost':
        return True
    meta = m.get('metadata') if isinstance(m.get('metadata'), dict) else {}
    if _is_non_healthy_str(m.get('claim_blocked_reason') or meta.get('claim_blocked_reason')):
        return True
    hg = m.get('health_guard') if 'health_guard' in m else meta.get('health_guard')
    if hg is False or _is_non_healthy_str(hg):
        return True
    if isinstance(hg, dict):
        status_str = hg.get('status')
        bad_status = isinstance(status_str, str) and status_str.strip().lower() in _BAD_HG_STATUSES
        if (hg.get('blocked') is True or hg.get('claim_blocked') is True or hg.get('ok') is False
                or bad_status or _is_non_healthy_str(hg.get('claim_blocked_reason'))):
            return True
    hold_val = m.get('claim_hold_reason') if m.get('claim_hold_reason') is not None else meta.get('claim_hold_reason')
    if hold_val is None and isinstance(hg, dict):
        hold_val = hg.get('claim_hold_reason')
    if _is_non_healthy_str(hold_val):
        return True
    amb = m.get('ambiguous_claim_hold') if 'ambiguous_claim_hold' in m else meta.get('ambiguous_claim_hold')
    if amb is None and isinstance(hg, dict):
        amb = hg.get('ambiguous_claim_hold')
    if amb is True or _is_non_healthy_str(amb):
        return True
    if isinstance(amb, dict) and amb.get('active') is not False and amb.get('held') is not False:
        if amb.get('active') is True or amb.get('held') is True or _is_non_healthy_str(amb.get('reason') or amb.get('message')):
            return True
    ce = m.get('claim_errors') if 'claim_errors' in m else meta.get('claim_errors')
    if ce is None and isinstance(hg, dict):
        ce = hg.get('claim_errors')
    if isinstance(ce, (int, float)) and not isinstance(ce, bool) and ce >= 2:
        return True
    if isinstance(ce, list) and len(ce) >= 2:
        return True
    if isinstance(ce, dict):
        raw_cnt = ce.get('count') if isinstance(ce.get('count'), (int, float)) else ce.get('consecutive', 0)
        if isinstance(raw_cnt, (int, float)) and not isinstance(raw_cnt, bool) and raw_cnt >= 2:
            return True
    if state == 'draining':
        hold_at = m.get('hold_at')
        if isinstance(hold_at, (int, float)):
            hold_ms = hold_at * 1000.0 if 0 < hold_at < 1e11 else float(hold_at)
            drain_s = max(0.0, (now_ms - hold_ms) / 1000.0)
            busy = m.get('busy_slots') if isinstance(m.get('busy_slots'), int) else len(m.get('running') or [])
            if (busy == 0 and drain_s >= 900.0) or (busy > 0 and drain_s >= 7200.0):
                return True
    load = m.get('load') if isinstance(m.get('load'), dict) else (m.get('metrics') if isinstance(m.get('metrics'), dict) else None)
    age_s = None
    if isinstance(m.get('metrics_age_s'), (int, float)):
        age_s = max(0.0, float(m['metrics_age_s']))
    elif load and isinstance(load.get('age_s'), (int, float)):
        age_s = max(0.0, float(load['age_s']))
    elif load and isinstance(load.get('at'), (int, float)):
        raw_at = float(load['at'])
        at_ms = raw_at * 1000.0 if 0 < raw_at < 1e11 else raw_at
        age_s = max(0.0, (now_ms - at_ms) / 1000.0)
    stale = state == 'active' and age_s is not None and age_s >= 1800.0
    if stale:
        return True
    if load and not stale:
        disk_gb = load.get('disk_free_gb')
        if isinstance(disk_gb, (int, float)) and disk_gb < 30.0:
            return True
    return False


def query_vm_trouble_buckets(now_ms: int) -> dict[int, int]:
    """Query VictoriaMetrics for 12h hourly problematic worker counts (cached 60s; preserves cache on error)."""
    now_s = time.monotonic()
    with _vm_lock:
        if now_s - _vm_cache['at'] < 60.0:
            return dict(_vm_cache['buckets'])
        prev_buckets = dict(_vm_cache['buckets'])
    vm_url = (os.environ.get('HERMES_VM_URL') or 'http://127.0.0.1:8428').rstrip('/')
    end_s = int(now_ms // 1000)
    start_s = end_s - TROUBLE_HOURS * 3600
    expr = 'count((hermes_worker_disk_free_ratio < 0.2) or (hermes_worker_unit_failed > 0) or (hermes_worker_metrics_age_seconds > 1800))'
    buckets: dict[int, int] = {}
    ok = False
    try:
        qs = urllib.parse.urlencode({'query': expr, 'start': start_s, 'end': end_s, 'step': '3600'})
        with urllib.request.urlopen(f'{vm_url}/api/v1/query_range?{qs}', timeout=1.5) as resp:
            payload = json.loads(resp.read().decode('utf-8'))
        for series in (payload.get('data') or {}).get('result') or []:
            for ts, raw_val in series.get('values') or []:
                try:
                    hour_ms = (int(float(ts) * 1000) // HOUR_MS) * HOUR_MS
                    val = max(0, int(round(float(raw_val))))
                    buckets[hour_ms] = max(buckets.get(hour_ms, 0), val)
                except (TypeError, ValueError):
                    continue
        ok = True
    except Exception:
        pass
    with _vm_lock:
        _vm_cache['at'] = time.monotonic()
        if ok:
            _vm_cache['buckets'] = buckets
            return dict(buckets)
        return dict(_vm_cache['buckets'] or prev_buckets)


def record_and_build_trouble_history(
    machines: list[dict[str, Any]],
    now_ms: int,
    *,
    vm_buckets: dict[int, int] | None = None,
) -> list[dict[str, int]]:
    """Record live problematic worker count and return 12 hourly buckets (oldest -> newest)."""
    global _history_loaded
    current = sum(1 for m in machines if is_machine_problematic(m, now_ms))
    now_hour = (now_ms // HOUR_MS) * HOUR_MS
    cutoff = now_hour - (TROUBLE_HOURS - 1) * HOUR_MS
    if vm_buckets is None:
        vm_buckets = query_vm_trouble_buckets(now_ms)
    with _history_lock:
        if not _history_loaded:
            _history_loaded = True
            try:
                raw = json.loads(_history_path().read_text('utf-8'))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        h_ms = int(k)
                        if h_ms >= cutoff and isinstance(v, int) and v >= 0:
                            _history_buckets[h_ms] = max(_history_buckets.get(h_ms, 0), v)
            except Exception:
                pass
        prev_peak = _history_buckets.get(now_hour, 0)
        new_peak = max(prev_peak, current)
        changed = new_peak != prev_peak or any(k < cutoff for k in _history_buckets)
        _history_buckets[now_hour] = new_peak
        for k in [k for k in _history_buckets if k < cutoff]:
            del _history_buckets[k]
        if changed:
            try:
                p = _history_path()
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_suffix('.tmp')
                tmp.write_text(json.dumps({str(k): v for k, v in _history_buckets.items()}), 'utf-8')
                tmp.replace(p)
            except Exception:
                pass
        series = []
        for i in range(TROUBLE_HOURS):
            h_ms = cutoff + i * HOUR_MS
            cnt = current if i == TROUBLE_HOURS - 1 else max(_history_buckets.get(h_ms, 0), vm_buckets.get(h_ms, 0))
            series.append({'at': h_ms, 'count': cnt})
        return series
