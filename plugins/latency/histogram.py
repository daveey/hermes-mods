"""Persistent fixed-grid exponential histograms, owned by a database, not a process.

Every labelset uses one immutable scale-0 grid: bucket ``k`` covers
``(2**k, 2**(k+1)]`` seconds for ``MIN_INDEX <= k <= MAX_INDEX``.  Observations
at or below ``2**MIN_INDEX`` (~3.91 ms, including exact zero) are counted in the
zero bucket, declared on the wire by ``zeroThreshold``.  Observations above
``MAX_SECONDS`` (16384 s) are counted in ``drops.range``.  Each admitted labelset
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
VERSION = 5
# 273 canonical + four loss gauges + at most 1323 arrival physical series.
# 52 worst-case rows cost 1300; the remaining 23 are deliberately unused.
PHYSICAL_SERIES = 1323
# Global losses preserve the original diagnostic contract. Stage-only losses
# let clean stages remain usable while unrelated latency-name churn is censored.
DROP_GAUGES = (('range', 'hermes_latency_histogram_range_drops'),
               ('cap', 'hermes_latency_histogram_cap_drops'),
               ('stage_range', 'hermes_turn_stage_histogram_range_drops'),
               ('stage_cap', 'hermes_turn_stage_histogram_cap_drops'))
SCALE = 0
MIN_INDEX = -8   # first positive bucket (2**-8, 2**-7]
MAX_INDEX = 13   # last positive bucket (2**13, 2**14]; includes 2x every shipped target
BUCKETS = MAX_INDEX - MIN_INDEX + 1
ZERO_THRESHOLD = 2.0 ** MIN_INDEX
MAX_SECONDS = 2.0 ** (MAX_INDEX + 1)
# count + sum + zero, plus every bucket, reserved per labelset at admission.
ROW_COST = 3 + BUCKETS
MAX_SERIES = PHYSICAL_SERIES // ROW_COST  # 52 labelsets across both metric names
STAGE_SERIES = 12  # four shipped stages x three stable host labels per store
LATENCY_SERIES = MAX_SERIES - STAGE_SERIES


class LegacyHistogramState(ValueError):
    """Persisted pre-v5 state: refuse, never reinterpret, reset or delete it."""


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
                                            at=0, rows={}, physical=0,
                                            drops={reason: 0 for reason, _ in DROP_GAUGES})
    if state.get('version') != VERSION:
        raise LegacyHistogramState('unversioned/legacy histogram state is preserved untouched; export refused')
    from . import export_clock
    wall_ms = time.time_ns() // 1000000
    trusted, reanchored, elapsed = export_clock.assess(state, wall_ms / 1000, state['at'] / 1000 if state['at'] else wall_ms / 1000)
    clock_loss = not trusted or reanchored
    # Empty sampler reanchors are still discontinuities. Mark one clock-failure
    # event in both range gauges, not a fabricated histogram observation.
    if reanchored and not observations:
        state['drops']['range'] += 1
        state['drops']['stage_range'] += 1
    row_counts = {name: sum(json.loads(key)[0] == name for key in state['rows'])
                  for name in ('hermes_latency_seconds', 'hermes_turn_stage_seconds')}
    def drop(reason, name):
        state['drops'][reason] += 1
        if name == 'hermes_turn_stage_seconds':
            state['drops']['stage_' + reason] += 1
    for name, labels, seconds in observations:
        if (clock_loss or name not in ('hermes_latency_seconds', 'hermes_turn_stage_seconds')
                or not isinstance(seconds, (int, float)) or isinstance(seconds, bool)
                or not math.isfinite(seconds) or not 0 <= seconds <= MAX_SECONDS):  # > domain: counted loss
            drop('range', name)
            continue
        key = json.dumps([name, sorted(labels.items())], separators=(',', ':'))
        row = state['rows'].get(key)
        index = str(domain_index(seconds)) if seconds > ZERO_THRESHOLD else None
        cost = ROW_COST if row is None else 0
        row_limit = STAGE_SERIES if name == 'hermes_turn_stage_seconds' else LATENCY_SERIES
        if ((row is None and row_counts[name] >= row_limit)
                or state['physical'] + cost > min(PHYSICAL_SERIES, physical_limit)):
            drop('cap', name)
            continue
        total = (row['sum'] if row else 0.0) + seconds
        if not math.isfinite(total):
            drop('range', name)
            continue
        if row is None:
            row = state['rows'][key] = dict(buckets={}, zero=0, count=0, sum=0.0)
            row_counts[name] += 1
        state['physical'] += cost
        if index is None:
            row['zero'] += 1
        else:
            row['buckets'][index] = row['buckets'].get(index, 0) + 1
        row['count'] += 1
        row['sum'] = total
    if not trusted:
        # Publish the loss at the held, previously trusted time, not 24h ahead.
        # Never rewrite history on an untrusted backward reading. Only a stable
        # reanchor may lower this stamp; transport independently verifies UTC.
        state['at'] = max(state['at'] + 1, int((state.get('clock_value', state['at'] / 1000) + elapsed) * 1000))
    else:
        state['at'] = wall_ms if reanchored else max(wall_ms, state['at'] + 1)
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
