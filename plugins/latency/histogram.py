"""Persistent fleet histogram state; transactions, not process IDs, own counters.

One authoritative Ledger store must serve a metrics destination. Its lifetime
admission list is never evicted: host/metric churn cannot create new VM series.
"""
import bisect
import json
import math
import time
import uuid
from typing import Any

METADATA_NAME = 'otlp.histogram.v2'
MAX_SERIES = 90


def _bounds():
    edges, value = [0.0, 1e-4 / 1.045], 1e-4
    while value < 1e6:
        edges.append(float('%.5g' % value))
        value *= 1.045
    return edges


BOUNDS = _bounds()
PHYSICAL_SERIES = MAX_SERIES * (len(BOUNDS) + 3)
assert PHYSICAL_SERIES <= 50000


def update(raw, observations):
    """Called under a cross-process DB write lock. Return state and snapshot.

    Out-of-range observations are deliberately lost, never clamped: an open
    overflow/underflow bucket cannot promise relative quantile accuracy.
    """
    state: dict[str, Any] = json.loads(raw) if raw else dict(origin=uuid.uuid4().hex, start=time.time_ns(), at=0, rows={})
    touched = set()
    for name, labels, seconds in observations:
        if (name not in ('hermes_latency_seconds', 'hermes_turn_stage_seconds')
                or not isinstance(seconds, (int, float)) or isinstance(seconds, bool)
                or not math.isfinite(seconds) or seconds < 0
                or (seconds != 0 and not BOUNDS[2] <= seconds <= BOUNDS[-1])):
            continue
        key = json.dumps([name, sorted(labels.items())], separators=(',', ':'))
        row: dict[str, Any] | None = state['rows'].get(key)
        if row is None:
            if len(state['rows']) >= MAX_SERIES:
                continue
            row = state['rows'][key] = dict(counts=[0] * (len(BOUNDS) + 1), count=0, sum=0.0)
        total = row['sum'] + seconds
        if not math.isfinite(total):
            continue
        row['counts'][bisect.bisect_left(BOUNDS, seconds)] += 1
        row['count'] += 1
        row['sum'] = total
        touched.add(key)
    # VM stores millisecond timestamps. Distinct committed snapshots must not
    # collide even when different workers race or their wall clocks go backwards.
    state['at'] = max(time.time_ns() // 1000000, state['at'] + 1)
    points = []
    for key in sorted(touched):
        name, labels = json.loads(key)
        saved = state['rows'][key]
        points.append((name, dict(
            attributes=[{'key': k, 'value': {'stringValue': v}} for k, v in labels],
            startTimeUnixNano=str(state['start']), timeUnixNano=str(state['at'] * 1000000),
            count=str(saved['count']), sum=saved['sum'], bucketCounts=[str(n) for n in saved['counts']],
            explicitBounds=BOUNDS)))
    return json.dumps(state, separators=(',', ':'), allow_nan=False), (state['origin'], points)
