"""Persistent sparse exponential histograms, owned by a database, not a process."""
import bisect
import json
import math
import time
import uuid
from typing import Any

METADATA_NAME = 'otlp.histogram.v3'
MAX_SERIES = 90
PHYSICAL_SERIES = 1600
SCALE = 5
MAX_SECONDS = 90 * 86400
# Compare normalized floats rather than rounding log2 near exact boundaries.
_EDGES = [math.exp2(i / 32) for i in range(32)]


def bucket_index(value):
    """ceil(log2(value)*32)-1, including subnormals and exact powers of two."""
    mantissa, exponent = math.frexp(value)
    return (exponent - 1) * 32 + bisect.bisect_left(_EDGES, mantissa * 2) - 1


def update(raw, observations, physical_limit=PHYSICAL_SERIES):
    """Called under the store write lock; admissions and drops never expire.

    Reserve count, sum and zero bucket for every logical labelset, plus one
    physical series per occupied positive bucket. Resource identity is fixed
    for the lifetime of this metadata; all host labelsets share its budget.
    """
    state: dict[str, Any] = json.loads(raw) if raw else dict(origin=uuid.uuid4().hex, start=time.time_ns(),
                                            at=0, rows={}, physical=0, drops={'range': 0, 'cap': 0})
    for name, labels, seconds in observations:
        if (name not in ('hermes_latency_seconds', 'hermes_turn_stage_seconds')
                or not isinstance(seconds, (int, float)) or isinstance(seconds, bool)
                or not math.isfinite(seconds) or not 0 <= seconds <= MAX_SECONDS):
            state['drops']['range'] += 1
            continue
        key = json.dumps([name, sorted(labels.items())], separators=(',', ':'))
        row = state['rows'].get(key)
        index = str(bucket_index(seconds)) if seconds else None
        cost = (3 if row is None else 0) + int(index is not None and (row is None or index not in row['buckets']))
        if ((row is None and len(state['rows']) >= MAX_SERIES)
                or state['physical'] + cost > min(PHYSICAL_SERIES, physical_limit)):
            state['drops']['cap'] += 1
            continue
        total = (row['sum'] if row else 0.0) + seconds
        if not math.isfinite(total):
            state['drops']['range'] += 1
            continue
        if row is None:
            row = state['rows'][key] = dict(buckets={}, zero=0, count=0, sum=0.0)
        state['physical'] += cost
        if index is None:
            row['zero'] += 1
        else:
            row['buckets'][index] = row['buckets'].get(index, 0) + 1
        row['count'] += 1
        row['sum'] = total
    state['at'] = max(time.time_ns() // 1000000, state['at'] + 1)
    points = []
    # All rows, even on an empty sampler tick: repairs lost queue deliveries.
    for key, saved in sorted(state['rows'].items()):
        name, labels = json.loads(key)
        buckets = {int(k): v for k, v in saved['buckets'].items()}
        lower, upper = (min(buckets), max(buckets)) if buckets else (0, -1)
        points.append((name, dict(
            attributes=[{'key': k, 'value': {'stringValue': v}} for k, v in labels],
            startTimeUnixNano=str(state['start']), timeUnixNano=str(state['at'] * 1000000),
            count=str(saved['count']), sum=saved['sum'], scale=SCALE,
            zeroCount=str(saved['zero']), zeroThreshold=0.0,
            positive={'offset': lower, 'bucketCounts': [str(buckets.get(i, 0)) for i in range(lower, upper + 1)]})))
    return json.dumps(state, separators=(',', ':'), allow_nan=False), (state['origin'], points)
