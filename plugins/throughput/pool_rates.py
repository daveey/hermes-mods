"""Reconciled CP run token observations (not the independent sampled IO chart)."""
from datetime import datetime, timezone
import time

from .cp_token_observations import lane_rate, number


def rates(body, now):
    """Project one bounded CP snapshot, preserving coverage and source time."""
    result = dict(source='cp_run_usage', total=None, observed_total=None,
                  coverage='unknown', lanes={}, lane_coverage={},
                  at=None, window_seconds=None, since=None, until=None,
                  basis='adjacent cumulative run samples; input + output',
                  population='CP card runs', freshness='unknown',
                  unattributed_tokens_per_min=None)
    if not isinstance(body, dict) or body.get('source') != 'cp_run_usage':
        return result
    try:
        stamp = datetime.fromisoformat(body['at'].replace('Z', '+00:00'))
        age = now - stamp.timestamp()
        window = body['window_seconds']
        if stamp.tzinfo is None or not number(window) or not 0 < window <= 3600:
            return result
    except (KeyError, TypeError, ValueError, OverflowError, OSError, AttributeError):
        return result
    result.update(at=body['at'], window_seconds=window,
                  since=stamp.timestamp() - window, until=stamp.timestamp())
    if not 0 <= age <= 90:
        result['freshness'] = 'stale' if age > 90 else 'unknown'
        return result
    result['freshness'] = 'fresh'
    rows = body.get('lanes')
    if not isinstance(rows, list) or len(rows) > 4096:
        return result
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('lane'), str) or not row['lane'] or row['lane'] in seen:
            return dict(result, freshness='unknown')
        seen.add(row['lane'])
    def coverage(row, rate):
        if rate is None:
            return 'unknown'
        return 'complete' if row.get('token_coverage') == 'complete' and not body.get('truncated') else 'partial'
    for row in rows:
        lane = row['lane']
        rate = lane_rate(row)
        result['lanes'][lane] = rate
        result['lane_coverage'][lane] = coverage(row, rate)
    total_row = body.get('total')
    if not isinstance(total_row, dict):
        return result
    total = lane_rate(total_row)
    cov = coverage(total_row, total)
    known_lanes = sum(v for v in result['lanes'].values() if v is not None)
    # A complete total must reconcile to complete lane rows. Rounding in CP's
    # independent per-row projections can differ by <= .01 per lane.
    if cov == 'complete':
        tolerance = .01 * max(1, len(rows))
        if (any(c != 'complete' for c in result['lane_coverage'].values())
                or total < known_lanes - tolerance):
            cov = 'partial'
        else:
            result['unattributed_tokens_per_min'] = max(0, round(total - known_lanes, 2))
    result.update(total=total, observed_total=total, coverage=cov)
    return result


def fetch(cp, store=None):
    """One CP read aligns total and lanes; no unrelated one-minute fallback."""
    now = time.time()
    try:
        body = cp('/v1/usage/spend') if callable(cp) else None
    except Exception:
        body = None
    return rates(body, now)
