"""Read-only gateway execution timing reader for loop-accounting and request-stages.

Pure stdlib, bounded IO, never opens SQLite, and never retains raw URLs,
query strings, session/task IDs, prompts, or credentials.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any

CATEGORIES = ('http', 'rpc', 'turn_stages', 'api_server', 'control')
LATENCY_BOUNDS_MS = (
    1, 2, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000, 60000,
)
DEFAULT_MAX_STAGE_BYTES = 2 * 1024 * 1024
MAX_ROWS_PER_CATEGORY = 60
MAX_LOOPS = 30
MAX_SLOW_SPANS = 50
MAX_SLOW_CALLBACKS = 15
SLOW_STAGE_THRESHOLD_MS = 250.0

_SAFE_KEY_RE = re.compile(r'^[A-Za-z0-9_.:/{} -]{1,120}$')
_SAFE_IDENT_RE = re.compile(r'^[A-Za-z0-9_.:/\-?() ]{1,120}$')
_HEX_OR_UUID_RE = re.compile(
    r'^(?:[0-9a-fA-F]{8,}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|\d{4,})$'
)
_KNOWN_DYNAMIC_PARENTS = {
    'sessions': '{session_id}',
    'session-state': '{session_id}',
    'jobs': '{job_id}',
    'runs': '{run_id}',
    'tasks': '{task_id}',
}
_STATIC_SEGMENTS = frozenset({
    'search', 'stats', 'empty', 'count', 'import', 'prune', 'bulk-delete',
    'actions', 'stamps', 'tree', 'options', 'detailed', 'messages', 'timeline',
    'around', 'mutation-snapshot', 'latest-descendant', 'outcome', 'export',
    'chat', 'stream', 'fork', 'runs', 'projects', 'sessions',
})


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _sanitize_key(key: Any, *, fallback: str = 'other') -> str:
    if not isinstance(key, str):
        return fallback
    cleaned = key.strip()
    if not cleaned or '?' in cleaned or '#' in cleaned or '..' in cleaned:
        return fallback
    if not _SAFE_KEY_RE.fullmatch(cleaned):
        return fallback
    return cleaned


def _sanitize_ident(name: Any, *, fallback: str = 'unknown') -> str:
    if not isinstance(name, str):
        return fallback
    cleaned = ' '.join(name.strip().split())
    if not cleaned:
        return fallback
    if len(cleaned) > 120:
        cleaned = cleaned[:117] + '...'
    if not _SAFE_IDENT_RE.fullmatch(cleaned):
        cleaned = re.sub(r'[^A-Za-z0-9_.:/\-?() ]+', '_', cleaned)[:120]
    return cleaned or fallback


def normalize_stage_route(method: Any, path: Any) -> str:
    """Normalize a request-stages method + path without retaining raw IDs or queries."""
    verb = str(method or 'GET').upper().strip()
    if not re.fullmatch(r'[A-Z]{2,10}', verb):
        verb = 'GET'
    if not isinstance(path, str) or not path.startswith('/'):
        return f'{verb} other'
    clean_path = path.split('?', 1)[0].split('#', 1)[0]
    if clean_path.startswith('/p/'):
        parts = clean_path.split('/', 3)
        clean_path = '/' + parts[3] if len(parts) > 3 else '/'
    if len(clean_path) > 1 and clean_path.endswith('/'):
        clean_path = clean_path[:-1]
    segs = [s for s in clean_path.split('/')[1:] if s]
    if not segs or len(segs) > 10:
        return f'{verb} other'
    out: list[str] = []
    for idx, seg in enumerate(segs):
        parent = segs[idx - 1] if idx > 0 else ''
        if seg.startswith('{') and seg.endswith('}'):
            out.append(seg)
        elif parent in _KNOWN_DYNAMIC_PARENTS and seg not in _STATIC_SEGMENTS:
            out.append(_KNOWN_DYNAMIC_PARENTS[parent])
        elif _HEX_OR_UUID_RE.fullmatch(seg) or len(seg) > 48:
            out.append('{id}')
        elif not re.fullmatch(r'[A-Za-z0-9._-]+', seg):
            out.append('{id}')
        else:
            out.append(seg)
    normalized = f"{verb} /{'/'.join(out)}"
    return _sanitize_key(normalized, fallback=f'{verb} other')


def _percentile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    idx = min(len(sorted_values) - 1, max(0, int(math.ceil(len(sorted_values) * q)) - 1))
    return round(sorted_values[idx], 2)


def _estimate_quantiles_from_buckets(
    buckets: list[int],
    total: int,
    bounds_ms: list[float] | tuple[float, ...] = LATENCY_BOUNDS_MS,
) -> tuple[float | None, float | None, float | None]:
    if total <= 0 or not buckets:
        return None, None, None
    results: list[float | None] = []
    upper_fallback = float(bounds_ms[-1]) if bounds_ms else 60000.0
    for q in (0.50, 0.90, 0.99):
        target = max(1, int((total * q) + 0.999999))
        seen = 0
        est = upper_fallback
        for idx, count in enumerate(buckets):
            seen += max(0, _safe_int(count))
            if seen >= target:
                est = float(bounds_ms[idx]) if idx < len(bounds_ms) else upper_fallback
                break
        results.append(round(est, 2))
    return results[0], results[1], results[2]


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _load_loop_accounting(root: Path, now: float) -> list[dict[str, Any]]:
    folder = root / 'run' / 'loop-accounting'
    if not folder.is_dir():
        return []
    candidates: list[dict[str, Any]] = []
    try:
        files = sorted(folder.glob('*.json'))
    except OSError:
        return []
    for path in files:
        try:
            if path.stat().st_size > 16 * 1024 * 1024:
                continue
            raw = json.loads(path.read_text(encoding='utf-8', errors='replace'))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        pid = _safe_int(raw.get('pid'))
        role = _sanitize_ident(raw.get('role') or 'unknown', fallback='unknown')
        written_at = _safe_float(raw.get('written_at'))
        if written_at <= 0:
            try:
                written_at = path.stat().st_mtime
            except OSError:
                written_at = 0.0
        candidates.append({
            'path': str(path.name),
            'pid': pid,
            'role': role,
            'written_at': written_at,
            'alive': _pid_alive(pid),
            'fresh': (now - written_at) <= 300 if written_at > 0 else False,
            'data': raw,
        })

    by_role: dict[str, dict[str, Any]] = {}
    for entry in candidates:
        role = entry['role']
        prev = by_role.get(role)
        # Prefer alive/fresh snapshots first, then most recent written_at.
        score = (1 if (entry['alive'] or entry['fresh']) else 0, entry['written_at'], entry['pid'])
        if prev is None:
            by_role[role] = {**entry, '_score': score}
        elif score > prev['_score']:
            by_role[role] = {**entry, '_score': score}

    role_order = {'gateway': 0, 'serve': 1}
    selected = sorted(
        by_role.values(),
        key=lambda e: (role_order.get(e['role'], 9), -e['written_at']),
    )
    for item in selected:
        item.pop('_score', None)
    return selected


def _merge_bucket_row(acc: dict[str, Any], row: dict[str, Any], bounds_ms: list[float]) -> None:
    count = max(0, _safe_int(row.get('count')))
    acc['count'] += count
    acc['errors'] += max(0, _safe_int(row.get('errors')))
    acc['wall_ms_sum'] += max(0.0, _safe_float(row.get('wall_ms_sum')))
    acc['wall_ms_max'] = max(acc['wall_ms_max'], max(0.0, _safe_float(row.get('wall_ms_max'))))
    acc['cpu_ms_sum'] += max(0.0, _safe_float(row.get('cpu_ms_sum')))
    acc['ttfb_ms_sum'] += max(0.0, _safe_float(row.get('ttfb_ms_sum')))
    acc['ttfb_ms_max'] = max(acc['ttfb_ms_max'], max(0.0, _safe_float(row.get('ttfb_ms_max'))))
    acc['queue_ms_sum'] += max(0.0, _safe_float(row.get('queue_ms_sum')))
    acc['queue_ms_max'] = max(acc['queue_ms_max'], max(0.0, _safe_float(row.get('queue_ms_max'))))
    buckets = row.get('buckets')
    if isinstance(buckets, list) and len(buckets) == len(bounds_ms) + 1:
        if not acc['buckets']:
            acc['buckets'] = [0] * len(buckets)
        for i, val in enumerate(buckets):
            acc['buckets'][i] += max(0, _safe_int(val))
    elif not acc['buckets']:
        # Preserve pre-computed quantiles when a snapshot omits raw buckets.
        for field in ('p50_ms', 'p90_ms', 'p99_ms'):
            if row.get(field) is not None:
                prev = acc.get(field)
                val = _safe_float(row.get(field))
                acc[field] = val if prev is None else max(prev, val)


def _finalize_bucket_row(key: str, acc: dict[str, Any], bounds_ms: list[float]) -> dict[str, Any]:
    count = acc['count']
    if acc['buckets']:
        p50, p90, p99 = _estimate_quantiles_from_buckets(acc['buckets'], count, bounds_ms)
    else:
        p50, p90, p99 = acc.get('p50_ms'), acc.get('p90_ms'), acc.get('p99_ms')
    avg_ms = round(acc['wall_ms_sum'] / count, 2) if count > 0 else None
    cpu_avg_ms = round(acc['cpu_ms_sum'] / count, 2) if count > 0 and acc['cpu_ms_sum'] > 0 else 0.0
    ttfb_avg_ms = round(acc['ttfb_ms_sum'] / count, 2) if count > 0 and acc['ttfb_ms_sum'] > 0 else None
    queue_avg_ms = round(acc['queue_ms_sum'] / count, 2) if count > 0 and acc['queue_ms_sum'] > 0 else None
    return {
        'key': key,
        'count': count,
        'errors': acc['errors'],
        'p50_ms': p50,
        'p90_ms': p90,
        'p99_ms': p99,
        'avg_ms': avg_ms,
        'max_ms': round(acc['wall_ms_max'], 2) if count > 0 else None,
        'wall_ms_sum': round(acc['wall_ms_sum'], 2),
        'cpu_ms_sum': round(acc['cpu_ms_sum'], 2),
        'cpu_avg_ms': cpu_avg_ms,
        'ttfb_avg_ms': ttfb_avg_ms,
        'ttfb_max_ms': round(acc['ttfb_ms_max'], 2) if acc['ttfb_ms_max'] > 0 else None,
        'queue_avg_ms': queue_avg_ms,
        'queue_max_ms': round(acc['queue_ms_max'], 2) if acc['queue_ms_max'] > 0 else None,
        'source': 'execution_timings',
    }


def _empty_acc() -> dict[str, Any]:
    return {
        'count': 0,
        'errors': 0,
        'wall_ms_sum': 0.0,
        'wall_ms_max': 0.0,
        'cpu_ms_sum': 0.0,
        'ttfb_ms_sum': 0.0,
        'ttfb_ms_max': 0.0,
        'queue_ms_sum': 0.0,
        'queue_ms_max': 0.0,
        'buckets': [],
        'p50_ms': None,
        'p90_ms': None,
        'p99_ms': None,
    }


def _extract_execution_timings(
    selected: list[dict[str, Any]],
) -> tuple[bool, dict[str, dict[str, Any]], list[dict[str, Any]]]:
    has_any = False
    bounds_ms: list[float] = list(LATENCY_BOUNDS_MS)
    merged_totals: dict[str, dict[str, Any]] = {cat: _empty_acc() for cat in CATEGORIES}
    merged_keys: dict[str, dict[str, dict[str, Any]]] = {cat: {} for cat in CATEGORIES}
    slow_spans: list[dict[str, Any]] = []

    for entry in selected:
        et = entry['data'].get('execution_timings')
        if not isinstance(et, dict):
            continue
        has_any = True
        if isinstance(et.get('bounds_ms'), list) and et['bounds_ms']:
            bounds_ms = [_safe_float(x) for x in et['bounds_ms']]
        cats = et.get('categories')
        if isinstance(cats, dict):
            for cat in CATEGORIES:
                cdata = cats.get(cat)
                if not isinstance(cdata, dict):
                    continue
                if isinstance(cdata.get('totals'), dict):
                    _merge_bucket_row(merged_totals[cat], cdata['totals'], bounds_ms)
                keys = cdata.get('keys')
                if isinstance(keys, dict):
                    for raw_key, row in keys.items():
                        if not isinstance(row, dict):
                            continue
                        safe_k = _sanitize_key(raw_key)
                        acc = merged_keys[cat].setdefault(safe_k, _empty_acc())
                        _merge_bucket_row(acc, row, bounds_ms)
        raw_slow = et.get('slow_spans')
        if isinstance(raw_slow, list):
            for item in raw_slow:
                if not isinstance(item, dict):
                    continue
                cat = item.get('category') if item.get('category') in CATEGORIES else 'other'
                slow_spans.append({
                    'category': cat,
                    'key': _sanitize_key(item.get('key')),
                    'wall_ms': round(max(0.0, _safe_float(item.get('wall_ms'))), 2),
                    'cpu_ms': round(max(0.0, _safe_float(item.get('cpu_ms'))), 2),
                    'ttfb_ms': round(max(0.0, _safe_float(item.get('ttfb_ms'))), 2) if item.get('ttfb_ms') is not None else None,
                    'queue_ms': round(max(0.0, _safe_float(item.get('queue_ms'))), 2) if item.get('queue_ms') is not None else None,
                    'error': bool(item.get('error')),
                    'status': _safe_int(item['status']) if item.get('status') is not None else None,
                    'at': _safe_float(item.get('at')),
                    'role': entry['role'],
                })

    categories_out: dict[str, dict[str, Any]] = {}
    for cat in CATEGORIES:
        rows = [
            _finalize_bucket_row(k, acc, bounds_ms)
            for k, acc in merged_keys[cat].items()
            if acc['count'] > 0
        ]
        rows.sort(key=lambda r: (r['wall_ms_sum'], r['count']), reverse=True)
        categories_out[cat] = {
            'source': 'execution_timings' if merged_totals[cat]['count'] > 0 else 'none',
            'totals': _finalize_bucket_row('total', merged_totals[cat], bounds_ms),
            'rows': rows[:MAX_ROWS_PER_CATEGORY],
        }

    slow_spans.sort(key=lambda s: (s['at'], s['wall_ms']), reverse=True)
    return has_any, categories_out, slow_spans[:MAX_SLOW_SPANS]


def _pick_request_stages_file(root: Path, selected: list[dict[str, Any]]) -> Path | None:
    logs_dir = root / 'logs'
    if not logs_dir.is_dir():
        return None
    for entry in selected:
        if entry['role'] == 'gateway' and entry['pid'] > 0:
            candidate = logs_dir / f"request-stages-{entry['pid']}.jsonl"
            if candidate.is_file():
                return candidate
    for entry in selected:
        if entry['pid'] > 0:
            candidate = logs_dir / f"request-stages-{entry['pid']}.jsonl"
            if candidate.is_file():
                return candidate
    best: tuple[float, Path] | None = None
    try:
        for path in logs_dir.glob('request-stages-*.jsonl'):
            if 'desktop' in path.name:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if best is None or mtime > best[0]:
                best = (mtime, path)
    except OSError:
        return None
    return best[1] if best else None


def _parse_request_stages(
    path: Path | None,
    *,
    max_bytes: int = DEFAULT_MAX_STAGE_BYTES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    if path is None or not path.is_file():
        return [], [], 0
    try:
        size = path.stat().st_size
        with path.open('rb') as handle:
            if size > max_bytes > 0:
                handle.seek(size - max_bytes)
                raw_bytes = handle.read(max_bytes)
                # Discard partial leading line.
                newline = raw_bytes.find(b'\n')
                raw_bytes = raw_bytes[newline + 1:] if newline != -1 else b''
            else:
                raw_bytes = handle.read()
    except OSError:
        return [], [], 0

    requests: dict[str, dict[str, Any]] = {}
    for line in raw_bytes.decode('utf-8', errors='replace').splitlines():
        if not line or line[0] != '{':
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        rid = event.get('id')
        stage = event.get('stage')
        if not isinstance(rid, str) or not rid or not isinstance(stage, str):
            continue
        rec = requests.setdefault(rid, {
            'method': None,
            'path': None,
            'stages': {},
            'phase_starts': {},
            'phases': {},
            'status': None,
            'bytes': 0,
            'utc_ns': 0,
        })
        if event.get('method') and not rec['method']:
            rec['method'] = event['method']
        if event.get('path') and not rec['path']:
            rec['path'] = event['path']
        mono = _safe_int(event.get('mono_ns'))
        utc = _safe_int(event.get('utc_ns'))
        if utc > rec['utc_ns']:
            rec['utc_ns'] = utc
        if event.get('status') is not None:
            rec['status'] = _safe_int(event.get('status'))
        if event.get('bytes') is not None:
            rec['bytes'] = max(rec['bytes'], max(0, _safe_int(event.get('bytes'))))
        if mono <= 0:
            continue
        if stage == 'read_phase_start':
            phase = _sanitize_ident(event.get('phase') or 'phase', fallback='phase')
            rec['phase_starts'][phase] = mono
        elif stage == 'read_phase_end':
            phase = _sanitize_ident(event.get('phase') or 'phase', fallback='phase')
            start_ns = rec['phase_starts'].pop(phase, None)
            if start_ns is not None and mono >= start_ns:
                rec['phases'][phase] = rec['phases'].get(phase, 0.0) + (mono - start_ns) / 1_000_000.0
        elif stage not in rec['stages']:
            rec['stages'][stage] = mono
        elif stage in ('response_end', 'app_exit', 'read_worker_end'):
            rec['stages'][stage] = max(rec['stages'][stage], mono)

    by_route: dict[str, dict[str, Any]] = {}
    slow_samples: list[dict[str, Any]] = []
    completed = 0

    for rec in requests.values():
        stages = rec['stages']
        start_ns = stages.get('ingress') or stages.get('handler_dispatch')
        end_ns = stages.get('app_exit') or stages.get('response_end') or stages.get('response_start')
        if not start_ns or not end_ns or end_ns < start_ns:
            continue
        completed += 1
        route = normalize_stage_route(rec['method'], rec['path'])
        total_ms = (end_ns - start_ns) / 1_000_000.0

        def delta_ms(a: str, b: str) -> float | None:
            ta, tb = stages.get(a), stages.get(b)
            if ta and tb and tb >= ta:
                return (tb - ta) / 1_000_000.0
            return None

        ttfb_ms = delta_ms('ingress', 'response_start')
        dispatch_ms = delta_ms('ingress', 'handler_dispatch')
        group_wait_ms = (
            delta_ms('read_group_wait', 'read_admission_wait')
            or delta_ms('read_group_wait', 'read_runner_submit')
            or delta_ms('read_group_wait', 'read_worker_start')
        )
        worker_ms = delta_ms('read_worker_start', 'read_worker_end')
        is_error = rec['status'] is not None and rec['status'] >= 500

        bucket = by_route.setdefault(route, {
            'totals': [],
            'ttfb': [],
            'dispatch': [],
            'group_wait': [],
            'worker': [],
            'bytes_sum': 0,
            'errors': 0,
            'phases': {},
        })
        bucket['totals'].append(total_ms)
        if ttfb_ms is not None:
            bucket['ttfb'].append(ttfb_ms)
        if dispatch_ms is not None:
            bucket['dispatch'].append(dispatch_ms)
        if group_wait_ms is not None:
            bucket['group_wait'].append(group_wait_ms)
        if worker_ms is not None:
            bucket['worker'].append(worker_ms)
        bucket['bytes_sum'] += rec['bytes']
        if is_error:
            bucket['errors'] += 1
        for pname, pms in rec['phases'].items():
            bucket['phases'].setdefault(pname, []).append(pms)

        if total_ms >= SLOW_STAGE_THRESHOLD_MS:
            slow_samples.append({
                'category': 'http',
                'key': route,
                'wall_ms': round(total_ms, 2),
                'cpu_ms': 0.0,
                'ttfb_ms': round(ttfb_ms, 2) if ttfb_ms is not None else None,
                'queue_ms': round(group_wait_ms, 2) if group_wait_ms is not None else None,
                'worker_ms': round(worker_ms, 2) if worker_ms is not None else None,
                'error': is_error,
                'status': rec['status'],
                'at': round(rec['utc_ns'] / 1e9, 3) if rec['utc_ns'] else 0.0,
                'role': 'gateway',
            })

    rows: list[dict[str, Any]] = []
    for route, b in by_route.items():
        totals = sorted(b['totals'])
        n = len(totals)
        wall_sum = sum(totals)
        phases_out = []
        for pname, vals in b['phases'].items():
            svals = sorted(vals)
            psum = sum(svals)
            phases_out.append({
                'name': pname,
                'count': len(svals),
                'p50_ms': _percentile(svals, 0.50),
                'p90_ms': _percentile(svals, 0.90),
                'max_ms': round(svals[-1], 2),
                'avg_ms': round(psum / len(svals), 2),
                'share': round(min(1.0, psum / wall_sum), 3) if wall_sum > 0 else None,
            })
        phases_out.sort(key=lambda p: (p['avg_ms'] * p['count']), reverse=True)
        rows.append({
            'key': route,
            'count': n,
            'errors': b['errors'],
            'p50_ms': _percentile(totals, 0.50),
            'p90_ms': _percentile(totals, 0.90),
            'p99_ms': _percentile(totals, 0.99),
            'avg_ms': round(wall_sum / n, 2),
            'max_ms': round(totals[-1], 2),
            'wall_ms_sum': round(wall_sum, 2),
            'cpu_ms_sum': 0.0,
            'cpu_avg_ms': 0.0,
            'ttfb_avg_ms': round(sum(b['ttfb']) / len(b['ttfb']), 2) if b['ttfb'] else None,
            'ttfb_max_ms': round(max(b['ttfb']), 2) if b['ttfb'] else None,
            'dispatch_avg_ms': round(sum(b['dispatch']) / len(b['dispatch']), 2) if b['dispatch'] else None,
            'queue_avg_ms': round(sum(b['group_wait']) / len(b['group_wait']), 2) if b['group_wait'] else None,
            'queue_max_ms': round(max(b['group_wait']), 2) if b['group_wait'] else None,
            'worker_avg_ms': round(sum(b['worker']) / len(b['worker']), 2) if b['worker'] else None,
            'worker_max_ms': round(max(b['worker']), 2) if b['worker'] else None,
            'avg_kb': round((b['bytes_sum'] / n) / 1024.0, 1) if b['bytes_sum'] > 0 else 0.0,
            'total_mb': round(b['bytes_sum'] / (1024.0 * 1024.0), 2),
            'phases': phases_out[:12],
            'source': 'request_stages',
        })

    rows.sort(key=lambda r: (r['wall_ms_sum'], r['count']), reverse=True)
    slow_samples.sort(key=lambda s: (s['at'], s['wall_ms']), reverse=True)
    return rows[:MAX_ROWS_PER_CATEGORY], slow_samples[:MAX_SLOW_SPANS], completed


def _extract_http_volume(selected: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    totals = {
        'requests_started': 0,
        'response_finished': 0,
        'failed': 0,
        'cancelled': 0,
        'inflight': 0,
        'request_body_bytes': 0,
        'response_body_bytes': 0,
    }
    routes: dict[str, dict[str, Any]] = {}
    for entry in selected:
        http = entry['data'].get('http')
        if not isinstance(http, dict):
            continue
        t = http.get('totals')
        if isinstance(t, dict):
            for k in totals:
                totals[k] += max(0, _safe_int(t.get(k)))
        raw_routes = http.get('routes')
        if isinstance(raw_routes, dict):
            for raw_key, info in raw_routes.items():
                if not isinstance(info, dict):
                    continue
                key = _sanitize_key(raw_key)
                acc = routes.setdefault(key, {
                    'requests': 0,
                    'failed': 0,
                    'cancelled': 0,
                    'inflight': 0,
                    'response_bytes': 0,
                    'request_bytes': 0,
                })
                acc['requests'] += max(0, _safe_int(info.get('response_finished') or info.get('requests_started')))
                acc['failed'] += max(0, _safe_int(info.get('failed')))
                acc['cancelled'] += max(0, _safe_int(info.get('cancelled')))
                acc['inflight'] += max(0, _safe_int(info.get('inflight')))
                acc['response_bytes'] += max(0, _safe_int(info.get('response_body_bytes')))
                acc['request_bytes'] += max(0, _safe_int(info.get('request_body_bytes')))
    return totals, routes


def _extract_processes_and_health(
    selected: list[dict[str, Any]],
    now: float,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    processes: list[dict[str, Any]] = []
    loops_out: list[dict[str, Any]] = []
    unaccounted_out: list[dict[str, Any]] = []
    gc_out: list[dict[str, Any]] = []
    slow_cbs_out: list[dict[str, Any]] = []

    for entry in selected:
        data = entry['data']
        role = entry['role']
        uptime_s = max(0.0, _safe_float(data.get('uptime_s')))
        proc = data.get('process') if isinstance(data.get('process'), dict) else {}
        cpu_s = max(0.0, _safe_float(proc.get('cpu_s')))
        accounted_cpu_s = max(0.0, _safe_float(proc.get('accounted_cpu_s')))
        residual = data.get('residual') if isinstance(data.get('residual'), dict) else {}
        unaccounted_cpu_s = max(0.0, _safe_float(residual.get('process_unaccounted_cpu_s') or residual.get('unaccounted_cpu_s')))
        cores = round(cpu_s / uptime_s, 3) if uptime_s > 0 else 0.0
        accounted_pct = round(min(100.0, (accounted_cpu_s / cpu_s) * 100.0), 1) if cpu_s > 0 else 100.0

        gc = data.get('gc') if isinstance(data.get('gc'), dict) else {}
        gens = gc.get('generations') if isinstance(gc.get('generations'), dict) else {}
        gen2 = gens.get('2') if isinstance(gens.get('2'), dict) else {}
        for gen_key in ('0', '1', '2'):
            g = gens.get(gen_key)
            if not isinstance(g, dict):
                continue
            gc_out.append({
                'role': role,
                'generation': int(gen_key),
                'runs': max(0, _safe_int(g.get('runs'))),
                'wall_s': round(max(0.0, _safe_float(g.get('wall_s'))), 2),
                'cpu_s': round(max(0.0, _safe_float(g.get('cpu_s'))), 2),
                'max_wall_ms': round(max(0.0, _safe_float(g.get('max_wall_s'))) * 1000.0, 1),
                'collected': max(0, _safe_int(g.get('collected'))),
            })

        sc = data.get('slow_callbacks') if isinstance(data.get('slow_callbacks'), dict) else {}
        sc_count = max(0, _safe_int(sc.get('slow_callbacks')))
        sc_thresh_ms = round(max(0.0, _safe_float(sc.get('threshold_s', 0.1))) * 1000.0, 1)
        identities = sc.get('identities') if isinstance(sc.get('identities'), dict) else {}
        for raw_name, info in identities.items():
            if not isinstance(info, dict):
                continue
            slow_cbs_out.append({
                'role': role,
                'name': _sanitize_ident(raw_name),
                'count': max(0, _safe_int(info.get('count') or info.get('runs'))),
                'max_ms': round(max(0.0, _safe_float(info.get('max_s') or info.get('wall_max_s'))) * 1000.0, 1),
                'total_s': round(max(0.0, _safe_float(info.get('wall_s') or info.get('total_s'))), 2),
            })

        processes.append({
            'role': role,
            'pid': entry['pid'],
            'alive': entry['alive'],
            'uptime_s': round(uptime_s, 1),
            'age_s': round(max(0.0, now - entry['written_at']), 1) if entry['written_at'] > 0 else None,
            'cpu_s': round(cpu_s, 2),
            'accounted_cpu_s': round(accounted_cpu_s, 2),
            'unaccounted_cpu_s': round(unaccounted_cpu_s, 2),
            'cores': cores,
            'accounted_pct': accounted_pct,
            'gen2_runs': max(0, _safe_int(gen2.get('runs'))),
            'gen2_wall_s': round(max(0.0, _safe_float(gen2.get('wall_s'))), 2),
            'gen2_max_wall_ms': round(max(0.0, _safe_float(gen2.get('max_wall_s'))) * 1000.0, 1),
            'slow_callbacks': sc_count,
            'slow_callback_threshold_ms': sc_thresh_ms,
            'has_execution_timings': isinstance(data.get('execution_timings'), dict),
        })

        raw_loops = data.get('loops') if isinstance(data.get('loops'), dict) else {}
        for raw_name, linfo in raw_loops.items():
            if not isinstance(linfo, dict):
                continue
            runs = max(0, _safe_int(linfo.get('runs')))
            lcpu = max(0.0, _safe_float(linfo.get('cpu_s')))
            lwall = max(0.0, _safe_float(linfo.get('wall_s')))
            if runs == 0 and lcpu == 0.0 and lwall == 0.0:
                continue
            loops_out.append({
                'role': role,
                'name': _sanitize_ident(raw_name),
                'runs': runs,
                'skips': max(0, _safe_int(linfo.get('skips'))),
                'changes': max(0, _safe_int(linfo.get('changes'))),
                'errors': max(0, _safe_int(linfo.get('errors'))),
                'cpu_s': round(lcpu, 2),
                'wall_s': round(lwall, 2),
                'cpu_max_ms': round(max(0.0, _safe_float(linfo.get('cpu_max_s'))) * 1000.0, 1),
                'cpu_avg_ms': round((lcpu / runs) * 1000.0, 2) if runs > 0 else 0.0,
                'wall_avg_ms': round((lwall / runs) * 1000.0, 2) if runs > 0 else 0.0,
                'cpu_pct': round(min(100.0, (lcpu / cpu_s) * 100.0), 1) if cpu_s > 0 else 0.0,
            })

        families = residual.get('families') if isinstance(residual.get('families'), dict) else {}
        for raw_fam, finfo in families.items():
            if not isinstance(finfo, dict):
                continue
            fcpu = max(0.0, _safe_float(finfo.get('cpu_s')))
            funacct = max(0.0, _safe_float(finfo.get('unaccounted_cpu_s')))
            facct = max(0.0, _safe_float(finfo.get('accounted_cpu_s')))
            if fcpu <= 0.0 and funacct <= 0.0:
                continue
            unaccounted_out.append({
                'role': role,
                'family': _sanitize_ident(raw_fam),
                'cpu_s': round(fcpu, 2),
                'accounted_cpu_s': round(facct, 2),
                'unaccounted_cpu_s': round(funacct, 2),
                'unaccounted_pct': round(min(100.0, (funacct / fcpu) * 100.0), 1) if fcpu > 0 else 0.0,
            })

    loops_out.sort(key=lambda r: (r['cpu_s'], r['wall_s']), reverse=True)
    unaccounted_out.sort(key=lambda r: (r['unaccounted_cpu_s'], r['cpu_s']), reverse=True)
    slow_cbs_out.sort(key=lambda r: (r['total_s'], r['max_ms'], r['count']), reverse=True)
    return (
        processes,
        loops_out[:MAX_LOOPS],
        unaccounted_out[:20],
        gc_out,
        slow_cbs_out[:MAX_SLOW_CALLBACKS],
    )


def snapshot(
    root: Path | str,
    *,
    max_stage_bytes: int = DEFAULT_MAX_STAGE_BYTES,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the gateway execution telemetry payload for ``GET /v1/gateway``."""
    root = Path(root)
    now = time.time() if now is None else float(now)

    selected = _load_loop_accounting(root, now)
    has_et, categories, et_slow = _extract_execution_timings(selected)
    http_totals, http_routes = _extract_http_volume(selected)
    processes, loops, unaccounted, gc_rows, slow_cbs = _extract_processes_and_health(selected, now)

    stage_file = _pick_request_stages_file(root, selected)
    stage_rows, stage_slow, stage_sample_count = _parse_request_stages(stage_file, max_bytes=max_stage_bytes)
    stage_by_key = {row['key']: row for row in stage_rows}

    # Enrich HTTP category with request_stages phases/worker splits and http.routes byte volumes.
    http_cat = categories['http']
    if http_cat['rows']:
        for row in http_cat['rows']:
            st = stage_by_key.get(row['key'])
            if st:
                row['dispatch_avg_ms'] = st.get('dispatch_avg_ms')
                row['worker_avg_ms'] = st.get('worker_avg_ms')
                row['worker_max_ms'] = st.get('worker_max_ms')
                row['phases'] = st.get('phases', [])
                if row.get('queue_avg_ms') is None:
                    row['queue_avg_ms'] = st.get('queue_avg_ms')
                    row['queue_max_ms'] = st.get('queue_max_ms')
            vol = http_routes.get(row['key'])
            if vol and vol['requests'] > 0:
                row['avg_kb'] = round((vol['response_bytes'] / vol['requests']) / 1024.0, 1)
                row['total_mb'] = round(vol['response_bytes'] / (1024.0 * 1024.0), 2)
                row['inflight'] = vol['inflight']
    else:
        combined: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in stage_rows:
            enriched = dict(row)
            vol = http_routes.get(row['key'])
            if vol and vol['requests'] > 0:
                enriched['volume_requests'] = vol['requests']
                enriched['inflight'] = vol['inflight']
                enriched['total_mb'] = round(vol['response_bytes'] / (1024.0 * 1024.0), 2)
                enriched['avg_kb'] = round((vol['response_bytes'] / vol['requests']) / 1024.0, 1)
            combined.append(enriched)
            seen.add(row['key'])
        # Append high-volume routes from loop-accounting that were not in the stage tail.
        extra_routes = sorted(
            ((k, v) for k, v in http_routes.items() if k not in seen and v['requests'] > 0),
            key=lambda kv: (kv[1]['response_bytes'], kv[1]['requests']),
            reverse=True,
        )
        for key, vol in extra_routes:
            if len(combined) >= MAX_ROWS_PER_CATEGORY:
                break
            combined.append({
                'key': key,
                'count': vol['requests'],
                'errors': vol['failed'],
                'p50_ms': None,
                'p90_ms': None,
                'p99_ms': None,
                'avg_ms': None,
                'max_ms': None,
                'wall_ms_sum': 0.0,
                'cpu_ms_sum': 0.0,
                'cpu_avg_ms': 0.0,
                'ttfb_avg_ms': None,
                'ttfb_max_ms': None,
                'queue_avg_ms': None,
                'queue_max_ms': None,
                'avg_kb': round((vol['response_bytes'] / vol['requests']) / 1024.0, 1),
                'total_mb': round(vol['response_bytes'] / (1024.0 * 1024.0), 2),
                'inflight': vol['inflight'],
                'source': 'loop_accounting',
            })
        if stage_rows:
            http_cat['source'] = 'request_stages'
        elif combined:
            http_cat['source'] = 'loop_accounting'
        http_cat['rows'] = combined[:MAX_ROWS_PER_CATEGORY]
        http_cat['totals'] = {
            'key': 'total',
            'count': http_totals['response_finished'] or sum(r['count'] for r in stage_rows),
            'errors': http_totals['failed'] or sum(r['errors'] for r in stage_rows),
            'wall_ms_sum': round(sum(r['wall_ms_sum'] for r in stage_rows), 2),
            'p50_ms': None,
            'p90_ms': None,
            'p99_ms': None,
            'max_ms': max((r['max_ms'] for r in stage_rows if r['max_ms'] is not None), default=None),
            'source': http_cat['source'],
        }

    slow_spans = et_slow if et_slow else stage_slow

    total_cores = round(sum(p['cores'] for p in processes), 2)
    total_cpu = sum(p['cpu_s'] for p in processes)
    total_acct = sum(p['accounted_cpu_s'] for p in processes)
    accounted_pct = round(min(100.0, (total_acct / total_cpu) * 100.0), 1) if total_cpu > 0 else None
    gen2_runs = sum(p['gen2_runs'] for p in processes)
    gen2_max_wall_ms = max((p['gen2_max_wall_ms'] for p in processes), default=0.0)
    total_slow_cbs = sum(p['slow_callbacks'] for p in processes)
    http_requests = http_totals['response_finished'] or http_cat['totals']['count']
    http_response_mb = round(http_totals['response_body_bytes'] / (1024.0 * 1024.0), 1)

    return {
        'api': 1,
        'at': now,
        'has_execution_timings': has_et,
        'processes': processes,
        'summary': {
            'total_cores': total_cores,
            'accounted_pct': accounted_pct,
            'gen2_runs': gen2_runs,
            'gen2_max_wall_ms': round(gen2_max_wall_ms, 1),
            'slow_callbacks': total_slow_cbs,
            'http_requests': http_requests,
            'http_response_mb': http_response_mb,
            'stage_sample_count': stage_sample_count,
        },
        'categories': categories,
        'request_stages': stage_rows,
        'loops': loops,
        'unaccounted': unaccounted,
        'gc': gc_rows,
        'slow_callbacks': slow_cbs,
        'slow_spans': slow_spans,
    }
