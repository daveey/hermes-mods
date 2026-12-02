"""Privacy-limited, coherent conversational traces for the Ledger stage bar.

Names are internal telemetry, not additional registry metrics. The send root
covers send-to-painted; its four children are point events. Wall clock skew is
not corrected or clamped: an inconsistent cross-host interval is unmeasured.
"""
import json

from . import otel

NAMES = ('send', 'hub_accepted', 'model_admitted', 'first_token', 'painted')
METRICS = frozenset('turn.' + name for name in NAMES)
LABELS = ('Send → hub', 'Hub → admitted', 'Admitted → first token', 'First token → painted')
MAX_TRACES = 5000
RETENTION = 3600


def valid(row):
    try:
        otel.identifier(row['trace_id'], 32)
        otel.identifier(row['span_id'], 16)
        if 'parent_span_id' in row:
            otel.identifier(row['parent_span_id'], 16)
        start = otel.nanos(row['start_time_unix_nano'])
        end = otel.nanos(row['end_time_unix_nano'])
        if row['metric'] == 'turn.send':
            return not row.get('parent_span_id') and end >= start
        return (row['metric'] in METRICS and start == end
                and bool(row.get('parent_span_id')) and row['parent_span_id'] != row['span_id'])
    except (KeyError, TypeError, ValueError):
        return False


def join(rows):
    """Join one root and its direct children. Missing/conflicting facts stay null.

    Exact duplicate rows are replay safe. Multiple roots or conflicting same-name
    children are ambiguous even when their timestamps happen to be equal.
    """
    unique = {json.dumps(r, sort_keys=True): r for r in rows if valid(r)}
    rows = list(unique.values())
    identities = {}
    for row in rows:
        key = (row['trace_id'], row['span_id'])
        identities[key] = identities.get(key, 0) + 1
    conflicts = {key for key, count in identities.items() if count > 1}
    roots = [r for r in rows if r['metric'] == 'turn.send' and not r.get('parent_span_id')]
    result: dict = dict(trace_id=None, root_span_id=None, end_to_end_ms=None,
                  accounted_ms=None, complete=False,
                  stages=[dict(name=label, dur_ms=None) for label in LABELS])
    if len(roots) != 1:
        return result
    root = roots[0]
    if (root['trace_id'], root['span_id']) in conflicts:
        return result
    start = int(root['start_time_unix_nano'])
    end = int(root['end_time_unix_nano'])
    result.update(trace_id=root['trace_id'], root_span_id=root['span_id'],
                  end_to_end_ms=(end-start)/1e6)
    points: list[int | None] = [start]
    for name in NAMES[1:]:
        children = [r for r in rows if r['metric'] == 'turn.'+name
                    and r['trace_id'] == root['trace_id']
                    and (r['trace_id'], r['span_id']) not in conflicts
                    and r.get('parent_span_id') == root['span_id']]
        at = int(children[0]['start_time_unix_nano']) if len(children) == 1 else None
        if at is not None and (not start <= at <= end or
                               children[0]['start_time_unix_nano'] != children[0]['end_time_unix_nano']):
            at = None
        if name == 'painted' and at != end:
            at = None
        points.append(at)
    for i, (a, b) in enumerate(zip(points, points[1:])):
        if a is not None and b is not None and b >= a:
            result['stages'][i]['dur_ms'] = (b-a)/1e6
    result['complete'] = all(s['dur_ms'] is not None for s in result['stages'])
    if result['complete']:
        result['accounted_ms'] = sum(s['dur_ms'] for s in result['stages'])
    return result


def ingest(store, samples, now, accepted=None):
    """Bounded separate projection; never inflate existing turn histograms.

    ``accepted`` receives only rows this call newly stored (replays add none).
    """
    admitted = [r for r in samples if r['metric'] in METRICS]
    for row in admitted:
        if not valid(row):
            raise ValueError('invalid turn stage')
    return store.ingest_turn_spans(admitted, now, RETENTION, MAX_TRACES, accepted)


STAGE_NAMES = ('send_hub', 'hub_admitted', 'admitted_first_token', 'first_token_painted')


def new_stage_observations(store, accepted):
    """(stage, host, seconds) for stages that became measurable through ``accepted``.

    A stage already measurable from the previously stored rows of that trace was
    observed before; replays and duplicate children never recount it.
    """
    if not accepted:
        return []
    traces = {r['trace_id'] for r in accepted}
    fresh = {json.dumps(r, sort_keys=True) for r in accepted}
    rows = {}
    for row in store.turn_rows(traces) or []:
        rows[json.dumps(row, sort_keys=True)] = row
    for row in accepted:
        rows.setdefault(json.dumps(row, sort_keys=True), row)
    result = []
    for trace in sorted(traces):
        mine = {key: r for key, r in rows.items() if r['trace_id'] == trace}
        after = join(list(mine.values()))
        before = join([r for key, r in mine.items() if key not in fresh])
        root = next((r for r in mine.values() if r['metric'] == 'turn.send' and not r.get('parent_span_id')), None)
        host = str((root or {}).get('host') or 'unknown')
        for name, now, then in zip(STAGE_NAMES, after['stages'], before['stages']):
            if now['dur_ms'] is not None and then['dur_ms'] is None:
                result.append((name, host, now['dur_ms'] / 1000))
    return result


def latest(store, since, until):
    return join(store.latest_turn_span_rows(since, until))
