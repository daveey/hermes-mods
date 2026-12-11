"""Bounded existing CP session observations; no per-card/session fanout.

Missing run/session reporting remains unknown, never zero.
"""
from datetime import datetime
import math

MAX_SESSIONS = 128
MAX_SAMPLES = 64


def timestamp(value):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            return parsed.timestamp() if parsed.tzinfo is not None else None
        except (ValueError, OverflowError, OSError):
            return None
    return None


def number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0 <= value <= 1e100 and math.isfinite(value))


def observed_tokens(row, since, until):
    """Sum only measured intervals wholly inside this minute. Never interpolate.

    Neither lifetime counters, CP's interpolated live_tokens_per_min, nor the
    synthetic (started_at, 0) anchor establish an observed interval. A flat pair
    of real observations DOES establish an explicit observed zero.
    """
    meta = row.get('metadata')
    samples = meta.get('lane_usage_samples') if isinstance(meta, dict) else None
    if not isinstance(samples, list) or not 2 <= len(samples) <= MAX_SAMPLES:
        return None
    start = timestamp(row.get('started_at'))
    end = timestamp(row.get('ended_at')) if row.get('ended_at') is not None else None
    if start is None or (row.get('ended_at') is not None and end is None):
        return None
    previous = None
    total = None
    for point in samples:
        if (not isinstance(point, list) or len(point) != 2
                or not all(number(v) for v in point)):
            return None
        at, counter = point
        if (at < start or (end is not None and at > end)
                or (previous is not None and (at <= previous[0] or counter < previous[1]))):
            return None
        # CP inserts this anchor even when no counter was observed at start.
        if previous is not None and previous[0] > start and since <= previous[0] < at <= until:
            total = (total or 0) + counter - previous[1]
        previous = point
    return total


def read(cp, minute):
    """Two fixed GETs, no pagination or detail requests, partial coverage only."""
    lanes, observations = {}, {}
    if not callable(cp):
        return lanes, observations

    def get(path, params=None):
        try:
            body = cp(path, params=params) if params is not None else cp(path)
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}

    inventory = get('/v1/lanes').get('lanes')
    if isinstance(inventory, list) and len(inventory) <= 4096:
        for lane in inventory:
            if isinstance(lane, dict) and isinstance(lane.get('name'), str) and lane['name']:
                lanes[lane['name']] = None
    sessions = get('/v1/sessions', {'include_archived': True,
                    'include_hidden': True, 'include_system': True,
                    'include_children': True, 'include_subagents': True,
                    'include_pinned': False, 'order': 'last_activity',
                    'limit': MAX_SESSIONS}).get('sessions')
    if isinstance(sessions, list) and len(sessions) <= MAX_SESSIONS:
        for row in sessions:
            if not isinstance(row, dict):
                continue
            sid = row.get('id')
            if not isinstance(sid, str) or not sid:
                continue
            meta = row.get('metadata')
            lane = meta.get('lane') if isinstance(meta, dict) else None
            if not isinstance(lane, str) or not lane:
                matches = [name for name in lanes if row.get('source') == 'cron'
                           and row.get('title') == 'repo-manager-' + name]
                lane = matches[0] if len(matches) == 1 else None
            value = observed_tokens(row, minute, minute + 60)
            if value is not None:
                observations[('session', sid)] = (lane, value)
                if lane:
                    lanes.setdefault(lane, None)
    return lanes, observations
