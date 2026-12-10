"""Health adapters, admission diagnostics, ready age and header wording."""
from __future__ import annotations

from _panel_model_cards import (
    card_events,
    owned_card,
)
from _panel_model_common import (
    SKEW_S,
    _epoch,
    _health_momentum,
    ago,
    clean,
    datetime,
    flat,
    key,
    number,
    obj,
    observation,
    re,
    relative,
    text,
)


_HEALTH_SKIP_EVENTS = _health_momentum._HEALTH_SKIP_EVENTS
_HEALTH_FAIL_EVENTS = _health_momentum._HEALTH_FAIL_EVENTS
_HEALTH_WARN_EVENTS = _health_momentum._HEALTH_WARN_EVENTS
_HEALTH_START_EVENTS = _health_momentum._HEALTH_START_EVENTS
_WAIT_SUMMARY_ORDER = _health_momentum._WAIT_SUMMARY_ORDER


def _short_phrase(value, limit=42):
    return _health_momentum._short_phrase(value, limit=limit, clean_fn=clean)


def _event_summary(event):
    return _health_momentum.event_summary(event, clean_fn=clean)


def row_health(row, view, bundle, section):
    return _health_momentum.row_health(row, view, bundle, section, card_events_fn=card_events, clean_fn=clean)


def _dependency_progress_timestamps(v, rows_by_key, bundle):
    return _health_momentum.dependency_progress_timestamps(v, rows_by_key, bundle, owned_card_fn=owned_card)


def session_momentum(sections, rows_by_key, bundle, row_health_map=None):
    return _health_momentum.session_momentum(
        sections, rows_by_key, bundle, row_health_map, owned_card_fn=owned_card
    )


def session_wait_summary(sections, rows_by_key, ref_now=None):
    return _health_momentum.session_wait_summary(sections, rows_by_key, ref_now=ref_now, clean_fn=clean)


def panel_health(bundle, reduced):
    return _health_momentum.panel_health(
        bundle, reduced, card_key_fn=key, card_events_fn=card_events, owned_card_fn=owned_card, clean_fn=clean
    )

def _task_diagnostic(row, records, now):
    """Current Aurora admission is task-scoped, never an execution identity.

    The authoritative Aurora reader supplies this envelope. Qualify its task and
    owner here, and use core's nested-reason expiry without inventing a run for
    the execution selector. Replica/unknown ownership cannot confer authority.
    """
    if (row.get('source') != 'aurora' or row.get('current_run_id') is not None
            or row.get('remote') or row.get('replica') or row.get('ownership_state') == 'unknown'):
        return None
    try:
        from hermes_cli.execution_observations import epoch, ident, nonblank, nonrunning_reason, SOURCE_TTLS
    except ImportError:
        return None
    # Do not pick conflicting snapshots by list order or silently ignore a run.
    if len(records) != 1:
        return None
    record = records[0]
    identity, owner = obj(record.get('identity')), obj(record.get('owner'))
    reason = obj(record.get('non_running_reason'))
    if (identity.get('kind') != 'card' or not ident(identity.get('work_id'))
            or identity['work_id'] != row.get('work_id', row.get('id'))
            or any(k in identity for k in ('run_id', 'generation'))
            or any(not ident(row.get(k)) or row[k] != identity.get(k) for k in ('gateway', 'profile', 'board'))
            or any(owner.get(k) != identity[k] for k in ('gateway', 'profile'))
            or reason.get('scope') != 'task' or reason.get('observer') != owner.get('gateway')):
        return None
    if (type(record.get('version')) not in (int, float) or record['version'] != 1
            or record.get('state') != 'unknown' or record.get('unknown_reason') not in (None, 'source_unknown')
            or record.get('source') != 'kanban.card' or not nonblank(record.get('source_revision'))
            or not isinstance(record.get('evidence_refs'), list) or not record['evidence_refs']
            or not all(nonblank(ref) for ref in record['evidence_refs'])
            or reason.get('source_revision') != record['source_revision']
            or reason.get('evidence_ref') not in record['evidence_refs']):
        return None
    sources = record.get('required_sources', [])
    if not isinstance(sources, list) or any(not isinstance(s, dict) for s in sources):
        return None
    timings = [(record, 'sidebar'), (reason, 'sidebar'),
               *((s, s.get('source_class', 'sidebar')) for s in sources)]
    if not epoch(now):
        return None
    for source, source_class in timings:
        at, until = source.get('observed_at'), source.get('valid_until')
        if not epoch(at) or not epoch(until) or until < at:
            return None
        if not isinstance(source_class, str) or source_class not in SOURCE_TTLS:
            return None
    newest = max(source['observed_at'] for source, _ in timings)
    if now < newest <= now + SKEW_S:
        now = newest
    if any(now < source['observed_at'] or now >= min(source['valid_until'], source['observed_at'] + SOURCE_TTLS[cls])
           for source, cls in timings):
        return None
    selected = nonrunning_reason(reason, now=now)
    return selected if selected.get('freshness') == 'current' else None


def diagnostic(row, now):
    """Qualified execution diagnostics, or separately qualified pre-run admission."""
    if row.get('status') != 'ready' or row.get('stale') or row.get('partial_source_unknown'):
        return None
    records = row.get('execution_observations')
    if isinstance(records, list) and any(
            isinstance(r, dict) and (obj(r.get('non_running_reason')).get('scope') == 'task'
                                    or not any(k in obj(r.get('identity')) for k in ('run_id', 'generation')))
            for r in records):
        return _task_diagnostic(row, records, now)
    selected = observation(row, now, 'card')
    identity = obj(selected.get('identity'))
    owner = obj(selected.get('owner'))
    if any(not row.get(k) or row[k] != identity.get(k) for k in ('gateway', 'profile', 'board')):
        return None
    if any(owner.get(k) != identity[k] for k in ('gateway', 'profile')):
        return None
    reason = selected.get('non_running_reason')
    if selected.get('state') == 'unknown' and selected.get('unknown_reason') != 'source_unknown':
        return None
    return reason if isinstance(reason, dict) else None


# `_epoch` is aliased to `_health_momentum.parse_epoch` above.


def ready_entry(row, bundle, now):
    """Epoch timestamp when a ready card entered the ready state, or None."""
    detail = obj(owned_card(row, bundle).get('detail'))
    task = obj(detail.get('task'))
    for candidate in (
        row.get('ready_since'),
        row.get('ready_at'),
        task.get('ready_since'),
        task.get('ready_at'),
        row.get('status_changed_at'),
        task.get('status_changed_at'),
    ):
        ts = _epoch(candidate)
        if ts is not None and ts <= now:
            return ts
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        kind = text(event.get('kind')).lower()
        payload = obj(event.get('payload'))
        to_state = text(payload.get('to') or payload.get('status') or payload.get('new_status')).lower()
        if (
            kind in ('ready', 'unblocked', 'released', 'promoted', 'requeued')
            or to_state == 'ready'
            or (kind == 'created' and to_state in ('', 'ready'))
        ):
            ts = _epoch(event.get('created_at') or event.get('at') or event.get('ts') or event.get('timestamp'))
            if ts is not None and ts <= now:
                return ts
    if text(row.get('activity_kind')).lower() in ('ready', 'unblocked', 'released', 'promoted', 'requeued'):
        ts = _epoch(row.get('activity_at'))
        if ts is not None and ts <= now:
            return ts
    for candidate in (row.get('updated_at'), task.get('updated_at'), row.get('created_at'), task.get('created_at')):
        ts = _epoch(candidate)
        if ts is not None and ts <= now:
            return ts
    return None


def _stamp_ready(view, row, bundle, now):
    if row.get('source') == 'aurora' and row.get('status') == 'ready':
        ts = ready_entry(row, bundle, now)
        if ts is not None:
            view['ready_since'] = ts
    return view


def _ready(row, detail, now, *, wire=False):
    # The board publishes the admission cause. Never replace lane/quota holds with capacity wording.
    note = flat(detail.get('queue_note') or detail.get('capacity_note') or row.get('queue_reason'))
    if row.get('block_kind') == 'lane_gate' or 'lane_gate' in note:
        return 'ready · Waiting for admission to lane'
    if note:
        return f'ready · {note}'
    # Ready is a stored lane, not evidence that worker capacity is the cause.
    # Also used by stale-replica and older-core paths without a diagnostic selector.
    return 'ready · execution reason unknown'


def route_model(row, detail):
    """The model a run was routed to, from the card's own events, when the run row carries none.

    `run_route` (what the dispatcher chose) beats `model_tier` (what the tier policy proposed); only the
    current run's events count, else the newest ones when the run id is unknown."""
    events = [e for e in detail.get('events') or [] if isinstance(e, dict) and e.get('kind') in ('run_route', 'model_tier')
              and text(obj(e.get('payload')).get('model'))]
    run = row.get('current_run_id')
    if run is not None:
        events = [e for e in events if e.get('run_id') == run]
    for kind in ('run_route', 'model_tier'):
        picked = [e for e in events if e['kind'] == kind]
        if picked:
            return text(obj(max(picked, key=lambda e: number(e.get('id')))['payload']).get('model'))
    return ''


def decision_text(request, now, *, wire=False):
    """One status line for an answered ask whose delivery has not been confirmed: `Done · delivers when this turn ends`."""
    if obj(request.get('delivery')).get('state') == 'delivering':
        return text(request['delivery'].get('text')) or 'Delivering…'
    resolution = obj(request.get('resolution'))
    choice = next((c for c in request.get('choices') or [] if isinstance(c, dict) and c.get('id') == resolution.get('choiceId')), {})
    label = clean(re.sub(r'\s*\(recommended\)\s*$', '', text(choice.get('label')), flags=re.I)) or 'Answered'
    try:
        at = datetime.fromisoformat(text(resolution.get('recordedAt'))).timestamp()
    except ValueError:
        at = 0
    # A decision that sat undelivered for long is no longer "waiting for the turn to end": say so.
    return f'{label} · not delivered yet, recorded {relative(at, "ago") if wire else ago(at, now)}' if at and now - at > RECORDED_STALE_S else f'{label} · delivers when this turn ends'


def recorded(request):
    """Answered but not yet delivered: the decision queue keeps the request open until delivery is confirmed."""
    return bool(obj(request.get('resolution'))) and (request.get('state') in ('open', 'needs_context')
            or obj(request.get('delivery')).get('state') == 'delivering')


RECORDED_STALE_S = 900
def header_label(state, status):
    """Backend wording for the reason, never collapse unavailable evidence into a failed turn."""
    reason = obj(status).get('reason')
    codes = obj(obj(status).get('presentation')).get('reason_codes') or []
    if reason == 'source_unknown' or 'linked_status_unknown' in codes:
        sources = obj(obj(status).get('coverage')).get('reasons') or []
        return "status unknown · couldn't read linked cards" if any(r.startswith('cards:') for r in sources) else 'status unknown · source unavailable'
    if state == 'unresolved':
        return {'interrupted': 'interrupted', 'empty': 'not started', 'turn_failed': 'turn failed',
                'linked_work_unsuccessful': 'linked work needs attention', 'turn_unsettled': 'turn outcome unknown',
                'notice_tail': 'reply pending'}.get(reason, 'status unknown')
    if state == 'running' and 'own_turn_active' in codes:
        return 'chat active · task execution shown below'
    return state.replace('needs-you', 'needs you')


