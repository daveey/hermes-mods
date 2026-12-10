"""Human attention, triage clocks and retained/spend-stop presentation."""
from __future__ import annotations

from _panel_model_cards import (
    card_events,
    owned_card,
    wait_reason,
)
from _panel_model_common import (
    TERMINAL,
    clean,
    flat,
    key,
    obj,
    re,
    relative,
    seconds,
    serving_row,
    short_dur,
    text,
)
from _panel_model_waits import (
    WAIT_MAX,
)


def agent_hold(row, bundle):
    """Administrative custody, not a human ask or permission to resume execution."""
    if row.get('status') not in ('triage', 'blocked') or row.get('stale') or human_owned(row):
        return False
    if row.get('status') == 'triage':
        return True
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        if event.get('kind') in ('decision_retained', 'spend_budget_triaged', 'decision_requested'):
            return True
        if event.get('kind') in ('claimed', 'unblocked', 'completed', 'archived', 'blocked', 'scheduled', 'continued'):
            break
    return False


_CP_PANEL_BUCKETS = frozenset({
    'needs_you', 'stuck', 'running', 'waiting', 'ready', 'done', 'failed_done', 'terminal',
})


def _cp_panel_bucket(row):
    """Return Aurora CP's canonical ``panel_bucket`` when present on a readable card snapshot."""
    if row.get('stale') or row.get('partial_source_unknown'):
        return None
    bucket = row.get('panel_bucket')
    return bucket if isinstance(bucket, str) and bucket in _CP_PANEL_BUCKETS else None


def human_owned(row):
    """Consume CP's canonical ``panel_bucket`` first; fall back to the shared attention contract when omitted."""
    # Partial source coverage is panel-local evidence: an old mirror ask cannot
    # become current merely because core can still validate its stored request.
    if row.get('source') == 'local-board' or row.get('stale') or row.get('partial_source_unknown'):
        return False
    cp_bucket = _cp_panel_bucket(row)
    if cp_bucket is not None:
        return cp_bucket == 'needs_you'
    if row.get('source') == 'aurora':
        state = row.get('status')
        if state in TERMINAL:
            return False
        if row.get('red') is True or (state == 'blocked' and row.get('block_kind') in ('human', 'needs_input')):
            return True
    try:
        from hermes_cli.kanban_open_asks import needs_you
    except ImportError:
        # Core-free public fixtures and rolling older installs only. Keep their
        # legacy adapter until the companion core provides the shared predicate.
        return _legacy_human_owned(row)
    return needs_you(row)


def _legacy_human_owned(row):
    """Compatibility for cores predating the shared attention contract."""
    state = row.get('status')
    if state in TERMINAL or row.get('stale') or row.get('partial_source_unknown'):
        return False
    wait = obj(row.get('wait'))
    if wait.get('wait_state'):
        return wait['wait_state'] == 'human'
    hr = obj(row.get('human_request'))
    if state == 'scheduled':
        return bool(obj(row.get('wakes')).get('blocks_for_human') and hr.get('action'))
    try:
        from hermes_cli.kanban_open_asks import card_is_open_human_ask
    except ImportError:
        # Portable/core-free fixtures retain the narrow validated shape. Production
        # always consumes core's predicate, never a second block-kind authority.
        return state in ('blocked', 'triage') and bool(hr.get('action') and hr.get('why_human') and hr.get('interaction')) and row.get('block_kind') not in ('dependency', 'time', 'transient', 'assignment')
    return card_is_open_human_ask(state, row.get('block_kind'), hr)


def triage_clock(row, bundle):
    """Use core's lifecycle policy, including detached local/replica evidence."""
    detail = obj(owned_card(row, bundle).get('detail'))
    task = obj(detail.get('task'))
    return {**row, **({'events': detail['events']} if 'events' in detail else {}),
            **({'triage_entered_at': task['triage_entered_at']} if 'triage_entered_at' in task else {})}


def triage_entry(row, bundle):
    try:
        from hermes_cli.kanban_triage_attention import current_entry
    except ImportError:
        return None  # older core: explicitly unknown, never a second lifecycle policy
    return current_entry(triage_clock(row, bundle))


def triage_overdue(row, bundle, now):
    try:
        from hermes_cli.kanban_triage_attention import overdue
    except ImportError:
        return False
    return overdue(triage_clock(row, bundle), now=now)


def triage_deadlines(bundle, now):
    """Next overdue-triage crossings the held model has not painted yet (detached evidence only)."""
    return [at for entered, at in triage_clocks(bundle) if entered <= now]


def triage_clocks(bundle):
    """``(entered, crossing)`` for each shown card whose overdue-triage crossing is not yet painted.

    Keys use the reducer's own serving-gateway identity (``serving_row``), so a local row that the model has
    already painted overdue is covered and a crossed deadline never re-arms the feed's wake. Only cards the
    model shows (ordinary rows and dependency/shared-blocker groups) can change presentation. The result
    depends on the bundle alone (a future entry is filtered by the caller's clock), so the feed derives it
    once per held bundle instead of on every idle wait.
    """
    try:
        from hermes_cli.kanban_triage_attention import next_transition
    except ImportError:
        return []
    result = obj(bundle.get('model'))
    shown = {v['key']: v for views in obj(result.get('sections')).values() for v in views or ()
             if isinstance(v, dict) and v.get('key')}
    groups = {g['key']: g for g in result.get('groups') or () if isinstance(g, dict) and g.get('key')}

    def pending(view):
        return (view is not None and view.get('section') != 'needs_you'
                and view.get('attention') != 'triage_overdue')
    needs_you = {v['key'] for v in obj(result.get('sections')).get('needs_you') or () if isinstance(v, dict)}
    clocks = []
    for raw in bundle.get('tasks') or ():
        if isinstance(raw, dict) and raw.get('id'):
            row = serving_row(raw, bundle)
            if key(row) not in needs_you and pending(shown.get(key(row))):
                clocks.append(serving_row(triage_clock(raw, bundle), bundle))
    for group in groups.values():
        if group.get('status') == 'triage' and pending(group):
            clocks.append(triage_clock(group, bundle))
    return [(entered, at) for row in clocks if (entered := triage_entry(row, {})) is not None
            if (at := next_transition(row, now=entered)) is not None]


def triage_deadline(bundle, now):
    return min(triage_deadlines(bundle, now), default=None)


def triage_label(row, bundle, now, *, wire=False):
    entered = triage_entry(row, bundle)
    known = entered is not None and entered <= now
    age = (relative(entered, 'elapsed') if wire else short_dur(now - entered)) if known else 'entry time unavailable'
    return 'in triage · ' + age


def held_cause(row, bundle):
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        payload = obj(event.get('payload'))
        if event.get('kind') == 'decision_retained':
            return {'scope_stopped': 'scope stopped', 'decision_pending': 'decision held',
                    'capability_unavailable': 'capability unavailable'}.get(text(obj(payload.get('disposition')).get('reason')), 'decision held')
        if event.get('kind') == 'spend_budget_triaged':
            return 'scope stopped' if payload.get('cause') == 'scope_stopped' else 'run cap used up' if payload.get('limit') == 'runs' else 'spend budget held'
        if event.get('kind') in ('claimed', 'unblocked', 'completed', 'archived'):
            break
    return ''


SPEND_ESCALATION_S = 1800
_REVIEW_PHASE = {'spend_review_queued': 'reviewing', 'spend_review_started': 'reviewing',
                 'spend_review_escalated': 'escalated'}


_REVIEW_ENDS = ('spend_budget_triaged', 'spend_review_granted', 'claimed', 'unblocked', 'completed', 'archived',
                'decision_retained', 'decision_requested', 'blocked', 'scheduled', 'continued')


def spend_review(row, bundle):
    """The current spend stop's review (core ``kanban_spend_reviewer``): `{phase, at, reason}` or None.

    `reviewing` while the reviewer judges the stop; `escalated` once it handed the stop to the owner. A later
    owner decision (`decision_retained`, ...) ends it. A routing notice after a queued or running review means the
    reviewer was turned off and the stop went to its usual owner: no review then."""
    routed = False
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        kind = event.get('kind')
        if kind == 'spend_budget_decision_ready':
            routed = True
        elif kind in _REVIEW_PHASE:
            if routed and _REVIEW_PHASE[kind] == 'reviewing':
                return None
            value = event.get('created_at')
            return {'phase': _REVIEW_PHASE[kind], 'at': seconds(value) if type(value) in (int, float) else 0,
                    'reason': _row_reason(obj(event.get('payload')).get('reason'))}
        elif kind in _REVIEW_ENDS:
            return None
    return None


def _row_reason(value):
    """A producer's reason fit for a row line: no URL or hash, at most WAIT_MAX characters."""
    reason = flat(re.sub(r'https?://\S+|\b[0-9a-f]{12,64}\b', '', text(value)))
    return reason[:WAIT_MAX - 1].rstrip() + '…' if len(reason) > WAIT_MAX else reason


def spend_escalation_overdue(row, bundle, now):
    """An escalated stop nobody decided for SPEND_ESCALATION_S: the owner is not paying attention."""
    if row.get('stale') or row.get('partial_source_unknown'):
        return False  # unreadable evidence never turns a card red
    review = spend_review(row, bundle)
    return bool(review and review['phase'] == 'escalated' and 0 < review['at'] <= now - SPEND_ESCALATION_S)


def spend_overdue_text(row, bundle, now, *, wire=False):
    review = spend_review(row, bundle) or {}
    age = relative(review.get('at'), 'elapsed') if wire else short_dur(now - (review.get('at') or now))
    reason = review.get('reason') or 'no reason recorded'
    return f'out of budget · the reviewer escalated {age} ago and the owner has not decided yet: {reason}'


def agent_hold_text(row, bundle):
    record = owned_card(row, bundle)
    diagnostic = obj(obj(record.get('detail')).get('actionability'))
    # Queue diagnosis is independent of executor liveness on a PRIMARY mirror.
    # Read the hydrated board-qualified contract, not a guessed default-board
    # event or a block_kind alone; retain execution uncertainty at the caller.
    owner = obj(diagnostic.get('owner'))
    refs = owner.get('refs')
    if (row.get('block_kind') == 'lane_gate' and diagnostic.get('version') == 1
            and owner.get('kind') == 'assignee' and diagnostic.get('action') == 'wait_for_lane_admission'
            and diagnostic.get('task_id') == row.get('id') and diagnostic.get('status') == row.get('status')
            and record.get('board') == row.get('board') and not row.get('stale')
            and not row.get('partial_source_unknown') and isinstance(refs, list)
            and refs and all(isinstance(ref, str) and ref for ref in refs)):
        tenant = obj(obj(record.get('detail')).get('task')).get('tenant')
        lane = tenant.capitalize() + ' ' if isinstance(tenant, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,59}', tenant) else ''
        return 'waiting for ' + lane + 'lane admission (' + flat(', '.join(refs))[:100] + ')'
    wait = obj(row.get('wait'))
    if wait.get('next_actor') and wait.get('next_action') and wait.get('waiting_on'):
        # Preserve the authoritative wait producer's actor/action. A coordinating
        # chat turn does not establish that its own agent owns this recovery.
        return 'waiting on ' + flat(wait['waiting_on']) + ' · next: ' + flat(wait['next_action'])
    authority = obj(obj(obj(row.get('wait')).get('contained')).get('authority'))
    if authority.get('id'):
        task = obj(obj(owned_card(authority, bundle).get('detail')).get('task'))
        name = clean(task.get('title')) or authority['id']
        status = task.get('status') or authority.get('status') or 'status unknown'
        return f'waiting on the release-authority agent: {name} ({status})'
    reason = wait_reason(row, bundle) or 'review the held scope and choose the next step'
    reason = re.sub(r'^Administering owner(?: chat [\w-]+)?:\s*', '', reason, flags=re.I)
    reason = flat(re.sub(r'https?://\S+|\b[0-9a-f]{12,64}\b', '', reason))
    if len(reason) > WAIT_MAX:
        reason = reason[:WAIT_MAX - 1].rstrip() + '…'
    review = spend_review(row, bundle)
    if review and review['phase'] == 'reviewing':
        return 'out of budget · the spend reviewer is deciding now'
    cause = held_cause(row, bundle)
    if review:
        return ((cause + ' · ' if cause else '') +
                f"reviewer escalated: {review['reason'] or reason} · waiting on this chat's agent to decide")
    if not wait_reason(row, bundle) and not cause:
        return 'blocked · execution reason unknown · next actor/action not published'
    return (cause + ' · ' if cause else '') + "waiting on this chat's agent to decide: " + reason


RETAINED_TEXT = 'stopped · incomplete · evidence retained · no action needed'


def retained_disposition(row, detail):
    """Core's full-history, origin-ordered receipt, never the clipped/review event tail.

    This is a recorded non-success disposition, not a current execution lease.
    An available hydrated snapshot must explicitly carry the receipt; an older
    listed receipt cannot fill its absence after renewal or execution.
    """
    source = obj(detail.get('task')) if detail else row
    stop = obj(source.get('retained_stop'))
    if (row.get('status') != 'triage' or source.get('status') != 'triage'
            or stop.get('reason') != 'scope_stopped'
            or not all(isinstance(stop.get(k), str) and stop[k] for k in ('episode_uid', 'event_uid'))
            or any(row.get(k) or source.get(k) for k in ('current_run_id', 'claim_lock', 'claim_expires', 'human_request'))
            or human_owned(row)):
        return None
    return {'text': RETAINED_TEXT, 'episode_uid': stop['episode_uid'], 'event_uid': stop['event_uid']}


