"""Read-only diagnoses over immutable current CP evidence, never wake authority.

Wire contract: CP aef6f070 routes/cards.py:get_card; structural_state.py
serializers/create_card_wait; leases.py:auto_unblock_dependents. Unsupported
rules remain explicit unavailable coverage, NOT retired and NOT healthy.
"""
from __future__ import annotations
from collections.abc import Mapping
from datetime import datetime
import math
import time
import importlib.util
from pathlib import Path
import sys

SUPPORTED = frozenset({'BS-overdue-wake', 'BS-parent-done', 'BS-stuck-run', 'BS-review-no-reviewer', 'BS-long-wait', 'BS-unexplained-wait', 'BS-no-progress'})
PARTIAL = frozenset({'BS-long-wait', 'BS-unexplained-wait', 'BS-no-progress'})
TERMINAL = frozenset({'done', 'archived', 'cancelled'})

# A path-qualified key retires only the deleted owner-wake suppression path,
# not the surviving BS-unexplained-wait diagnosis or current Inbox producers.
CAPABILITIES = {
    'BS-long-wait:batch-declaration': {
        'coverage':'unavailable', 'reason':
        'CanonicalSources current CP state_projection wait row and structural_state wait specs '
        'have no qualified legacy scheduled.payload.clock_only plus awaiting.why declaration; '
        'live typed wait.note is not that independent rationale or batch flag; '
        '8h policy is retained in checkpoint_pacing, not acquired from a timer'},
    'BS-long-wait:deploy-window-observation': {
        'coverage':'unavailable', 'reason':
        'CanonicalSources current CP state_projection wait row and structural_state wait specs '
        'have no qualified scheduled.payload.awaiting.deploy_window state/observed_at plus awaiting.why; '
        'live typed wait.created_at is not an observation stamp; 24h policy remains in checkpoint_pacing'},
    'BS-long-wait:local-ci-rationale': {
        'coverage':'unavailable', 'reason':
        'CanonicalSources current CP wait.note/schedule_reason does not acquire the independent '
        'legacy scheduled.payload.awaiting.why local-CI rationale or exact external not_resolvable state; '
        'live CI producers are not retired; 2h policy remains in checkpoint_pacing'},
    'BS-long-wait:legacy-prose-target': {
        'coverage':'unavailable', 'reason':
        'CanonicalSources has no qualified scan.wait_producer/_core_wait wait_state/waiting_on/'
        'waiting_since acquisition; live typed target IDs and opaque scripts cannot establish '
        'a target or producer kind inferred from legacy prose'},
    'BS-long-wait:resource-target': {
        'coverage':'unavailable', 'reason':
        'CanonicalSources current CP wait specs have no resource kind/target/probe custody acquisition '
        'for live hermes_cli.kanban_wait_info.LIVE_PRODUCER_KINDS/next_actor; '
        'resource is not retired and a timer is not a resource availability observation'},
    'BS-fix-tracking:legacy-receipt': {
        'coverage': 'unavailable', 'reason':
        'scan.Sources.tracked/open_fix_card local ledger-live.jsonl and self_work_intake '
        'receipt premises have no qualified current CP cross-owner link in CanonicalSources; '
        'live same-owner idempotency-key cards are observed separately, never inferred from saved receipts'},
    'BS-long-wait:external-condition': {
        'coverage': 'unavailable', 'reason':
        'producer_rules.diagnose/_external_shape and canonical_sources.CanonicalSources.detail '
        'have no independent exact CI/deploy/named opaque-condition result acquisition; '
        'live aurora_sessions.get_session_outcome is not exact external completion; '
        'saved shell receipts and typed deadlines prove neither completion nor healthy pending'},
    'BS-no-progress:semantic': {
        'coverage': 'unavailable', 'reason':
        'gateway/session_stored_reads.py:transcript/_readable_target and '
        'gateway/session_ancillary.py:read/process_snapshot are live; '
        'CanonicalSources has no session:read/current-route/lineage/cursor or resident-registry acquisition; '
        'prediction/snapshot/miss-rearm evidence unavailable, not healthy'},
    'BS-no-progress:transcript': {
        'coverage': 'unavailable', 'reason':
        'gateway/session_stored_reads.py:transcript/_readable_target live; '
        'CanonicalSources lacks authorized Connection/SessionRef, session:read, '
        'current-route/lineage and bounded cursor acquisition'},
    'BS-no-progress:process': {
        'coverage': 'unavailable', 'reason':
        'gateway/session_ancillary.py:read(kind=processes)/process_snapshot live; '
        'CanonicalSources lacks resident-session/session:read/current-route/lineage/registry custody'},
    'BS-ready-worker-free:eligibility': {
        'coverage': 'unavailable', 'reason':
        'CP3711 routes/scheduler.py:eligibility and routes/leases.py:eligibility are live; '
        'CanonicalSources lacks authorized independent worker/capability envelopes and '
        'timed-admission/maintenance/lane qualification; advertised slots/pending claim are not eligibility'},
    'BS-notice-undelivered': {
        'coverage': 'unavailable', 'reason':
        'live hermes_cli.kanban_db_notify subscription/cursor delivery producers survive; '
        'CanonicalSources has no authorized subscription inventory, cursor/event or recipient-session '
        'acquisition; chat-closeout deletion does not retire subscription_lag or Inbox'},
    'BS-notice-undelivered:chat-closeout': {
        'coverage': 'retired', 'reason': 'chat-closeout deleted in #814'},
    'BS-unexplained-wait:chat-closeout-wake': {
        'coverage': 'retired', 'reason': 'chat-closeout deleted in #814'},
}


def capability_diagnose(e, source, wanted, now, *, clock=None):
    """Retired or unacquired paths are inert, never healthy observations."""
    selected = set(wanted) & CAPABILITIES.keys()
    if not selected:
        return [], None
    return [], '; '.join(f'{key}: {CAPABILITIES[key]["reason"]}' for key in sorted(selected))


class EvidenceUnavailable(ValueError):
    pass


def stamp(value):
    if not isinstance(value, str):
        raise EvidenceUnavailable('missing canonical timestamp')
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            raise ValueError('timezone required')
        result = dt.timestamp()
        if not math.isfinite(result):
            raise ValueError('finite timestamp required')
        return result
    except (ValueError, OverflowError) as exc:
        raise EvidenceUnavailable('malformed canonical timestamp') from exc


def chronology(e, now):
    """Validate history identities/times before deriving an absence diagnosis."""
    times = [stamp(e.card['updated_at'])]
    # Current CP comments do not necessarily emit a card_event. Count every
    # comment conservatively as board activity, not as semantic progress.
    times.extend(stamp(c['created_at']) for c in e.comments)
    ids = set()
    for event in e.events:
        if (type(event.get('id')) is not int or event['id'] in ids or
                not isinstance(event.get('kind'), str) or not isinstance(event.get('payload'), Mapping)):
            raise EvidenceUnavailable('unknown event identity or payload')
        ids.add(event['id'])
        times.append(stamp(event.get('created_at')))
    runs = set()
    for run in e.runs:
        rid = run.get('id')
        if not isinstance(rid, str) or not rid or rid in runs:
            raise EvidenceUnavailable('unknown or duplicate run identity')
        runs.add(rid)
        times.append(stamp(run.get('started_at')))
        if run.get('ended_at') is not None:
            end = stamp(run['ended_at'])
            if end < times[-1]:
                raise EvidenceUnavailable('run end before start')
            times.append(end)
        if run.get('last_heartbeat_at') is not None:
            beat = stamp(run['last_heartbeat_at'])
            if beat < stamp(run['started_at']):
                raise EvidenceUnavailable('heartbeat before admission')
            times.append(beat)
        if run.get('status') != 'running' and run.get('ended_at') is None:
            raise EvidenceUnavailable('unterminated non-running run')
    if any(t > now for t in times):
        raise EvidenceUnavailable('future history')
    return max(times)


def clock_wait(e, now):
    """Only the current typed clock episode, not a shell/probe backstop."""
    if len(e.waits) != 1:
        raise EvidenceUnavailable('clock wait requires one exact current wait')
    w = e.waits[0]
    if (not isinstance(w.get('id'), str) or not w['id'] or w.get('card_id') != e.card['id']
            or w.get('state') != 'waiting' or w.get('kind') not in ('clock', 'timer')
            or not isinstance(w.get('predicate'), Mapping) or w['predicate']):
        raise EvidenceUnavailable('not a pure typed clock wait')
    if any(w.get(k) is not None for k in ('target', 'target_card_id', 'repo', 'pr_number', 'git_sha', 'gh_run_id', 'probe_name')):
        raise EvidenceUnavailable('clock carries producer targeting')
    if any(w.get(k) is not None for k in ('satisfied_at', 'satisfied_by', 'satisfied_reason')):
        raise EvidenceUnavailable('clock waiting projection contradicts satisfaction evidence')
    created, due = stamp(w.get('created_at')), stamp(w.get('wake_deadline_at'))
    if created > now or due < created:
        raise EvidenceUnavailable('clock chronology unavailable')
    matching = [event for event in e.events if event['kind'] == 'card.wait_created'
                and event['payload'].get('wait_id') == w['id']]
    if len(matching) != 1:
        raise EvidenceUnavailable('exact wait episode event unavailable')
    # PostgreSQL event DEFAULT now() is transaction-start time, while the wait
    # timestamp is sampled by Python inside that transaction. Order by exact
    # episode ID/payload and admission fences, not unsupported cross-clock <=.
    event = matching[0]
    if (event['payload'].get('kind') != w['kind']
            or stamp(event['payload'].get('wake_deadline_at')) != due
            or stamp(event['created_at']) > now):
        raise EvidenceUnavailable('wait event disagrees with current wait')
    if any(stamp(r['started_at']) > stamp(event['created_at']) for r in e.runs):
        raise EvidenceUnavailable('new admission after wait')
    if any(x['kind'] == 'lease.claimed' and x['id'] > event['id'] for x in e.events):
        raise EvidenceUnavailable('new lease after wait')
    return w, due


def producer_wait(e, now):
    """Narrow CI/deploy backstop observation; producer state stays UNOBSERVED.

    CP aef6f070 structural_state.py CiWaitSpec/DeployWaitSpec,
    serialize_wait_row and create_card_wait. No execution of an opaque predicate,
    no target lookup or assumption that its deadline means it completed.
    """
    if len(e.waits) != 1:
        raise EvidenceUnavailable('producer wait requires one exact current wait')
    w = e.waits[0]
    required = {'id', 'card_id', 'state', 'kind', 'target', 'wake_deadline_at',
                'created_at', 'predicate', 'note', 'target_card_id', 'repo', 'pr_number',
                'git_sha', 'gh_run_id', 'probe_name'}
    if not required <= set(w):
        raise EvidenceUnavailable('incomplete typed producer wait')
    if (not isinstance(w['id'], str) or not w['id'] or w['card_id'] != e.card['id']
            or w['state'] != 'waiting' or w['kind'] not in ('ci', 'deploy')
            or not isinstance(w['target'], str) or not w['target'].strip()
            or not isinstance(w['predicate'], Mapping) or w['predicate']
            or (w['note'] is not None and not isinstance(w['note'], str))):
        raise EvidenceUnavailable('uninterpreted producer wait')
    # Rich GitHub/card/probe contracts and polled predicates need independent
    # ports. Refuse them, rather than use CI/deploy as a lossy generic wrapper.
    targets = ('target_card_id', 'repo', 'pr_number', 'git_sha', 'gh_run_id', 'probe_name')
    # GET card.waits is state_projection's WHERE state='waiting' projection,
    # not serialize_wait_row's full result. It omits satisfaction columns.
    # The canonical waiting state is mandatory; contradictory optional fields
    # from a full row remain refused rather than being ignored.
    if any(w.get(k) is not None for k in (*targets, 'satisfied_at', 'satisfied_by', 'satisfied_reason')):
        raise EvidenceUnavailable('rich or satisfied producer wait not supported')
    created, due = stamp(w['created_at']), stamp(w['wake_deadline_at'])
    if created > now or due < created:
        raise EvidenceUnavailable('producer wait chronology unavailable')
    matching = [ev for ev in e.events if ev['kind'] == 'card.wait_created'
                and ev['payload'].get('wait_id') == w['id']]
    if len(matching) != 1:
        raise EvidenceUnavailable('exact producer wait episode unavailable')
    ev = matching[0]
    p = ev['payload']
    if (p.get('kind') != w['kind'] or p.get('card_status') != 'scheduled'
            or stamp(p.get('wake_deadline_at')) != due
            or stamp(ev['created_at']) > now
            or any(k not in p or p[k] != w[k] for k in targets)):
        raise EvidenceUnavailable('producer event disagrees with current wait')
    if any(stamp(r['started_at']) > stamp(ev['created_at']) for r in e.runs):
        raise EvidenceUnavailable('new admission after producer wait')
    if any(x['kind'] == 'lease.claimed' and x['id'] > ev['id'] for x in e.events):
        raise EvidenceUnavailable('new lease after producer wait')
    return w, due


def card_state_wait(e, now):
    """Exact terminal card-state predicate, not prose or a guessed done target.

    CP structural_state.py: CardWaitAliasSpec/CardStateWaitSpec,
    create_card_wait and evaluate_card_state_predicate. Nonterminal/from-state
    predicates remain uninterpreted rather than silently replaced by completion.
    """
    if len(e.waits) != 1:
        raise EvidenceUnavailable('card wait requires one exact current wait')
    w = e.waits[0]
    required = {'id', 'card_id', 'state', 'kind', 'target', 'target_card_id',
                'wake_deadline_at', 'created_at', 'predicate', 'note',
                'repo', 'pr_number', 'git_sha', 'gh_run_id', 'probe_name'}
    if not required <= set(w):
        raise EvidenceUnavailable('incomplete typed card wait')
    target = w['target_card_id']
    if (not isinstance(w['id'], str) or not w['id'] or w['card_id'] != e.card['id']
            or w['state'] != 'waiting' or w['kind'] not in ('card', 'card_state')
            or not isinstance(target, str) or not target or target == e.card['id']
            or w['target'] != target or not isinstance(w['predicate'], Mapping)
            or (w['note'] is not None and not isinstance(w['note'], str))):
        raise EvidenceUnavailable('uninterpreted card wait')
    other_fields = ('repo', 'pr_number', 'git_sha', 'gh_run_id', 'probe_name')
    if any(w.get(k) is not None for k in (*other_fields, 'satisfied_at', 'satisfied_by', 'satisfied_reason')):
        raise EvidenceUnavailable('rich or satisfied card wait not supported')
    pred = w['predicate']
    if (set(pred) - {'card_id', 'until_statuses', 'from_statuses'}
            or pred.get('card_id') != target or pred.get('from_statuses') not in (None, ())):
        raise EvidenceUnavailable('card predicate not ported')
    until = pred.get('until_statuses', ())
    if (not isinstance(until, tuple) or any(not isinstance(s, str) or s not in TERMINAL for s in until)
            or len(set(until)) != len(until)):
        raise EvidenceUnavailable('nonterminal or malformed card predicate')
    created = stamp(w['created_at'])
    due = stamp(w['wake_deadline_at']) if w['wake_deadline_at'] is not None else None
    if created > now or (due is not None and due < created):
        raise EvidenceUnavailable('card wait chronology unavailable')
    matching = [ev for ev in e.events if ev['kind'] == 'card.wait_created'
                and ev['payload'].get('wait_id') == w['id']]
    if len(matching) != 1:
        raise EvidenceUnavailable('exact card wait episode unavailable')
    ev = matching[0]
    p = ev['payload']
    if (p.get('kind') != w['kind'] or p.get('card_status') != 'scheduled'
            or 'wake_deadline_at' not in p
            or (p['wake_deadline_at'] is None) != (due is None)
            or (due is not None and stamp(p['wake_deadline_at']) != due)
            or p.get('target_card_id') != target
            or any(k not in p or p[k] != w[k] for k in other_fields)
            or stamp(ev['created_at']) > now):
        raise EvidenceUnavailable('card event disagrees with current wait')
    if any(stamp(r['started_at']) > stamp(ev['created_at']) for r in e.runs):
        raise EvidenceUnavailable('new admission after card wait')
    if any(x['kind'] == 'lease.claimed' and x['id'] > ev['id'] for x in e.events):
        raise EvidenceUnavailable('new lease after card wait')
    return w, due, frozenset(until) if until else TERMINAL


def projection_only_metadata(e, now):
    """Check typed clock or narrow CI/deploy metadata, never prose.

    Do not allowlist arbitrary fields or ignore legacy spend/containment markers.
    Rich targets and predicates need separate rule-specific current ports.
    """
    meta = e.card['metadata']
    if meta.get('aurora_native', True) is not True:
        return False
    extra = set(meta) - {'aurora_native'}
    if not extra:
        return True
    card_wait = len(e.waits) == 1 and e.waits[0].get('kind') in ('card', 'card_state')
    allowed = {'scheduled_until', 'schedule_reason', 'wait'} | ({'wake_on_card'} if card_wait else set())
    if not extra <= allowed:
        return False
    if card_wait:
        w, due, _ = card_state_wait(e, now)
        if meta.get('wake_on_card') != w['predicate']:
            return False
    else:
        w, due = (producer_wait(e, now) if len(e.waits) == 1 and
                  e.waits[0].get('kind') in ('ci', 'deploy') else clock_wait(e, now))
    if 'scheduled_until' in meta and (due is None or stamp(meta['scheduled_until']) != due):
        return False
    if 'schedule_reason' in meta and meta['schedule_reason'] != w.get('note'):
        return False
    expected = {'kind': 'clock' if w['kind'] in ('clock', 'timer') else w['kind']}
    if w.get('target'):
        expected['target'] = w['target']
    return 'wait' not in meta or meta['wait'] == expected


def refusal(e, now, *, running=False):
    why = e.refusal(now)
    if why in (None, 'execution_owned') and not projection_only_metadata(e, now):
        return 'metadata_uninterpreted'
    if why == 'metadata_uninterpreted' and projection_only_metadata(e, now):
        # e.refusal checks metadata before decision and execution; retain those
        # later checks explicitly, not just the first reported refusal.
        if e.card.get('blocking_question') or e.card.get('blocking_choices'):
            return 'decision'
        if e.card.get('current_run_id') or e.card.get('lease_owner'):
            return None if running else 'execution_owned'
        return None
    if why == 'execution_owned' and running:
        return None
    return why


def finding(e, rule, variant, summary, details):
    return {'id': rule, 'card': e.card['id'], 'board': 'default', 'chat': e.owning_session_id,
            'title': str(e.card.get('title') or e.card['id']), 'summary': summary,
            'variant': variant, 'area': 'hermes', 'fingerprint': rule + ':default/' + e.card['id'],
            'evidence': {'source': 'canonical_cp', 'version': e.card['version'],
                         'observed_at': e.observed_at, 'owning_session_id': e.owning_session_id,
                         **details},
            'fix': {'kind': 'card', 'action': 'investigate the canonical source and its dispatcher; do not release or reclaim from this observation',
                    'commands': [], 'why': 'read evidence is not atomic execution, wake or hold-release authority'}}


def unexplained_block(e, now, last):
    """Observe an unheld dependency block with no canonical prerequisites.

    CP normalizes a null blocked-card kind to human/dependency. It does NOT
    expose whether projected human custody originally had a null kind. Never
    reinterpret that projected human block as unowned or repair its ask here.
    Only an explicit dependency block with a complete, empty dependency history
    can produce this manual orphan diagnosis; it is not promotion authority.
    """
    if e.card['block_kind'] != 'dependency':
        return [], 'block_kind_owned_or_uninterpreted'
    if e.card.get('lease_expires_at') is not None:
        return [], 'lease_snapshot_unowned'
    if e.dependencies:
        return [], 'dependency_workflow'
    if 'last_error' not in e.card or 'blocked_at' not in e.card:
        raise EvidenceUnavailable('incomplete canonical block reason projection')
    reason = e.card['last_error']
    if reason is not None and not isinstance(reason, str):
        raise EvidenceUnavailable('malformed canonical block error')
    blocked_at = stamp(e.card['blocked_at'])
    if blocked_at > now:
        raise EvidenceUnavailable('future canonical block')
    if reason is not None and reason.strip():
        return [], None
    # Every subsequent event/run/heartbeat/end and card update resets the
    # observation grace. A long live run is not time spent waiting after it.
    waiting = now - max(blocked_at, last)
    if waiting < 1800:
        return [], None
    return [finding(e, 'BS-unexplained-wait', 'orphan_dependency',
                    'canonical dependency block has no prerequisites or reason; investigate without releasing it',
                    {'blocked_at': e.card['blocked_at'], 'waiting_s': waiting})], None


def runtime_visibility(e, run, now):
    """Manual board-report visibility gap on an exact currently live run.

    CP heartbeat_run advances card.updated_at even for automatic heartbeats.
    It does not append an ordinary heartbeat card_event. Do not anchor to that
    mutable timestamp, a previous snapshot, or another run's liveness. Treat
    ALL events/comments as reports (not verified semantic progress); richer
    session predictions and noise classification remain explicitly unavailable.
    """
    beat = stamp(run.get('last_heartbeat_at'))
    if beat != stamp(e.card.get('last_heartbeat_at')):
        return [], 'heartbeat_snapshot_changed'
    if not 0 <= now - beat <= 300 or stamp(run['lease_expires_at']) <= now:
        return [], 'runtime_liveness_unavailable'
    anchor = max([stamp(run['started_at']),
                  *(stamp(ev['created_at']) for ev in e.events),
                  *(stamp(c['created_at']) for c in e.comments)])
    updated = stamp(e.card['updated_at'])
    if updated != beat:
        # A card mutation not explained by this exact heartbeat is visible
        # activity too; ignoring it could manufacture silence.
        anchor = max(anchor, updated)
    silent = now - anchor
    if silent < 4 * 3600:
        return [], None
    return [finding(e, 'BS-no-progress', 'runtime_unverified',
                    'no canonical board report for four hours; runtime progress unknown',
                    {'run_id': run['id'], 'worker_id': run['worker_id'],
                     'runtime_live': True, 'runtime_progress': 'unknown',
                     'board_silent_s': silent, 'last_board_report_at': anchor,
                     'last_heartbeat_at': run['last_heartbeat_at'],
                     'lease_expires_at': run['lease_expires_at']})], None


def diagnose(e, source, wanted, now, *, clock=None):
    if wanted and set(wanted) <= CAPABILITIES.keys():
        return capability_diagnose(e, source, wanted, now, clock=clock)
    status = e.card['status']
    relevant = ({'scheduled': {'BS-overdue-wake', 'BS-long-wait', 'BS-parent-done'}, 'todo': {'BS-parent-done'},
                 'blocked': {'BS-parent-done', 'BS-unexplained-wait'}, 'running': {'BS-stuck-run', 'BS-no-progress'},
                 'review': {'BS-review-no-reviewer'}}.get(status, set()) & wanted)
    if not relevant:
        return [], None
    why = refusal(e, now, running=status == 'running')
    if why:
        return [], why
    last = chronology(e, now)
    live = [r for r in e.runs if r.get('status') == 'running']
    if status != 'running' and live:
        return [], 'history_execution_owned'
    if status == 'scheduled':
        if not e.waits:
            return [], 'scheduled_without_typed_wait'
        if len(e.waits) == 1 and e.waits[0].get('kind') in ('card', 'card_state'):
            if 'BS-parent-done' not in relevant:
                return [], None
            w, _, until = card_state_wait(e, now)
            if e.card.get('lease_expires_at') is not None:
                return [], 'lease_snapshot_unowned'
            target = source.detail(w['target_card_id'])
            if target is None:
                return [], 'target_source_unavailable'
            # The target was observed after the caller sampled `now`. A real
            # moving clock must not classify that fresh read as future evidence.
            now = clock() if clock is not None else now
            if refusal(e, now):
                return [], 'waiter_stale_after_target_read'
            if target.refusal(now) is not None:
                return [], 'target_guarded'
            target_last = chronology(target, now)
            if any(r.get('status') == 'running' for r in target.runs) or target.waits:
                return [], 'target_execution_or_wait_owned'
            if target.card['status'] not in until:
                return [], None
            completed = stamp(target.card.get('completed_at'))
            if completed > now:
                raise EvidenceUnavailable('future target completion')
            # A just-created wait on an old terminal target gets its own grace;
            # age from another park or pre-admission display is never inherited.
            since = now - max(completed, stamp(w['created_at']), last, target_last)
            if since < 600:
                return [], None
            return [finding(e, 'BS-parent-done', 'awaited_done',
                            'typed card condition is terminal but its exact wait remains unsatisfied',
                            {'wait_id': w['id'], 'awaited': w['target_card_id'],
                             'target_status': target.card['status'], 'target_version': target.card['version'],
                             'since_satisfied_s': since})], None
        if len(e.waits) == 1 and e.waits[0].get('kind') in ('ci', 'deploy'):
            # This narrow generic path has already checked metadata/guards;
            # external diagnoses themselves belong to the delegated rule.
            return [], None
        if 'BS-overdue-wake' not in relevant:
            if len(e.waits) == 1 and e.waits[0].get('kind') in ('clock', 'timer'):
                return [], None
            raise EvidenceUnavailable('current producer wait kind not ported')
        w, due = clock_wait(e, now)
        if now - due < 1800:
            return [], None
        return [finding(e, 'BS-overdue-wake', 'clock_overdue', 'typed clock deadline passed without a wake',
                        {'wait_id': w['id'], 'deadline_at': w['wake_deadline_at'], 'overdue_s': now - due})], None
    if e.waits:
        return [], 'wait_present'
    if status == 'blocked' and 'BS-unexplained-wait' in relevant:
        # A real dependency history belongs to parent promotion, not to the
        # orphan diagnostic; selecting one rule must not emit another rule.
        if not e.dependencies or e.card['block_kind'] != 'dependency':
            return unexplained_block(e, now, last)
        if 'BS-parent-done' not in relevant:
            return [], 'dependency_workflow'
    if status == 'review':
        if now - last < 3600:
            return [], None
        return [finding(e, 'BS-review-no-reviewer', 'idle_manual_review', 'review has no current or unterminated run',
                        {'idle_s': now - last})], None
    if status == 'running':
        rid = e.card.get('current_run_id')
        if not isinstance(rid, str) or len(live) != 1 or live[0]['id'] != rid:
            raise EvidenceUnavailable('current_run_unavailable')
        run = live[0]
        if (run.get('ended_at') is not None or not isinstance(run.get('worker_id'), str)
                or not run['worker_id'] or run['worker_id'] != e.card.get('lease_owner')):
            raise EvidenceUnavailable('run_custody_mismatch')
        expiry = stamp(e.card.get('lease_expires_at'))
        if expiry != stamp(run.get('lease_expires_at')):
            raise EvidenceUnavailable('lease_snapshot_changed')
        if stamp(e.card.get('last_heartbeat_at')) != stamp(run.get('last_heartbeat_at')):
            raise EvidenceUnavailable('heartbeat_snapshot_changed')
        if 'BS-stuck-run' not in relevant:
            return runtime_visibility(e, run, now)
        if now - expiry <= 300 and now - last <= 3600:
            return runtime_visibility(e, run, now) if 'BS-no-progress' in relevant else ([], None)
        return [finding(e, 'BS-stuck-run', 'lease_expired' if now - expiry > 300 else 'quiet',
                        'current run needs worker investigation, not automatic reclamation',
                        {'run_id': rid, 'worker_id': run['worker_id'], 'quiet_s': now - last,
                         'lease_expires_at': run['lease_expires_at']})], None
    if 'BS-parent-done' not in relevant:
        return [], 'dependency_workflow' if status == 'blocked' else None
    if status == 'blocked' and e.card.get('block_kind') != 'dependency':
        return [], 'non_dependency_block'
    if not e.dependencies:
        return [], None
    completed, parents = [], []
    for dep in e.dependencies:
        other = source.detail(dep)
        if other is None:
            return [], 'dependency_source_unavailable'
        now = clock() if clock is not None else now
        if refusal(e, now):
            return [], 'dependent_stale_after_parent_read'
        parents.append(other)
        if any(parent.refusal(now) is not None for parent in parents):
            return [], 'dependency_guarded'
        activity = chronology(other, now)
        if other.card['status'] not in TERMINAL:
            return [], None
        completion = stamp(other.card.get('completed_at'))
        if completion > now:
            raise EvidenceUnavailable('future prerequisite completion')
        completed.append(max(completion, activity))
    since = now - max(*completed, last)
    if since < 600:
        return [], None
    return [finding(e, 'BS-parent-done', 'all_terminal', 'all canonical prerequisites finished but promotion did not occur',
                    {'dependencies': list(e.dependencies), 'since_last_parent_s': since})], None


RULE_MODULES = {
    'ready_rules': frozenset({'BS-ready-worker-free', 'BS-broken-chain'}),
    'producer_rules': frozenset({'BS-long-wait'}),
    'progress_rules': frozenset({'BS-no-progress'}),
    'unexplained_rules': frozenset({'BS-unexplained-wait'}),
}


def rule_module(name):
    """Load only the committed local rule, with one canonical helper identity."""
    key = '_session_repair_' + name
    path = Path(__file__).with_name(name + '.py')
    module = sys.modules.get(key)
    if module is None or getattr(module, '__file__', None) != str(path):
        spec = importlib.util.spec_from_file_location(key, path)
        if spec is None or spec.loader is None:
            raise EvidenceUnavailable('rule loader unavailable: ' + name)
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(key, None)
            raise
    capabilities = getattr(module, 'CAPABILITIES', None)
    if not isinstance(capabilities, Mapping) or set(capabilities) != RULE_MODULES[name]:
        raise EvidenceUnavailable('missing exact rule capability map: ' + name)
    for value in capabilities.values():
        if (not isinstance(value, Mapping) or value.get('coverage') not in
                {'supported', 'partial', 'retired', 'unavailable'} or
                not isinstance(value.get('reason'), str) or not value['reason'].strip()):
            raise EvidenceUnavailable('malformed rule capability: ' + name)
    if not callable(getattr(module, 'diagnose', None)):
        raise EvidenceUnavailable('missing rule diagnosis: ' + name)
    return module


def dependency_condition_investigation(e, source, now, producer):
    """Observe an overdue typed backstop while retaining its dependency hold.

    This is not eligibility and must not rerun the producer with a fabricated
    dependency-free view. Check every guard, including guards after dependency
    in CanonicalCardEvidence.refusal. Opaque condition results stay unobserved.
    """
    if not source.complete or source.errors:
        return [], 'source_unavailable'
    if e.card['status'] != 'scheduled' or e.unmet_dependencies <= 0:
        return [], 'dependency_condition_not_applicable'
    if not e.dependencies or e.unmet_dependencies > len(e.dependencies):
        raise EvidenceUnavailable('dependency count lacks qualified prerequisite identities')
    if not math.isfinite(now) or not 0 <= now-e.observed_at <= 30:
        return [], 'source_stale'
    if not e.histories_complete:
        return [], 'history_unavailable'
    if e.holds:
        return [], 'held'
    if e.budget['exceeded']:
        return [], 'budget'
    if e.circuit_breaker['tripped']:
        return [], 'circuit_breaker'
    if e.card.get('admission_hold'):
        return [], 'admission_hold'
    if e.card.get('blocking_question') or e.card.get('blocking_choices'):
        return [], 'decision'
    if (e.card.get('current_run_id') or e.card.get('lease_owner')
            or e.card.get('lease_expires_at') is not None
            or any(r.get('status') == 'running' for r in e.runs)):
        return [], 'execution_owned'
    last = chronology(e, now)
    w, due = producer._wait(e, now, sys.modules[__name__])
    if not producer._metadata(e, w, sys.modules[__name__]):
        return [], 'metadata_uninterpreted'
    if w['kind'] not in producer.EXTERNAL:
        return [], 'dependency'  # card-predicate target custody is not waived
    producer._external_shape(w, sys.modules[__name__])
    if due is None:
        return [], 'producer_deadline_unavailable'
    if now-due < 1800 or now-last < 2700:
        return [], 'dependency'
    f = finding(e, 'BS-long-wait', 'dependency_condition_unverified',
                'typed producer backstop passed while prerequisite execution remains held',
                {'wait_id': w['id'], 'wait_kind': w['kind'], 'target': w['target'],
                 'deadline_at': w['wake_deadline_at'], 'overdue_s': now-due,
                 'quiet_s': now-last, 'producer_state': 'unobserved',
                 'dependency_held': True, 'unmet_dependencies': e.unmet_dependencies,
                 'dependencies': list(e.dependencies), 'predicate': dict(w['predicate']),
                 'typed_target': {k: w[k] for k in producer.TARGETS}})
    f['fix']['action'] = 'investigate the typed condition without resuming owner; retain every prerequisite hold'
    return [f], 'dependency'


def checkpoint_pacing(spec, now):
    """Pure bounded-policy reducer, not a producer or an acquisition adapter.

    The complete shape keeps note, rationale, batch declaration and window
    observation distinct. Current wait.note/created_at cannot manufacture the
    latter three facts. Missing acquisition must use a closed capability path.
    """
    import re
    fields = {'mode', 'kind', 'target', 'episode_at', 'deadline_at', 'note',
              'rationale', 'clock_only', 'observed_at', 'window_state'}
    if not isinstance(spec, Mapping) or set(spec) != fields:
        raise EvidenceUnavailable('incomplete local checkpoint policy shape')
    if spec['mode'] not in ('short', 'batch', 'window') or spec['kind'] not in ('ci', 'deploy'):
        raise EvidenceUnavailable('unknown local checkpoint policy')
    if (not isinstance(spec['target'], str) or not isinstance(spec['note'], (str, type(None)))
            or not isinstance(spec['rationale'], (str, type(None)))
            or type(spec['clock_only']) is not bool
            or spec['window_state'] not in (None, 'blocked')):
        raise EvidenceUnavailable('malformed local checkpoint policy facts')
    if spec['observed_at'] is not None:
        stamp(spec['observed_at'])  # validate even a non-selected observation field
    if (spec['mode'] != 'window' and (spec['observed_at'] is not None or spec['window_state'] is not None)):
        raise EvidenceUnavailable('foreign local checkpoint observation facts')
    at, due = stamp(spec['episode_at']), stamp(spec['deadline_at'])
    if not math.isfinite(now) or at > now or due < at:
        raise EvidenceUnavailable('local checkpoint chronology unavailable')
    if not at <= now < due:
        return False
    target = spec['target']
    opaque = bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', target))
    pollable = bool(re.search(r'://|www\.', target, re.I))
    rationale = bool(spec['rationale'] and spec['rationale'].strip())
    if spec['mode'] == 'short':
        return due-at <= 7200 and ((spec['kind'] == 'deploy' and opaque)
            or (spec['kind'] == 'ci' and bool(target.strip()) and not pollable and rationale))
    if spec['kind'] != 'deploy' or not target.strip() or not rationale:
        return False
    if spec['mode'] == 'batch':
        return spec['clock_only'] and not pollable and due-at <= 8*3600
    observed = spec['observed_at']
    return (spec['window_state'] == 'blocked' and observed is not None
            and 0 <= at-stamp(observed) <= 900 and due-at <= 24*3600)


def local_checkpoint_investigation(e, source, now, producer):
    """Apply acquired short rollout pacing and due-now checkpoint boundaries.

    No current CP field carries legacy clock_only/deploy_window/awaiting.why.
    Those independently named acquisitions stay unavailable; never derive them
    from note, prose or wait creation. This adapter observes no external result.
    """
    if not source.complete or source.errors:
        return [], 'source_unavailable'
    last = chronology(e, now)
    w, due = producer._wait(e, now, sys.modules[__name__])
    why = producer._guard(e, now, sys.modules[__name__], w)
    if why:
        return [], why
    if e.card.get('lease_expires_at') is not None or any(r.get('status') == 'running' for r in e.runs):
        return [], 'history_execution_owned'
    producer._external_shape(w, sys.modules[__name__])
    if due is None:
        return [], 'producer_deadline_unavailable'
    # Rich refinements retain producer_rules semantics; this preserves only the
    # generic rollout observation, not a lossy Git/CI predicate wrapper.
    if w['kind'] not in ('ci', 'deploy') or any(w[k] is not None for k in producer.TARGETS):
        return [], None
    # Current due-now/600s-overdue CI investigation needs no invented rationale.
    # Its future local-rationale exception remains a separate unavailable path.
    if w['kind'] == 'ci' and due > now:
        return [], None
    spec = {'mode':'short', 'kind':w['kind'], 'target':w['target'],
            'episode_at':w['created_at'], 'deadline_at':w['wake_deadline_at'],
            'note':w['note'], 'rationale':None, 'clock_only':False,
            'observed_at':None, 'window_state':None}
    if checkpoint_pacing(spec, now) or now-last < 2700:
        return [], None
    return [finding(e, 'BS-long-wait', 'local_checkpoint_unverified',
                    'typed checkpoint is due or outside the bounded local observation policy; investigate manually',
                    {'wait_id':w['id'], 'wait_kind':w['kind'], 'target':w['target'],
                     'deadline_at':w['wake_deadline_at'], 'waited_s':now-stamp(w['created_at']),
                     'quiet_s':now-last, 'producer_state':'unobserved',
                     'policy':'short_rollout_2h' if w['kind'] == 'deploy' else 'checkpoint_due_now', 'condition_satisfied':False})], None


def unmatched_target_investigation(e, source, now, producer, *, clock=None):
    """Investigate a quiet unmatched target, never satisfy its CP predicate.

    Preserve the original four-hour waiter / one-hour producer policy without
    changing producer_rules' default terminal predicate. Only exact independent
    current reads count; a future target clock or any custody guard still wins.
    """
    if not source.complete or source.errors:
        return [], 'source_unavailable'
    if e.card['status'] != 'scheduled':
        return [], None
    last = chronology(e, now)
    w, _ = producer._wait(e, now, sys.modules[__name__])
    if w['kind'] not in ('card', 'card_state'):
        return [], None
    matches = producer._card_predicate(w, sys.modules[__name__])
    # This is the historical unmatched-default investigation, not a substitute
    # for explicitly chosen until/from statuses or a claim of condition_met.
    if w['predicate'].get('until_statuses') or w['predicate'].get('from_statuses'):
        return [], None
    why = producer._guard(e, now, sys.modules[__name__], w)
    if why:
        return [], why
    if e.card.get('lease_expires_at') is not None or any(r.get('status') == 'running' for r in e.runs):
        return [], 'history_execution_owned'
    target = source.detail(w['target_card_id'])
    if target is None:
        return [], 'target_source_unavailable'
    now = clock() if clock is not None else now
    if not source.complete or source.errors:
        return [], 'source_unavailable'
    why = producer._guard(e, now, sys.modules[__name__], w)
    if why:
        return [], 'waiter_' + why
    target_last = chronology(target, now)
    if matches(target.card['status']) or target.card['status'] not in ('ready', 'triage', 'scheduled'):
        return [], None
    why = producer._guard(target, now, sys.modules[__name__])
    if why:
        return [], 'producer_' + why
    if target.card.get('lease_expires_at') is not None or any(r.get('status') == 'running' for r in target.runs):
        return [], 'producer_execution_owned'
    if target.waits:
        tw, due = clock_wait(target, now)
        if target.card['status'] != 'scheduled':
            return [], 'producer_wait_unobserved'
        if due > now:
            return [], None
    waited = now - max(last, stamp(w['created_at']))
    quiet = now - target_last
    if waited < 4 * 3600 or quiet < 3600:
        return [], None
    return [finding(e, 'BS-long-wait', 'unmatched_target_quiet',
                    'the exact awaited card is quiet but its condition is not satisfied; investigate manually',
                    {'wait_id': w['id'], 'wait_kind': w['kind'], 'target': w['target_card_id'],
                     'target_status': target.card['status'], 'target_version': target.card['version'],
                     'waited_s': waited, 'producer_quiet_s': quiet,
                     'producer_state': 'unmatched', 'condition_satisfied': False})], None


def integrated_diagnose(e, source, wanted, now, *, clock=None):
    """Dispatch finite rule ports; never fall back to retired fixture readers."""
    _, retired_reason = capability_diagnose(None, None, wanted, now)
    wanted = set(wanted) - CAPABILITIES.keys()
    if not wanted:
        return [], retired_reason
    if ('BS-long-wait' in wanted and e.card['status'] == 'scheduled'
            and len(e.waits) == 1):
        # Arrival IDs and episode times are independent for imported history.
        # A lower-ID receipt at/after this wait cannot be treated as historical
        # absence merely because the older wait was imported later. This is a
        # qualification refusal, not an external completion observation.
        wait_events = [event for event in e.events
            if event['kind'] == 'card.wait_created'
            and event['payload'].get('wait_id') == e.waits[0].get('id')]
        if len(wait_events) == 1:
            anchor = wait_events[0]
            retired = rule_module('producer_rules').RETIRED_EVENTS
            if any(event['kind'] in retired and event['id'] < anchor['id']
                   and stamp(event['created_at']) >= stamp(anchor['created_at'])
                   for event in e.events):
                raise EvidenceUnavailable(
                    'retired receipt episode time conflicts with imported wait order')
    delegated = set().union(*RULE_MODULES.values())
    generic = wanted - delegated
    if ('BS-long-wait' in wanted and e.card['status'] == 'scheduled'
            and len(e.waits) == 1 and e.waits[0].get('kind') in (
                'ci', 'deploy', 'github_run', 'github_pr_checks', 'merge_queue',
                'release_sha', 'git_ancestor', 'named_probe')):
        # Only a SELECTED producer rule replaces clock/dependency parsing for
        # this external episode. It performs the full qualification below.
        # An overdue-wake-only scan retains the generic refusal diagnostics;
        # it cannot silently treat a malformed/unsupported producer as fine.
        generic -= {'BS-overdue-wake', 'BS-parent-done'}
    found, why = diagnose(e, source, generic, now, clock=clock)
    reasons = [reason for reason in (why, retired_reason) if reason]
    for name, selected in RULE_MODULES.items():
        if not wanted & selected:
            continue
        module = rule_module(name)
        current = clock() if clock is not None else now
        if (name == 'producer_rules' and e.card['status'] == 'scheduled'
                and len(e.waits) == 1 and e.waits[0].get('kind') in ('clock', 'timer')):
            # Pure clocks belong exclusively to BS-overdue-wake, not the
            # external producer module. Validate that exclusion, rather than
            # laundering a malformed producer as an irrelevant clock.
            chronology(e, current)
            clock_wait(e, current)
            continue
        if (name == 'producer_rules' and e.card['status'] == 'scheduled' and not e.waits):
            # Current scheduled status may lack a structural wait. Its complete
            # empty wait projection is observable, not a fabricated episode or
            # a failed GET. Preserve a refusal for this card; it cannot destroy
            # a separate qualified manual investigation of its idle target.
            chronology(e, current)
            reasons.append(refusal(e, current) or 'scheduled_without_typed_wait')
            continue
        rows, refusal_reason = module.diagnose(e, source, wanted & selected, current, clock=clock)
        if name == 'producer_rules' and refusal_reason == 'dependency':
            rows, refusal_reason = dependency_condition_investigation(e, source, current, module)
        elif (name == 'producer_rules' and not rows
              and refusal_reason in (None, 'producer_wait_unobserved')
              and e.card['status'] == 'scheduled' and len(e.waits) == 1
              and e.waits[0].get('kind') in ('card', 'card_state')):
            rows, refusal_reason = unmatched_target_investigation(e, source, current, module, clock=clock)
        elif (name == 'producer_rules' and not rows and refusal_reason is None
              and e.card['status'] == 'scheduled' and len(e.waits) == 1
              and e.waits[0].get('kind') in ('ci', 'deploy')):
            rows, refusal_reason = local_checkpoint_investigation(e, source, current, module)
        if (not isinstance(rows, list) or refusal_reason is not None and not isinstance(refusal_reason, str)
                or any(not isinstance(row, dict) or row.get('id') not in selected
                       or row.get('fix', {}).get('commands') != [] for row in rows)):
            raise EvidenceUnavailable('malformed or authoritative rule result: ' + name)
        if (name == 'progress_rules' and e.card['status'] == 'running'
                and refusal_reason in {'current_run_unavailable', 'run_custody_mismatch',
                                       'lease_snapshot_changed', 'heartbeat_snapshot_changed'}):
            # A missing/mismatched current run is failed source qualification,
            # not a healthy empty observation. Preserve the module's refusal
            # API while discarding any earlier card's findings scan-wide.
            raise EvidenceUnavailable(refusal_reason)
        if refusal_reason and refusal_reason.startswith('producer_evidence_unavailable: '):
            # The producer module uses its declared refusal channel for a
            # malformed/uninterpretable episode. This is failed qualification,
            # not a healthy negative that lets an earlier finding survive.
            raise EvidenceUnavailable(refusal_reason)
        found.extend(rows)
        if refusal_reason:
            reasons.append(refusal_reason)
    return found, '; '.join(dict.fromkeys(reasons)) or None


def scan(source_module, rules, retired_paths, *, source=None, target=None, client=None, now=None, clock=None):
    clock = (time.time if clock is None else clock) if now is None else lambda: now
    scanned_at = clock()
    start = time.monotonic()
    wanted = set(rules)
    errors, findings, refusals = [], [], {}
    capabilities = {r: {'coverage': 'partial' if r in PARTIAL else 'supported',
                        'reason': 'qualified canonical CP read observation only'} for r in SUPPORTED}
    for name, selected in RULE_MODULES.items():
        try:
            capabilities.update(rule_module(name).CAPABILITIES)
        except Exception as exc:
            for rule in selected:
                capabilities[rule] = {'coverage': 'unavailable',
                    'reason': type(exc).__name__ + ': current rule module unavailable'}
    capabilities.update(CAPABILITIES)
    active = set(capabilities)
    unsupported = wanted - active - {'BS-quiet-chat'}
    coverage = {r: ('retired' if r == 'BS-quiet-chat' else
                   capabilities[r]['coverage'] if r in active else 'unavailable') for r in wanted}
    for r in sorted(wanted & active):
        if coverage[r] != 'supported':
            errors.append({'where': r, 'error': capabilities[r]['reason']})
    for r in sorted(unsupported):
        errors.append({'where': r, 'error': 'current-source rule port incomplete; no legacy source or authority fallback'})
    cards, chats = 0, set()
    acquisition_complete = False

    def acquire(src):
        nonlocal cards, acquisition_complete
        rule_failed = False
        rows = src.load()
        if not src.complete:
            errors.extend(src.errors)
            if not src.errors:
                errors.append({'where': 'canonical inventory', 'error': 'incomplete acquisition'})
            return
        for initial in rows:
            if initial.card['status'] in TERMINAL:
                continue
            cards += 1
            chats.add(initial.owning_session_id)
            if str(initial.card.get('idempotency_key') or '').startswith('session-repair:'):
                continue
            if initial.card['status'] not in ('scheduled', 'todo', 'ready', 'blocked', 'running', 'review'):
                continue
            e = src.detail(initial.card['id'])
            if e is None:
                continue
            try:
                found, why = integrated_diagnose(e, src, wanted, clock(), clock=clock)
                findings.extend(found)
                if why:
                    refusals[e.card['id']] = why
            except EvidenceUnavailable as exc:
                rule_failed = True
                # Read refusal diagnostics survive qualification failure, but
                # findings and observed coverage never do (see below).
                refusals[e.card['id']] = str(exc)
                errors.append({'where': 'canonical rule ' + initial.card['id'], 'error': str(exc)})
        # Only exact keyed fixes inside this qualified owner scope are visible.
        # A local JSON ledger/intake receipt cannot establish a current CP card
        # identity, and absence here is never global absence or filing authority.
        for f in findings:
            prefix = 'session-repair:' + f['fingerprint'] + ':'
            candidates = sorted((initial for initial in rows
                if initial.owning_session_id == f['chat']
                and initial.card['status'] not in TERMINAL
                and str(initial.card.get('idempotency_key') or '').startswith(prefix)),
                key=lambda initial: initial.card['id'])
            for initial in candidates:
                fix = src.detail(initial.card['id'])
                if fix is None:
                    break
                try:
                    chronology(fix, clock())
                    if not 0 <= clock()-fix.observed_at <= 30:
                        raise EvidenceUnavailable('open fix source stale')
                    # Annotation only: holds/admission remain on the real fix;
                    # none is cleared or interpreted as permission to execute.
                    f['fix']['open_fix_card'] = fix.card['id']
                    f['evidence']['open_fix_card'] = {
                        'id': fix.card['id'], 'status': fix.card['status'],
                        'version': fix.card['version'], 'source': 'canonical_cp',
                        'owning_session_id': fix.owning_session_id,
                        'scope': 'same-owner keyed observation only'}
                    break
                except EvidenceUnavailable as exc:
                    rule_failed = True
                    errors.append({'where': 'canonical open fix ' + initial.card['id'], 'error': str(exc)})
        errors.extend(src.errors)
        acquisition_complete = src.complete and not src.errors and not rule_failed

    try:
        if wanted and wanted <= CAPABILITIES.keys():
            # Closed capability queries must not open even the current source.
            acquisition_complete = True
        elif source is not None:
            acquire(source)
        else:
            with source_module.open_canonical_sources(target, client=client, clock=clock) as src:
                acquire(src)
    except Exception as exc:
        acquisition_complete = False
        # Visible failure, never an empty healthy scan or a SQLite board fallback.
        errors.append({'where': 'canonical source', 'error': type(exc).__name__ + ': source unavailable'})
    if not acquisition_complete:
        # A qualified first card cannot survive loss of custody/completeness on
        # a later read. Report observed source coverage, not code capability.
        # Retired paths stay retired; source absence never un-retires them.
        findings.clear()
        for r in wanted & active:
            if capabilities[r]['coverage'] != 'retired':
                coverage[r] = 'unavailable'
    finished_at = clock()
    fresh = []
    for f in findings:
        age = finished_at - f['evidence']['observed_at']
        if not math.isfinite(age) or not 0 <= age <= 30:
            errors.append({'where': 'canonical finding ' + f['card'], 'error': 'source stale before scan completion'})
        else:
            fresh.append(f)
    if len(fresh) != len(findings):
        fresh.clear()
        for r in wanted & active:
            if capabilities[r]['coverage'] != 'retired':
                coverage[r] = 'unavailable'
    return {'source': 'canonical_cp', 'scanned_at': scanned_at, 'finished_at': finished_at,
            'duration_s': round(time.monotonic() - start, 3),
            'chats': len(chats), 'cards': cards, 'findings': fresh,
            'errors': errors[:50], 'error_count': len(errors), 'coverage': coverage,
            'refusals': refusals, 'retired_paths': dict(retired_paths), 'truncated_chats': 0,
            'excluded_chats': [], 'progress': {}, '_progress_snapshots': {}}
