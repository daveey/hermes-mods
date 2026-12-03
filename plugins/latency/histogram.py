"""Persistent fixed-grid exponential histograms, owned by a database, not a process.

Every labelset uses one immutable scale-0 grid: bucket ``k`` covers
``(2**k, 2**(k+1)]`` seconds for ``MIN_INDEX <= k <= MAX_INDEX``.  Observations
at or below ``2**MIN_INDEX`` (~0.98 ms, including exact zero) are counted in the
zero bucket, declared on the wire by ``zeroThreshold``.  Observations above
``MAX_SECONDS`` (4096 s) are counted in ``drops.range``.  Each admitted labelset
reserves its worst case (count, sum, zero and every bucket) up front, so a later
duration spread can never censor an admitted labelset, and the grid never
changes, so receiver identities are bounded for life.
"""
import bisect
import json
import math
import time
import uuid
from typing import Any

# The metadata key keeps its v3 name so store.py/pg_store.py need no change; the
# payload carries ``version``.  Unversioned (legacy sparse scale-5) state is refused.
METADATA_NAME = 'otlp.histogram.v3'
VERSION = 4
# Shared 1600-series receiver budget: 273 canonical Ledger series (3 status +
# 90 metrics*3 count/p50/p90), these two drop gauges, and everything else here.
PHYSICAL_SERIES = 1325
# Cumulative, receiver-visible loss counters. A nonzero value marks arrival
# count/quantile series as censored; they are zero (never absent) when clean.
DROP_GAUGES = (('range', 'hermes_latency_histogram_range_drops'),
               ('cap', 'hermes_latency_histogram_cap_drops'))
SCALE = 0
MIN_INDEX = -10  # first positive bucket (2**-10, 2**-9]
MAX_INDEX = 11   # last positive bucket (2**11, 2**12]
BUCKETS = MAX_INDEX - MIN_INDEX + 1
ZERO_THRESHOLD = 2.0 ** MIN_INDEX
MAX_SECONDS = 2.0 ** (MAX_INDEX + 1)
# count + sum + zero, plus every bucket, reserved per labelset at admission.
ROW_COST = 3 + BUCKETS
MAX_SERIES = PHYSICAL_SERIES // ROW_COST  # 53 labelsets across both metric names


class LegacyHistogramState(ValueError):
    """Persisted pre-v4 state: refuse, never reinterpret, reset or delete it."""


# Compare normalized floats rather than rounding log2 near exact boundaries.
_EDGES = [math.exp2(i / 32) for i in range(32)]


def bucket_index(value):
    """ceil(log2(value)*32)-1, including subnormals and exact powers of two."""
    mantissa, exponent = math.frexp(value)
    return (exponent - 1) * 32 + bisect.bisect_left(_EDGES, mantissa * 2) - 1


def domain_index(value):
    """Scale-0 index ceil(log2(value)) - 1; an exact power of two is the upper edge."""
    return bucket_index(value) >> 5


def update(raw, observations, physical_limit=PHYSICAL_SERIES):
    """Called under the store write lock; admissions and drops never expire.

    Reserve the worst case (ROW_COST series) for every logical labelset when it
    is admitted. Resource identity is fixed for the lifetime of this metadata;
    all host labelsets share its budget.
    """
    state: dict[str, Any] = json.loads(raw) if raw else dict(origin=uuid.uuid4().hex, start=time.time_ns(), version=VERSION,
                                            at=0, rows={}, physical=0, drops={'range': 0, 'cap': 0})
    if state.get('version') != VERSION:
        raise LegacyHistogramState('unversioned/legacy histogram state is preserved untouched; export refused')
    for name, labels, seconds in observations:
        if (name not in ('hermes_latency_seconds', 'hermes_turn_stage_seconds')
                or not isinstance(seconds, (int, float)) or isinstance(seconds, bool)
                or not math.isfinite(seconds) or not 0 <= seconds <= MAX_SECONDS):  # > domain: counted loss
            state['drops']['range'] += 1
            continue
        key = json.dumps([name, sorted(labels.items())], separators=(',', ':'))
        row = state['rows'].get(key)
        index = str(domain_index(seconds)) if seconds > ZERO_THRESHOLD else None
        cost = ROW_COST if row is None else 0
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
    # Both drop gauges, even on empty ticks: a stable origin with zero defaults.
    gauges = [(name, dict(attributes=[], timeUnixNano=str(state['at'] * 1000000),
                          asDouble=float(state['drops'].get(reason, 0)))) for reason, name in DROP_GAUGES]
    # All rows, even on an empty sampler tick: repairs lost queue deliveries.
    for key, saved in sorted(state['rows'].items()):
        name, labels = json.loads(key)
        buckets = {int(k): v for k, v in saved['buckets'].items()}
        lower, upper = (min(buckets), max(buckets)) if buckets else (0, -1)
        points.append((name, dict(
            attributes=[{'key': k, 'value': {'stringValue': v}} for k, v in labels],
            startTimeUnixNano=str(state['start']), timeUnixNano=str(state['at'] * 1000000),
            count=str(saved['count']), sum=saved['sum'], scale=SCALE,
            zeroCount=str(saved['zero']), zeroThreshold=ZERO_THRESHOLD,
            positive={'offset': lower, 'bucketCounts': [str(buckets.get(i, 0)) for i in range(lower, upper + 1)]})))
    return json.dumps(state, separators=(',', ':'), allow_nan=False), (state['origin'], points + gauges)
