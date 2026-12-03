"""Full-population event-start Ledger windows, not arrival-time counters.

Recompute gauges from the authoritative Ledger in one database transaction.
Mutable reconciliation and late/backfill observations are therefore reflected.
Exact count/p50/p90 gauges have fixed cardinality independent of duration spread.
Lifetime metric admission and zero tombstones bound receiver series.
Only explicitly configured persistent, nonoverlapping Ledger origins may publish.
"""
import json
import math
import logging
import time
import socket
import uuid
from typing import Any
from pathlib import Path
from .registry import load_yaml

# Stable shipped names always have receiver slots, even if first seen after
# decades of idle custom names. Registry changes require capacity review.
SUPPORTED_METRICS = frozenset(m['id'] for m in load_yaml(Path(__file__).with_name('metrics.yaml'))['metrics'])

from . import otlp_metrics as wire

WINDOW_SECONDS = 900
MAX_METRICS = 90
MAX_SERIES = 3 + 3 * MAX_METRICS
METADATA_NAME = 'ledger.canonical.v1'
MAX_FORWARD_STEP = 3600
_LOG = logging.getLogger(__name__)
PREFIX = 'hermes_ledger_window_'


def window_bounds(until, width=WINDOW_SECONDS):
    if width != WINDOW_SECONDS or not math.isfinite(until) or until % 60:
        raise ValueError('canonical window requires minute-aligned 15m bounds')
    return until - width, until, until - width


def _metric_encoding_fits(metric):
    # JSON queue labels may expand to six bytes per C0 character. Keep both
    # the existing UTF-8 limit and a bound for the actual queued encoding.
    return (len(metric.encode('utf-8')) <= 512
            and len(json.dumps(metric, ensure_ascii=False).encode('utf-8')) <= 1026)


def update(raw, rows, coverage, until, now, physical_limit=MAX_SERIES):
    """Called with state and histogram rows under the same store transaction."""
    from .store import _edge, _stats, MIN_RETENTION_SECONDS
    limit = min(MAX_SERIES, physical_limit)
    lower, _, _ = window_bounds(until)
    state: dict[str, Any] = json.loads(raw) if raw else dict(version=2, origin=uuid.uuid4().hex, metrics={}, drops=0, at=0)
    # Older fixed-gauge state is compatible only with no retired bucket admissions.
    # Keep the key and origin; refuse unsafe predecessors instead of minting series.
    if (state.get('admitted') or len(state['metrics']) > MAX_METRICS
            or len(set(state['metrics']) - SUPPORTED_METRICS) > MAX_METRICS - len(SUPPORTED_METRICS)) :
        raise ValueError('legacy canonical state requires operator review')
    if any(not _metric_encoding_fits(metric) for metric in state['metrics']):
        _LOG.warning('canonical metric encoding requires operator review; state preserved')
        raise ValueError('canonical metric encoding requires operator review')
    state.pop('admitted', None)
    state['version'] = 2
    if until > now + 60:
        _LOG.warning('canonical future window refused')
        raise ValueError('canonical future window refused')
    previous = state.get('until', until)
    if until < previous and (now >= previous or now - until > 60):
        _LOG.warning('canonical backwards window refused')
        raise ValueError('canonical window cannot move backwards')
    from . import export_clock
    trusted, reanchored, _ = export_clock.assess(state, until, previous)
    anomalous = not trusted or reanchored
    if not trusted:
        _LOG.warning('canonical clock leap quarantined; window incomplete')
        until = previous
        now = min(now, state['at'] / 1000 + 60)
        lower = until - WINDOW_SECONDS
    covered = not anomalous and lower >= (coverage or 0) and lower >= math.floor((now - MIN_RETENTION_SECONDS) / 60) * 60
    totals, ledger_hist = {}, {}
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
            totals[metric] = totals.get(metric, 0) + int(n)
            hist = ledger_hist.setdefault(metric, {})
            hist[int(bucket)] = hist.get(int(bucket), 0) + int(n)
    complete = covered
    # Exact quantiles need no receiver bucket series. Reserve a fixed allocation
    # independently of the lossy arrival diagnostic, regardless of latency spread.
    dropped = 0
    for metric in sorted(totals):
        custom_full = (metric not in SUPPORTED_METRICS and metric not in state['metrics']
                       and len(set(state['metrics']) - SUPPORTED_METRICS) >= MAX_METRICS - len(SUPPORTED_METRICS))
        if (not _metric_encoding_fits(metric) or custom_full
                or (metric not in state['metrics'] and 3 + 3 * (len(state['metrics']) + 1) > limit)) :
            dropped += 1
            complete = False
            continue
        state['metrics'][metric] = 1
    state['drops'] += dropped
    # Delivery timestamps are monotonic; reject backdated windows at the source.
    if until < state.get('until', until) and not reanchored:
        raise ValueError('canonical window cannot move backwards')
    state['until'] = until
    # Gauges may re-anchor delivery time on a real wall correction. Never keep
    # an accepted bad wall timestamp poisoning later current-window gauges.
    state['at'] = int(now * 1000) if anomalous else max(int(now * 1000), state['at'] + 1)
    points = []
    def gauge(name, labels, value):
        points.append((PREFIX + name, dict(attributes=[
            {'key': k, 'value': {'stringValue': str(v)}} for k, v in sorted(labels.items())],
            timeUnixNano=str(state['at'] * 1000000), asDouble=float(value))))
    gauge('complete', {}, int(complete))
    gauge('dropped_series', {}, dropped)
    gauge('end_seconds', {}, until)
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
