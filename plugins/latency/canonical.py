"""Full-population event-start Ledger windows, not arrival-time counters.

Recompute gauges from the authoritative Ledger in one database transaction.
Mutable reconciliation and late/backfill observations are therefore reflected.
Bucket gauges are noncumulative vmrange populations: query them directly, never
rate/increase. Lifetime admission and zero tombstones bound receiver series.
Only explicitly configured persistent, nonoverlapping Ledger origins may publish.
"""
import json
import math
import uuid
from typing import Any

from . import histogram, otlp_metrics as wire

WINDOW_SECONDS = 900
MAX_SERIES = 1600
METADATA_NAME = 'ledger.canonical.v1'
PREFIX = 'hermes_ledger_window_'


def window_bounds(until, width=WINDOW_SECONDS):
    if width != WINDOW_SECONDS or not math.isfinite(until) or until % 60:
        raise ValueError('canonical window requires minute-aligned 15m bounds')
    return until - width, until, until - width


def update(raw, rows, coverage, until, now, physical_limit=MAX_SERIES):
    """Called with state and histogram rows under the same store transaction."""
    from .store import _edge, _stats, MIN_RETENTION_SECONDS
    limit = min(MAX_SERIES, physical_limit)
    if limit < 3:
        raise ValueError('no canonical status budget remains')
    lower, _, _ = window_bounds(until)
    state: dict[str, Any] = json.loads(raw) if raw else dict(origin=uuid.uuid4().hex, admitted={}, metrics={}, drops=0, at=0)
    covered = lower >= (coverage or 0) and lower >= math.floor((now - MIN_RETENTION_SECONDS) / 60) * 60
    population, totals, ledger_hist = {}, {}, {}
    if covered:
        for metric, host, bucket, n in rows:
            edge_ms = _edge(int(bucket))
            seconds = edge_ms / 1000
            # These are already quantized Ledger upper edges, not raw span
            # durations. Applying the arrival stream's 90d cap here rejects a
            # legal 90d duration rounded upwards by Ledger. Never alias positive
            # unit-conversion underflow to the exact-zero population either.
            if not math.isfinite(seconds) or (edge_ms > 0 and seconds == 0):
                covered = False
                continue
            if seconds:
                index = histogram.bucket_index(seconds)
                lo, hi = math.exp2(index / 32), math.exp2((index + 1) / 32)
                if lo == hi:
                    lo = math.nextafter(hi, 0.0)
                vmrange = f'{lo:.17g}...{hi:.17g}'
            else:
                vmrange = '0...0'
            key = json.dumps([metric, vmrange], separators=(',', ':'))
            population[key] = population.get(key, 0) + int(n)
            totals[metric] = totals.get(metric, 0) + int(n)
            hist = ledger_hist.setdefault(metric, {})
            hist[int(bucket)] = hist.get(int(bucket), 0) + int(n)
    complete = covered
    for key in sorted(population):
        metric = json.loads(key)[0]
        cost = int(key not in state['admitted']) + 3 * int(metric not in state['metrics'])
        # Three status gauges, sparse buckets, and count/p50/p90 per metric.
        if 3 + len(state['admitted']) + 3 * len(state['metrics']) + cost > limit:
            state['drops'] += 1
            complete = False
            continue
        state['admitted'][key] = 1
        state['metrics'][metric] = 1
    # Delivery time is monotonic; window_end explicitly identifies event window.
    # A delayed old snapshot cannot overwrite a newer publication timestamp.
    state['at'] = max(int(now * 1000), state['at'] + 1)
    points = []
    def gauge(name, labels, value):
        points.append((PREFIX + name, dict(attributes=[
            {'key': k, 'value': {'stringValue': str(v)}} for k, v in sorted(labels.items())],
            timeUnixNano=str(state['at'] * 1000000), asDouble=float(value))))
    gauge('complete', {}, int(complete))
    gauge('dropped_series', {}, state['drops'])
    gauge('end_seconds', {}, until)
    # Always clear all previously emitted buckets, including uncovered windows.
    for key in sorted(state['admitted']):
        metric, vmrange = json.loads(key)
        gauge('bucket_count', {'metric': metric, 'vmrange': vmrange}, population.get(key, 0) if covered else 0)
    for metric in sorted(state['metrics']):
        gauge('count', {'metric': metric}, totals.get(metric, 0) if covered else 0)
        stats = _stats(ledger_hist.get(metric, {})) if covered else {}
        for q, label in (('0.5', 'p50'), ('0.9', 'p90')):
            value = stats.get(label)
            # Empty snapshots clear old quantiles; consumers require count>0.
            seconds = value / 1000 if value is not None else 0
            # VM storage rounds raw subnormal gauge values to zero. Encode the
            # finite log2 instead; 2^-1075 decodes exact zero in float64, while
            # the smallest positive duration is 2^-1074. Never emit infinities.
            gauge('quantile_log2_seconds', {'metric': metric, 'quantile': q}, math.log2(seconds) if seconds else -1075)
    return json.dumps(state, separators=(',', ':')), (state['origin'], points)


def snapshot(store, until, now=None):
    window_bounds(until)
    return store.canonical_export_snapshot(until, until if now is None else now)


def payload(snapshot_):
    origin, points = snapshot_
    names = sorted({name for name, _ in points})
    metrics = [{'name': n, 'gauge': {'dataPoints': [p for m, p in points if m == n]}} for n in names]
    resource = {'attributes': [{'key': 'service.name', 'value': {'stringValue': 'hermes-latency-ledger'}},
                               {'key': 'service.instance.id', 'value': {'stringValue': origin}}]}
    return {'resourceMetrics': [{'resource': resource, 'scopeMetrics': [
        {'scope': {'name': 'hermes-latency-ledger'}, 'metrics': metrics}]}]}


def encode(body):
    """OTLP protobuf gauge subset; fields from opentelemetry metrics v1."""
    resources = []
    for resource in body['resourceMetrics']:
        scopes = []
        for scope in resource['scopeMetrics']:
            metrics = []
            for metric in scope['metrics']:
                points = b''.join(wire.field(1, wire.attributes(p['attributes'], 7)
                                             + wire.fixed(3, p['timeUnixNano']) + wire.double(4, p['asDouble']))
                                  for p in metric['gauge']['dataPoints'])
                metrics.append(wire.field(2, wire.field(1, metric['name']) + wire.field(5, points)))
            scopes.append(wire.field(2, wire.field(1, wire.field(1, scope['scope']['name'])) + b''.join(metrics)))
        resources.append(wire.field(1, wire.field(1, wire.attributes(resource['resource']['attributes'], 1))
                                    + b''.join(scopes)))
    return b''.join(resources)
