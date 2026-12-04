"""One positive and one negative case per broken-session pattern, on a board built with core's kanban_db."""
import json

import pytest

pytest.importorskip('hermes_cli.kanban_db')

from sr_helpers import Env, fixtures  # noqa: E402

F = fixtures()


def canonical(row, data, rule):
    """Current CP observation, not the removed local board authority helpers."""
    from test_current_scan import run_scan
    return run_scan(row, data, [rule])


def canonical_parents(*, status='done', done_s=1200, child_changes=None, parent_changes=None):
    import copy
    from test_canonical_sources import C, card, wire, NOW
    from test_current_scan import S, detail, iso
    child = card(status='todo', updated_at=iso(NOW-7200), **(child_changes or {}))
    parent = card(id='t_parent', status=status, updated_at=iso(NOW-done_s),
                  completed_at=iso(NOW-done_s) if status in ('done','archived','cancelled') else None)
    parent.update(parent_changes or {})
    data = {'t_owned': detail(child, dependencies=['t_parent']), 't_parent': detail(parent)}
    before = copy.deepcopy((child, parent, data))
    with wire(copy.deepcopy([child, parent]), details=data) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda:NOW) as src:
            out = S.current_scan(source=src, now=NOW, rules=['BS-parent-done'])
        assert all(r[0] == 'GET' for r in requests)
    assert (child, parent, data) == before
    return out



@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def one(env, rule, card):
    hits = env.findings(rule=rule, card=card)
    assert len(hits) == 1, (rule, card, env.scan()['findings'], env.last_sources.errors)
    f = hits[0]
    assert f['fingerprint'] == f'{rule}:default/{card}'
    assert f['chat'] == F.CHAT or f['chat'] is None
    return f


def none(env, rule, card):
    hits = env.findings(rule=rule, card=card)
    assert hits == [], hits


# BS-ready-worker-free
def test_ready_card_unclaimed_while_a_slot_is_free():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_ready_card_unclaimed_while_a_slot_is_free', parameters={})


def test_ready_local_lane_uses_cores_30_minute_unrecorded_rule():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_ready_local_lane_uses_cores_30_minute_unrecorded_rule', parameters={})


def test_ready_card_not_flagged_when_recent():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card, NOW
    from test_current_scan import detail, iso
    from test_current_ready_chain import admission
    row = card(status='ready', updated_at=iso(NOW-120),
               admission_hold=admission('t_owned', NOW))
    out = current_wire_scan([row], {'t_owned':detail(row)},
                            ['BS-ready-worker-free'], now=NOW)
    assert out['findings'] == []
    assert out['coverage']['BS-ready-worker-free'] == 'partial'


def test_a_skip_recorded_in_the_episode_explains_the_wait_however_old():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_a_skip_recorded_in_the_episode_explains_the_wait_however_old', parameters={})


def test_pool_could_run_is_its_own_variant_with_a_replace_card():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_pool_could_run_is_its_own_variant_with_a_replace_card', parameters={})


def test_ready_card_not_flagged_when_every_slot_is_busy():
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_canonical_sources import card
    from test_current_scan import NOW, detail, iso
    row=card(status='ready',updated_at=iso(NOW-7200),admission_hold={'code':'at_capacity'})
    out=current_wire_scan([row],{row['id']:detail(row)},['BS-ready-worker-free'],now=NOW)
    assert not out['findings'] and out['refusals'][row['id']]
    assert out['_progress_snapshots']=={}
    unavailable_live_contract('BS-ready-worker-free:eligibility',
        original_case='test_ready_card_not_flagged_when_every_slot_is_busy')


def test_ready_card_holding_a_leftover_claim():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_ready_card_holding_a_leftover_claim', parameters={})


# BS-overdue-wake
def test_clock_wake_past_due():
    from test_current_scan import clock
    row, data = clock()
    f, = canonical(row, data, 'BS-overdue-wake')['findings']
    assert f['variant'] == 'clock_overdue' and f['evidence']['overdue_s'] >= 3600
    # CP observations cannot replace the removed same-episode atomic unblock.
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []


def test_clock_wake_only_slightly_late_is_fine():
    from test_current_scan import clock, iso, NOW
    row, data = clock()
    deadline = iso(NOW-600)
    row['waits'][0]['wake_deadline_at'] = deadline
    row['metadata']['scheduled_until'] = deadline
    data['events'][0]['payload']['wake_deadline_at'] = deadline
    out = canonical(row, data, 'BS-overdue-wake')
    assert not out['findings'] and not out['error_count']


@pytest.mark.parametrize('factory', [F.overdue_clock, F.overdue_probe, F.scheduled_no_wake])
def test_reserved_final_run_is_not_an_overdue_wake(factory):
    from sr_helpers import current_wire_scan, assert_manual_nudge_refused, load, PLUGIN
    from test_current_scan import clock, NOW, iso
    from test_current_producer_wait import producer
    # The exact parameter paths remain, but the old reservation suppression
    # is retired, not restored via an invented _reserved_for compatibility API.
    probe = factory is F.overdue_probe
    row, data = producer() if probe else clock()
    rule = 'BS-long-wait' if probe else 'BS-overdue-wake'
    data['events'].append({'id':21,'kind':'terminal_run_reserved',
        'payload':{'park_event_id':20},'created_at':iso(NOW-4000)})
    if factory is F.scheduled_no_wake:
        row['waits'] = []
        data['events'] = data['events'][1:]
        out = current_wire_scan([row], {row['id']:data}, [rule], now=NOW)
        assert out['findings'] == [] and out['error_count']
        assert out['coverage'][rule] == 'unavailable'
    else:
        out = current_wire_scan([row], {row['id']:data}, [rule], now=NOW)
        finding, = out['findings']
        assert finding['fix']['commands'] == []
        assert 'terminal_run_reserved' not in finding['evidence']
        assert finding['variant'] == ('producer_backstop_overdue' if probe else 'clock_overdue')
        if probe: assert finding['evidence']['producer_state'] == 'unobserved'
        assert_manual_nudge_refused(load('_sr_reserved_manual',PLUGIN/'nudge.py'),finding)
    # No assertion here equates the removed local shell-reservation producer
    # with typed pacing or current external-condition completion.


def test_reservation_on_older_park_does_not_hide_a_genuinely_overdue_clock():
    from test_current_scan import clock, iso, NOW
    row, data = clock()
    # The private reservation producer is gone. A retained reference to an old
    # episode cannot suppress a different, fully qualified current clock.
    data['events'].insert(0, {'id': 19, 'kind': 'terminal_run_reserved',
        'payload': {'park_event_id': 18}, 'created_at': iso(NOW-7300)})
    f, = canonical(row, data, 'BS-overdue-wake')['findings']
    assert f['variant'] == 'clock_overdue'
    assert f['evidence']['wait_id'] == row['waits'][0]['id']
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
    # The pure-clock exclusion must reject contradictory full-row evidence,
    # rather than lending a satisfied row to an overdue-wake observation.
    import copy
    from sr_helpers import current_wire_scan
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = first['id']
    rules = ['BS-overdue-wake','BS-long-wait']
    baseline = current_wire_scan([first,row], {'t_first':first_data,'t_owned':data}, rules, now=NOW)
    assert len(baseline['findings']) == 2
    for field in ('satisfied_at','satisfied_by','satisfied_reason'):
        changed_row, changed_data = copy.deepcopy((row,data))
        changed_row['waits'][0][field] = iso(NOW-100) if field=='satisfied_at' else 'untrusted-satisfaction'
        out = current_wire_scan([first,changed_row],
            {'t_first':first_data,'t_owned':changed_data}, rules, now=NOW)
        assert out['findings'] == [], (field,out)
        assert out['error_count'] and all(out['coverage'][r]=='unavailable' for r in rules)


def test_scheduled_with_no_wake_published():
    # Missing typed wake evidence is unavailable, not proof that the current
    # dispatcher omitted publication. Keep an independent real overdue control.
    from test_current_scan import clock, NOW
    from sr_helpers import current_wire_scan
    row, data = clock()
    positive = current_wire_scan([row], {row['id']:data}, ['BS-overdue-wake'], now=NOW)
    f, = positive['findings']
    assert f['variant'] == 'clock_overdue' and f['fix']['commands'] == []
    row['waits'] = []
    data['events'] = []
    out = current_wire_scan([row], {row['id']:data}, ['BS-overdue-wake'], now=NOW)
    assert out['findings'] == [] and out['error_count']
    assert out['coverage']['BS-overdue-wake'] == 'unavailable'


def test_scheduled_with_no_wake_just_parked_is_fine():
    from sr_helpers import current_wire_scan
    from test_current_scan import clock, NOW, iso
    row, data = clock()
    at = iso(NOW-300)
    row['waits'][0]['created_at'] = row['updated_at'] = at
    data['events'][0]['created_at'] = at
    # No deadline is unavailable evidence, not a healthy no-wake promise.
    row['waits'][0]['wake_deadline_at'] = None
    row['metadata'].pop('scheduled_until')
    data['events'][0]['payload']['wake_deadline_at'] = None
    out = current_wire_scan([row],{row['id']:data},['BS-overdue-wake'],now=NOW)
    assert out['findings'] == [] and out['refusals'][row['id']]
    assert out['_progress_snapshots'] == {}


def test_wake_probe_past_its_next_run():
    from sr_helpers import current_wire_scan
    from test_current_scan import NOW
    row, data = current_named_probe()
    out = current_wire_scan([row], {'t_owned':data},
                            ['BS-overdue-wake','BS-long-wait'], now=NOW)
    f, = out['findings']
    assert f['id'] == 'BS-long-wait' and f['variant'] == 'producer_backstop_overdue'
    assert f['evidence']['wait_kind'] == 'named_probe'
    assert f['evidence']['producer_state'] == 'unobserved'
    # The live named-probe producer is not retired. Its CP deadline only
    # supports investigation, not the old shell-command/automatic-unblock fix.
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
    assert out['coverage']['BS-long-wait'] == 'partial'
    assert not out['refusals']
    import copy
    for guard in ('hold','budget','breaker','dependency','decision','lease','stop','target'):
        changed, history = copy.deepcopy((row,data))
        if guard=='hold': changed['holds']=[{'kind':'human_decision','clear_authority':'human'}]
        if guard=='budget': changed['budget']['exceeded']=True
        if guard=='breaker': changed['circuit_breaker']['tripped']=True
        if guard=='dependency': changed['unmet_dependencies']=1
        if guard=='decision': changed['blocking_question']='requires approval'
        if guard=='lease': changed['current_run_id']='new-running'
        if guard=='stop': changed['metadata']['no_followup']=True
        if guard=='target': history['events'][0]['payload']['probe_name']='foreign-probe'
        denied = current_wire_scan([changed], {'t_owned':history},
                                  ['BS-overdue-wake','BS-long-wait'], now=NOW)
        assert denied['findings']==[] and (denied['refusals'] or denied['error_count']), guard
        assert denied['_progress_snapshots']=={}


def test_wake_probe_on_time_is_fine():
    from sr_helpers import current_wire_scan
    from test_current_scan import NOW
    row, data = current_named_probe(due_s=-300)
    out = current_wire_scan([row], {'t_owned':data},
                            ['BS-overdue-wake','BS-long-wait'], now=NOW)
    assert out['findings'] == [] and not out['refusals']
    assert out['coverage']['BS-long-wait'] == 'partial'
    assert out['coverage']['BS-overdue-wake'] == 'supported'


def current_named_probe(*, due_s=3600):
    from test_current_producer_wait import producer
    from test_current_scan import NOW, iso
    row, data = producer('named_probe')
    wait, event = row['waits'][0], data['events'][0]
    wait.update(target='example-probe',probe_name='example-probe',
                wake_deadline_at=iso(NOW-due_s))
    row['metadata']['wait']['target'] = wait['target']
    row['metadata']['scheduled_until'] = wait['wake_deadline_at']
    event['payload'].update(probe_name=wait['probe_name'],
                            wake_deadline_at=wait['wake_deadline_at'])
    return row, data


# BS-unexplained-wait. Canonical CP normalizes NULL blocked kinds to human,
# so an untyped no-reason fixture cannot prove that its custody is agent-owned.
# Keep that missing raw distinction explicit, not a no_reason permission shim.
def test_untyped_reasonless_block_is_projected_human_not_unowned():
    from test_current_unexplained_wait import case, run_case
    out = run_case(*case(block_kind='human'))
    assert not out['findings'] and out['refusals']['t_owned'] == 'block_kind_owned_or_uninterpreted'
    assert out['coverage']['BS-unexplained-wait'] == 'partial' and out['error_count']


def test_orphan_dependency_without_reason_has_manual_diagnosis():
    from test_current_unexplained_wait import case, run_case
    f, = run_case(*case())['findings']
    assert f['variant'] == 'orphan_dependency' and f['fix']['commands'] == []


def test_no_reason_has_its_own_30_minute_threshold():
    from test_current_unexplained_wait import case, run_case
    from test_current_scan import S
    assert S.NO_REASON_S == 30 * 60
    assert not run_case(*case(age=20*60))['findings']
    assert run_case(*case(age=30*60))['findings']


def test_a_reason_given_as_error_is_a_reason():
    from test_current_unexplained_wait import case, run_case
    assert not run_case(*case(last_error='explicit operational failure'))['findings']


def test_retained_local_wait_vocabulary_comes_from_core():
    # The retained local classifier still borrows core's vocabulary; it must
    # not be used to classify canonical card.* events or synthesize custody.
    from hermes_cli import kanban_wait_info as kwi
    from test_current_scan import S
    assert S._core_wait() == (kwi.PARK_EVENT_KINDS, kwi.AGENT_BLOCK_KINDS)
    assert not hasattr(S, 'AGENT_BLOCK_KINDS') and not hasattr(S, 'PARK_EVENTS')


@pytest.mark.parametrize('valid', [False, True])
def test_human_ask_validity_never_clears_current_structural_hold(valid):
    from test_current_unexplained_wait import case, run_case
    hold = {'id':'hold-ask', 'card_id':'t_owned', 'state':'active',
            'kind':'human_decision', 'clear_authority':'human', 'ask_id':'ask-1',
            'details': {'question':'approve?', 'choices':[{'id':'yes','label':'approve'}]} if valid else {}}
    out = run_case(*case(block_kind='human', holds=[hold]))
    assert not out['findings'] and out['refusals']['t_owned'] == 'held'


@pytest.mark.parametrize('age', [3600, 30*3600])
def test_agent_owned_block_age_never_overrides_current_structural_custody(age):
    from test_current_unexplained_wait import case, run_case
    hold = {'id':'hold-owner', 'card_id':'t_owned', 'state':'active',
            'kind':'shared_wall', 'clear_authority':'owning_session', 'details':{}}
    out = run_case(*case(age=age, block_kind='owning_session', holds=[hold]))
    assert not out['findings'] and out['refusals']['t_owned'] == 'held'


def test_new_triage_cannot_inherit_previous_schedule_age():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    row = card(status='triage', updated_at=iso(NOW-12*60))
    data = detail(row)
    for age in (0,3*3600):
        out = current_wire_scan([row], {row['id']:data}, ['BS-unexplained-wait'], now=NOW+age)
        assert out['findings'] == []
        assert out['_progress_snapshots'] == {}
    # The current projection is owned triage at both ages, not an orphan.
    # Historical abandoned-triage reason diagnosis remains recorded, not proved.


def test_retained_spend_hold_is_explained_and_never_needs_unblock():
    from sr_helpers import current_wire_scan, keyed_fix_case
    from test_current_scan import NOW
    rows, ds = keyed_fix_case()
    row = rows[0]
    row['budget']['exceeded'] = True
    row['metadata']['spend'] = {'approved':False}
    for status in ('triage','blocked'):
        row['status'] = status
        out = current_wire_scan([row], {'t_owned':ds['t_owned']}, ['BS-unexplained-wait'], now=NOW)
        assert out['findings'] == []
        if status == 'blocked': assert out['refusals']['t_owned'] == 'budget'
    assert row['budget']['exceeded'] and row['metadata']['spend']['approved'] is False


def test_long_live_run_time_is_not_wait_time():
    from test_current_unexplained_wait import case, run_case
    from test_current_scan import iso
    from test_canonical_sources import NOW
    row, data = case(age=26*3600)
    data['runs'] = [{'id':'run-ended', 'worker_id':'worker', 'status':'released',
                     'started_at':iso(NOW-5*3600), 'ended_at':iso(NOW-300),
                     'last_heartbeat_at':iso(NOW-400), 'lease_expires_at':iso(NOW-250)}]
    assert not run_case(row, data)['findings']


def test_stale_display_age_is_fenced_by_latest_admission():
    from test_current_unexplained_wait import case, run_case
    from test_current_scan import iso
    from test_canonical_sources import NOW
    row, data = case(age=26*3600)
    data['runs'] = [{'id':'run-ended', 'worker_id':'worker', 'status':'released',
                     'started_at':iso(NOW-12*60), 'ended_at':iso(NOW-11*60),
                     'last_heartbeat_at':iso(NOW-700), 'lease_expires_at':iso(NOW-600)}]
    assert not run_case(row, data)['findings']


# BS-parent-done
def test_todo_whose_parents_finished():
    out = canonical_parents()
    f, = out['findings']
    assert f['variant'] == 'all_terminal' and f['fix']['kind'] == 'card'
    assert f['fix']['commands'] == [] and not out['error_count']


def test_a_cancelled_parent_satisfies_current_cp_promotion():
    # CP leases.auto_unblock_dependents explicitly includes cancelled, unlike the
    # removed SQLite scheduler; do not pin the wrong backend's terminal set.
    out = canonical_parents(status='cancelled')
    f, = out['findings']
    assert f['variant'] == 'all_terminal' and f['fix']['commands'] == []


def test_unexplained_containment_hold_never_requests_generic_unblock():
    from test_current_unexplained_wait import case, run_case
    out = run_case(*case(age=30*3600, holds=[{
        'id':'hold-containment','card_id':'t_owned','state':'active',
        'kind':'shared_wall','clear_authority':'owning_session',
        'details':{'scope':'independent prerequisite'}}]))
    assert not out['findings'] and out['refusals']['t_owned'] == 'held'


@pytest.mark.parametrize('guard', [
    {'circuit_breaker': {'tripped': True}},
    {'holds': [{'kind': 'shared_wall', 'clear_authority': 'owning_session'}]},
    {'budget': {'exceeded': True}}, {'admission_hold': {'reason':'quota'}},
])
def test_core_deliberate_holds_are_not_findings(guard):
    out = canonical_parents(child_changes=guard)
    assert not out['findings'] and out['refusals']


@pytest.mark.parametrize('status', ['done', 'archived'])
@pytest.mark.parametrize('cause', ['scope_stopped', 'safety_refusal'])
def test_terminal_but_restricted_parent_does_not_authorize_promotion(status, cause):
    # Canonical typed hold, not a removed spend-helper event reconstruction.
    out = canonical_parents(status=status, parent_changes={'holds': [
        {'kind':'human_decision', 'clear_authority':'human', 'details':{'cause':cause}}]})
    assert not out['findings'] and out['refusals']['t_owned'] == 'dependency_guarded'


def test_worker_copies_are_skipped_by_every_rule():
    import copy
    from test_canonical_sources import C, card, wire, NOW
    from test_current_scan import S, clock, running, detail
    from test_current_unexplained_wait import case
    clock_row, clock_data = clock()
    run_row, run_data = running()
    block_row, block_data = case()
    todo = card(status='todo')
    rows, ds = [], {}
    for i, (row, data) in enumerate(((clock_row,clock_data), (run_row,run_data),
                                    (block_row,block_data), (todo,detail(todo)))):
        row['id'] = 't_copy_' + str(i)
        row['owning_session_id'] = 'foreign-worker-owner'
        for w in row['waits']: w['card_id'] = row['id']
        rows.append(row); ds[row['id']] = data
    # Current CP has no replicated-board foreign_ids mechanism. Exact owner
    # scope replaces it; no foreign detail GET may be attempted for ANY rule.
    with wire(copy.deepcopy(rows), details=copy.deepcopy(ds)) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda:NOW) as src:
            out = S.current_scan(source=src, rules=S.RULES, now=NOW)
        assert out['findings'] == [] and out['cards'] == 0
        assert [r[1] for r in requests] == ['/v1/cards']
        assert all(r[0] == 'GET' and r[3] == 'Bearer fixture-token' for r in requests)


def test_todo_whose_parent_just_finished_is_fine():
    out = canonical_parents(done_s=120)
    assert not out['findings'] and not out['error_count']


def test_todo_with_an_open_parent_is_fine():
    out = canonical_parents(status='running', child_changes={'unmet_dependencies':1})
    assert not out['findings'] and out['refusals']['t_owned'] == 'dependency'


def test_park_awaiting_a_finished_card():
    from test_current_card_wait import case, run_case
    rows, ds = case()
    f, = run_case(rows, ds)['findings']
    assert f['variant'] == 'awaited_done' and f['evidence']['awaited'] == 't_target'
    assert f['evidence']['wait_id'] == 'wait-exact' and not f['fix']['commands']


def test_park_awaiting_a_card_that_just_finished_is_fine():
    from test_current_card_wait import case, run_case
    rows, ds = case(done_s=60)
    out = run_case(rows, ds)
    assert not out['findings'] and not out['error_count']


# BS-stuck-run
def test_running_with_no_event_for_an_hour():
    from test_current_scan import running, iso, NOW
    row, data = running()
    row['lease_expires_at'] = data['runs'][0]['lease_expires_at'] = iso(NOW+3600)
    row['last_heartbeat_at'] = data['runs'][0]['last_heartbeat_at'] = iso(NOW-4000)
    f, = canonical(row, data, 'BS-stuck-run')['findings']
    assert f['variant'] == 'quiet' and f['fix']['kind'] == 'card'
    assert f['fix']['commands'] == []


def test_running_whose_lease_expired():
    from test_current_scan import running
    row, data = running()
    f, = canonical(row, data, 'BS-stuck-run')['findings']
    assert f['variant'] == 'lease_expired' and f['evidence']['worker_id'] == 'worker'
    assert f['evidence']['run_id'] == 'r1' and f['fix']['commands'] == []


def test_running_with_no_claim_lease_or_run():
    from test_current_scan import running, NOW
    from sr_helpers import current_wire_scan
    row, data = running()
    positive = current_wire_scan([row], {row['id']:data}, ['BS-stuck-run'], now=NOW)
    f, = positive['findings']
    assert f['variant'] == 'lease_expired' and f['fix']['commands'] == []
    row.update(current_run_id=None, lease_owner=None, lease_expires_at=None)
    data['runs'] = []
    out = current_wire_scan([row], {row['id']:data}, ['BS-stuck-run'], now=NOW)
    # A missing run cannot attest reclaimability. The old no_claim positive
    # becomes an explicit unavailable observation, not a healthy empty result.
    assert out['findings'] == [] and out['refusals'][row['id']] == 'current_run_unavailable'
    assert out['coverage']['BS-stuck-run'] == 'unavailable'


def test_running_whose_claim_expired():
    from test_current_scan import running, NOW, iso
    from sr_helpers import current_wire_scan
    row, data = running()
    out = current_wire_scan([row], {row['id']:data}, ['BS-stuck-run'], now=NOW)
    f, = out['findings']
    assert f['variant'] == 'lease_expired'
    assert f['evidence']['run_id'] == row['current_run_id']
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
    # Refuse even an expired claim if its separate run read disagrees.
    data['runs'][0]['lease_expires_at'] = iso(NOW-401)
    denied = current_wire_scan([row], {row['id']:data}, ['BS-stuck-run'], now=NOW)
    assert denied['findings'] == [] and denied['refusals'][row['id']] == 'lease_snapshot_changed'
    assert denied['error_count'] and denied['coverage']['BS-stuck-run'] == 'unavailable'
    # A valid first observation must not survive a later run-custody failure.
    from test_current_scan import clock
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = first['id']
    rules = ['BS-overdue-wake', 'BS-stuck-run']
    for broken in ('missing', 'worker', 'expiry', 'heartbeat'):
        candidate, candidate_data = running()
        if broken == 'missing':
            candidate.update(current_run_id=None, lease_owner=None, lease_expires_at=None)
            candidate_data['runs'] = []
        elif broken == 'worker':
            candidate_data['runs'][0]['worker_id'] = 'other-worker'
        elif broken == 'expiry':
            candidate_data['runs'][0]['lease_expires_at'] = iso(NOW-401)
        else:
            candidate['last_heartbeat_at'] = iso(NOW-(501 if broken=='heartbeat' else 500))
        for runtime_rule in ('BS-stuck-run','BS-no-progress'):
            selected = ['BS-overdue-wake',runtime_rule]
            failed = current_wire_scan([first,candidate],
                {first['id']:first_data,candidate['id']:candidate_data}, selected, now=NOW)
            assert failed['findings'] == [] and failed['error_count'], (broken,runtime_rule)
            assert all(failed['coverage'][rule] == 'unavailable' for rule in selected)
            assert failed['_progress_snapshots'] == {}


def test_running_and_heartbeating_is_fine():
    from test_current_scan import running, iso, NOW
    row, data = running()
    row['last_heartbeat_at'] = data['runs'][0]['last_heartbeat_at'] = iso(NOW-30)
    row['lease_expires_at'] = data['runs'][0]['lease_expires_at'] = iso(NOW+3600)
    out = canonical(row, data, 'BS-stuck-run')
    assert not out['findings'] and not out['error_count']


# BS-review-no-reviewer
def test_review_with_no_review_run():
    from test_canonical_sources import card
    from test_current_scan import detail, iso, NOW
    row = card(status='review', updated_at=iso(NOW-7200))
    ev = {'id':1,'kind':'card.review_requested','payload':{},'created_at':row['updated_at']}
    out = canonical(row, detail(row, events=[ev]), 'BS-review-no-reviewer')
    f, = out['findings']
    assert f['variant'] == 'idle_manual_review' and f['evidence']['idle_s'] == 7200
    assert not f['fix']['commands']


def test_review_never_borrows_local_dispatch_policy_for_current_cp():
    from test_canonical_sources import card
    from test_current_scan import detail, iso, NOW
    row = card(status='review', updated_at=iso(NOW-7200))
    f, = canonical(row, detail(row), 'BS-review-no-reviewer')['findings']
    assert f['variant'] == 'idle_manual_review' and f['fix']['kind'] == 'card'
    assert f['fix']['commands'] == [], 'no local dispatch authority for a CP observation'


def test_review_with_a_review_running_is_fine():
    from test_current_scan import running
    row, data = running()
    row['status'] = 'review'
    out = canonical(row, data, 'BS-review-no-reviewer')
    assert not out['findings'] and out['refusals']['t_owned'] == 'execution_owned'


def test_review_just_requested_is_fine():
    from test_canonical_sources import card
    from test_current_scan import detail, iso, NOW
    row = card(status='review', updated_at=iso(NOW-600))
    out = canonical(row, detail(row), 'BS-review-no-reviewer')
    assert not out['findings'] and not out['error_count']


# BS-broken-chain
def test_waiting_on_a_card_no_board_has():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    rows = [card(id='t_left',status='blocked',block_kind='dependency',
                 unmet_dependencies=1,updated_at=iso(NOW-7200)),
            card(id='t_right',status='blocked',block_kind='dependency',
                 unmet_dependencies=1,updated_at=iso(NOW-7200))]
    ds = {'t_left':detail(rows[0],dependencies=['t_right']),
          't_right':detail(rows[1],dependencies=['t_left'])}
    positive = current_wire_scan(rows,ds,['BS-broken-chain'],now=NOW)
    assert positive['findings'] and all(f['variant']=='cycle' for f in positive['findings'])
    ds['t_left']['dependencies'] = ['t_00000000deadbeef']
    out = current_wire_scan(rows,ds,['BS-broken-chain'],now=NOW,
                            failures={'/v1/cards/t_00000000deadbeef':404})
    assert out['findings'] == []
    assert out['refusals'] or out['error_count']
    assert out['_progress_snapshots'] == {}


def test_parked_on_a_card_no_board_has():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    rows = [card(id='t_left',status='blocked',block_kind='dependency',
                 unmet_dependencies=1,updated_at=iso(NOW-7200)),
            card(id='t_right',status='blocked',block_kind='dependency',
                 unmet_dependencies=1,updated_at=iso(NOW-7200))]
    ds = {'t_left':detail(rows[0],dependencies=['t_right']),
          't_right':detail(rows[1],dependencies=['t_left'])}
    positive = current_wire_scan(rows,ds,['BS-broken-chain'],now=NOW)
    assert positive['findings'] and all(f['variant']=='cycle' for f in positive['findings'])
    ds['t_left']['dependencies'] = ['t_00000000feedface']
    out = current_wire_scan(rows,ds,['BS-broken-chain'],now=NOW,
                            failures={'/v1/cards/t_00000000feedface':404})
    assert out['findings'] == []
    assert out['refusals'] or out['error_count']
    assert out['_progress_snapshots'] == {}


def test_dependency_cycle():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card, NOW
    from test_current_scan import detail
    # Current CP rejects creation of new cycles. Historical/migrated cycles
    # remain observable by direct IDs; this is a read replay, not a writer.
    a, b = 't_a', 't_b'
    rows = [card(id=a, status='blocked', block_kind='dependency', unmet_dependencies=1),
            card(id=b, status='blocked', block_kind='dependency', unmet_dependencies=1)]
    ds = {a:detail(rows[0], dependencies=[b]), b:detail(rows[1], dependencies=[a])}
    out = current_wire_scan(rows, ds, ['BS-broken-chain'], now=NOW)
    f, = [f for f in out['findings'] if f['card'] == a]
    assert f['variant'] == 'cycle' and set(f['evidence']['cycle']) == {a, b}
    assert f['fix']['commands'] == []


def test_waiting_on_a_real_parent_is_not_a_broken_chain():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    child = card(status='todo',unmet_dependencies=1,updated_at=iso(NOW-7200))
    parent = card(id='t_parent',status='ready',updated_at=iso(NOW-7200))
    out = current_wire_scan([child,parent], {'t_owned':detail(child,dependencies=['t_parent']),
        't_parent':detail(parent)}, ['BS-broken-chain'], now=NOW)
    assert out['findings'] == []


# BS-notice-undelivered
def test_notice_whose_closeout_failed_for_good():
    # #814 permanently deleted this producer, not the surviving Inbox.
    from sr_helpers import retired_closeout_contract
    retired_closeout_contract('BS-notice-undelivered:chat-closeout')


def test_notice_never_claimed_for_hours():
    # #814 permanently deleted this producer, not the surviving Inbox.
    from sr_helpers import retired_closeout_contract
    retired_closeout_contract('BS-notice-undelivered:chat-closeout')


def test_notice_in_the_retry_policy_or_answered_is_fine():
    from sr_helpers import retired_closeout_contract
    retired_closeout_contract('BS-notice-undelivered:chat-closeout')


def test_notice_about_a_card_blocked_on_a_person_is_left_alone():
    from sr_helpers import retired_closeout_contract
    retired_closeout_contract('BS-notice-undelivered:chat-closeout')


def test_subscription_with_an_undelivered_event(tmp_path, monkeypatch):
    from hermes_cli import kanban_db_notify as notify
    from sr_helpers import unavailable_live_contract
    # Exercise the surviving REAL local producer, not a fabricated CP envelope.
    # This is a producer/reference audit only; no production SQLite fallback.
    env = Env(tmp_path, monkeypatch)
    try:
        tid = F.blocked_agent_owned(env.conn, env.now, waited_s=600)
        F.session(env.state, 'C10', 'x')
        env.state.commit()
        F.age_all_events(env.conn, tid, env.now-7200)
        notify.add_notify_sub(env.conn, task_id=tid, platform='tui', chat_id='C10')
        notify.advance_notify_cursor(env.conn, task_id=tid, platform='tui', chat_id='C10', new_cursor=0)
        src = env.sources()
        try:
            before = env.conn.total_changes
            hits = env.scan_mod.subscription_findings(src, lambda sid: sid == 'C10')
            assert [(h.card,h.chat,h.variant) for h in hits] == [(tid,'C10','subscription_lag')]
            assert env.conn.total_changes == before and not src.errors
        finally:
            src.readers.release()
        _, new, events = notify.claim_unseen_events_for_sub(
            env.conn, task_id=tid, platform='tui', chat_id='C10')
        assert new > 0 and events
        src = env.sources()
        try:
            assert env.scan_mod.subscription_findings(src, lambda sid: sid == 'C10') == []
            assert not src.errors
        finally:
            src.readers.release()
    finally:
        env.conn.close()
        env.state.close()
    # Cursor claim is not delivery. CP-only canonical routing is still missing
    # qualified subscription/recipient acquisition, and must say unavailable.
    unavailable_live_contract('BS-notice-undelivered',
        original_case='test_subscription_with_an_undelivered_event')


# the chain: a card a linked card waits on is judged too
def test_a_chain_card_of_another_chat_is_judged_through_the_linked_card():
    # A dependency is not owner-discovery authority. Explicitly authorized
    # cross-chat reads preserve the parent's true chat; removing authorization
    # is unavailable, never a synthetic owner inherited from the child.
    from test_canonical_sources import card, NOW
    from test_current_scan import clock, detail, iso
    from sr_helpers import current_wire_scan
    parent, parent_data = clock()
    parent.update(id='t_parent', owning_session_id='other-owned')
    parent['waits'][0]['card_id'] = parent['id']
    child = card(status='todo', updated_at=iso(NOW-7200))
    data = {parent['id']:parent_data, child['id']:detail(child, dependencies=[parent['id']])}
    rules = ['BS-overdue-wake','BS-parent-done']
    authorized = current_wire_scan([child,parent], data, rules, now=NOW, owners=('owned','other-owned'))
    f, = authorized['findings']
    assert f['id'] == 'BS-overdue-wake' and f['card'] == parent['id']
    assert f['chat'] == 'other-owned' and f['fix']['commands'] == []
    for owner in ('other-owned', None):
        parent['owning_session_id'] = owner
        unavailable = current_wire_scan([child,parent], data, rules, now=NOW)
        assert unavailable['findings'] == [] and unavailable['error_count']
        assert all(unavailable['coverage'][r] == 'unavailable' for r in rules)


def test_a_healthy_board_has_no_findings():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card, NOW
    from test_current_scan import S, detail, iso
    running = card(id='t_running', status='running', current_run_id='live',
        lease_owner='worker', lease_expires_at=iso(NOW+3600),
        last_heartbeat_at=iso(NOW-30), updated_at=iso(NOW-30))
    parent = card(id='t_parent', status='running', current_run_id='parent-live',
        lease_owner='worker', lease_expires_at=iso(NOW+3600),
        last_heartbeat_at=iso(NOW-30), updated_at=iso(NOW-30))
    child = card(id='t_child', status='todo', unmet_dependencies=1)
    held = card(id='t_held', status='blocked', block_kind='human', holds=[
        {'id':'human-hold', 'kind':'human_decision', 'clear_authority':'human'}])
    rows = [running, parent, child, held]
    ds = {r['id']:detail(r) for r in rows}
    ds['t_running']['runs'] = [{'id':'live','worker_id':'worker','status':'running',
        'started_at':iso(NOW-300),'ended_at':None,'last_heartbeat_at':iso(NOW-30),
        'lease_expires_at':iso(NOW+3600)}]
    ds['t_parent']['runs'] = [{**ds['t_running']['runs'][0], 'id':'parent-live'}]
    ds['t_child']['dependencies'] = ['t_parent']
    out = current_wire_scan(rows, ds, S.RULES, now=NOW)
    assert out['findings'] == [], out
    assert out['chats'] >= 1 and out['cards'] >= 3
    # No findings is not blanket healthy semantics: unwired readers stay visible.
    assert out['error_count'] and out['coverage']['BS-no-progress'] == 'partial'
    assert out['refusals']['t_held'].startswith('held')


# BS-ready-worker-free, worker pool lane: free slots on a fitting machine, shared fairly among the waiters
def test_machine_lane_free_slots_are_alloted_to_the_longest_waiters():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_machine_lane_free_slots_are_alloted_to_the_longest_waiters', parameters={})


# the repair session never repairs itself
def test_the_repair_chat_and_its_own_cards_are_never_judged():
    from sr_helpers import keyed_fix_case, current_wire_scan, unavailable_live_contract
    from test_current_scan import NOW
    rows, ds = keyed_fix_case()
    out = current_wire_scan(rows,ds,['BS-unexplained-wait'],now=NOW)
    finding, = out['findings']
    assert finding['card'] == 't_owned' and finding['fix']['open_fix_card'] == 't_fix'
    assert finding['evidence']['open_fix_card']['scope'] == 'same-owner keyed observation only' and finding['fix']['commands'] == []
    assert not any(f['card']=='t_fix' for f in out['findings'])
    # Title-based cross-session discovery is not present in the qualified CP
    # owner scope. Do not reconstruct a session from a saved closeout notice.
    unavailable_live_contract('BS-fix-tracking:legacy-receipt',
        original_case='test_the_repair_chat_and_its_own_cards_are_never_judged')


def test_chat_json_names_the_repair_chat_too():
    from sr_helpers import retired_closeout_contract
    retired_closeout_contract('BS-notice-undelivered:chat-closeout')


def test_no_fix_kind_human_is_emitted():
    from sr_helpers import current_wire_scan
    from test_current_scan import clock, NOW
    from test_current_producer_wait import producer
    from test_current_unexplained_wait import case as orphan_case
    for factory, rule in ((clock,'BS-overdue-wake'), (producer,'BS-long-wait'),
                          (orphan_case,'BS-unexplained-wait')):
        row, data = factory()
        out = current_wire_scan([row],{row['id']:data},[rule],now=NOW)
        assert out['findings'], 'positive control, not empty success'
        assert {f['fix']['kind'] for f in out['findings']} == {'card'}
        assert all(f['fix']['commands'] == [] for f in out['findings'])


def test_chats_over_the_cap_are_counted_and_logged():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card, NOW
    from test_current_scan import clock, detail
    first, first_data = clock()
    rows = [first, card(id='t_second', owning_session_id='second', status='todo'),
            card(id='t_third', owning_session_id='third', status='todo')]
    ds = {'t_owned':first_data, **{r['id']:detail(r) for r in rows[1:]}}
    # MAX_CHATS belonged to legacy local chat discovery. The current scope
    # counts every owner verification and refuses the WHOLE acquisition at cap;
    # it cannot publish the first owner's otherwise positive clock finding.
    positive = current_wire_scan(rows, ds, ['BS-overdue-wake'], now=NOW,
                                 owners=('owned','second','third'))
    assert len(positive['findings']) == 1
    import copy
    from test_canonical_sources import C, wire
    from test_current_scan import S
    checks = []
    def verify(owner):
        checks.append(owner)
        return owner in {'owned','second','third'}
    with wire(copy.deepcopy(rows), details=copy.deepcopy(ds)) as (client, requests):
        with C.CanonicalSources(client=client, owner_verifier=verify,
                                clock=lambda:NOW, owner_check_budget=2) as src:
            out = S.current_scan(source=src, rules=['BS-overdue-wake'], now=NOW)
        assert checks == ['owned', 'owned'] and len(requests) == 1
    assert out['findings'] == [] and out['error_count']
    assert any('budget exhausted' in e['error'] for e in out['errors'])
    assert out['coverage']['BS-overdue-wake'] == 'unavailable'
    assert out['truncated_chats'] == 0, 'never mislabel a refused inventory as qualified truncation'


# an open fix card from an earlier run (any day) is named, so the next day comments instead of filing again
def test_a_finding_with_an_open_fix_card_names_it_second_day_no_duplicate():
    from sr_helpers import keyed_fix_case, current_wire_scan
    from test_current_scan import NOW
    rows, ds = keyed_fix_case()
    out = current_wire_scan(rows, ds, ['BS-unexplained-wait'], now=NOW)
    f, = out['findings']
    assert f['fix']['open_fix_card'] == 't_fix'
    assert f['evidence']['open_fix_card']['status'] == 'ready'
    assert f['evidence']['open_fix_card']['source'] == 'canonical_cp'
    assert f['fix']['commands'] == []
    assert not any(f['card']=='t_fix' for f in out['findings'])
    rows, ds = keyed_fix_case(status='done')
    out = current_wire_scan(rows, ds, ['BS-unexplained-wait'], now=NOW)
    f, = out['findings']
    assert 'open_fix_card' not in f['fix']


def test_open_fix_card_lookup_is_a_prefix_not_like():
    from sr_helpers import keyed_fix_case, current_wire_scan
    from test_current_scan import NOW
    for key in ('session-repair:BS-unexplained-wait:default/tXowned:20261120',
                'session-repair:BS-unexplained-wait:default/t_owned_extra:20261120'):
        rows, ds = keyed_fix_case(key=key)
        out = current_wire_scan(rows, ds, ['BS-unexplained-wait'], now=NOW)
        f, = [f for f in out['findings'] if f['card']=='t_owned']
        assert 'open_fix_card' not in f['fix']


def test_cards_tracked_from_the_ledger_and_the_self_work_intake_are_ours():
    from sr_helpers import unavailable_live_contract, keyed_fix_case, current_wire_scan
    from test_current_scan import NOW
    unavailable_live_contract('BS-fix-tracking:legacy-receipt', original_case='test_cards_tracked_from_the_ledger_and_the_self_work_intake_are_ours')
    rows, ds = keyed_fix_case()
    out = current_wire_scan(rows,ds,['BS-unexplained-wait'],now=NOW)
    finding, = out['findings']
    assert finding['card'] == 't_owned' and finding['evidence']['open_fix_card']['scope'] == 'same-owner keyed observation only'
    assert finding['fix']['open_fix_card'] == 't_fix'
    assert all(f['card'] != 't_fix' for f in out['findings'])
    assert finding['fix']['commands'] == []


def test_agent_owned_stall_chat_closeout_already_woke_is_skipped():
    # #814 permanently deleted this producer, not the surviving Inbox.
    from sr_helpers import retired_closeout_contract
    retired_closeout_contract('BS-unexplained-wait:chat-closeout-wake')


def ledger(env, *rows):
    (env.home / 'session-repair').mkdir(exist_ok=True)
    (env.home / 'session-repair' / 'ledger-live.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))


def test_a_card_the_turn_only_commented_on_or_fixed_stays_judged():
    from sr_helpers import keyed_fix_case, current_wire_scan
    from test_current_scan import NOW, iso
    rows, ds = keyed_fix_case(key='not-a-repair-key')
    rows = rows[:1]
    for label in ('commented','fixed','moved_on'):
        ds['t_owned']['comments'] = [{'id':1,'author':'repair','author_kind':'agent',
            'body':label,'created_at':iso(NOW-3600)}]
        out = current_wire_scan(rows, {'t_owned':ds['t_owned']}, ['BS-unexplained-wait'], now=NOW)
        f, = out['findings']
        assert f['card'] == 't_owned' and 'open_fix_card' not in f['fix']


def test_open_fix_card_found_through_the_ledger_and_the_intake():
    from sr_helpers import unavailable_live_contract, keyed_fix_case, current_wire_scan
    from test_current_scan import NOW
    unavailable_live_contract('BS-fix-tracking:legacy-receipt',
        original_case='test_open_fix_card_found_through_the_ledger_and_the_intake')
    # Current keyed producer is independently live and must not be retired.
    rows, ds = keyed_fix_case()
    out = current_wire_scan(rows, ds, ['BS-unexplained-wait'], now=NOW)
    f, = out['findings']
    assert f['fix']['open_fix_card'] == 't_fix'
    assert f['fix']['commands'] == []


def owner_wake(env, monkeypatch, card, premise, claimed_at, result):
    import sqlite3
    db = env.home / 'owner-wake.db'
    c = sqlite3.connect(db)
    c.execute('CREATE TABLE IF NOT EXISTS fired (card_key TEXT NOT NULL, premise TEXT NOT NULL, session_id TEXT NOT NULL,'
              ' claimed_at REAL NOT NULL, result TEXT, route TEXT, supervisor_task TEXT, PRIMARY KEY (card_key, premise))')
    c.execute('DELETE FROM fired')
    c.execute('INSERT INTO fired VALUES (?, ?, ?, ?, ?, NULL, NULL)', (f'default/{card}', premise, F.CHAT, claimed_at, result))
    c.commit()
    monkeypatch.setenv('CHAT_CLOSEOUT_OWNER_WAKE_DB', str(db))


def test_only_started_routed_or_live_claims_count_as_chat_closeout_handling():
    # #814 permanently deleted this producer, not the surviving Inbox.
    from sr_helpers import retired_closeout_contract
    retired_closeout_contract('BS-unexplained-wait:chat-closeout-wake')


def test_machine_lane_skip_recorded_in_the_episode_explains_the_wait():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_machine_lane_skip_recorded_in_the_episode_explains_the_wait', parameters={})


def test_a_timed_skip_whose_until_has_passed_no_longer_explains():
    # Pending live acquisition, NOT semantic/eligibility equivalence (ruling28768).
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-ready-worker-free:eligibility', original_case='test_a_timed_skip_whose_until_has_passed_no_longer_explains', parameters={})


def test_ledger_rows_that_are_not_objects_are_ignored():
    from sr_helpers import unavailable_live_contract, keyed_fix_case, current_wire_scan
    from test_current_scan import NOW
    unavailable_live_contract('BS-fix-tracking:legacy-receipt', original_case='test_ledger_rows_that_are_not_objects_are_ignored')
    rows, ds = keyed_fix_case()
    out = current_wire_scan(rows,ds,['BS-unexplained-wait'],now=NOW)
    finding, = out['findings']
    assert finding['card'] == 't_owned' and finding['evidence']['open_fix_card']['scope'] == 'same-owner keyed observation only'
    assert finding['fix']['open_fix_card'] == 't_fix'
    assert all(f['card'] != 't_fix' for f in out['findings'])
    assert finding['fix']['commands'] == []


# BS-long-wait: fixed acceptance boundary fixtures.
@pytest.mark.parametrize('event_kind', ['wake_check_alive', 'external_watch'])
@pytest.mark.parametrize('happened', [False, True])
def test_future_healthy_park_is_not_stuck_even_if_pr_is_merged(event_kind, happened):
    from sr_helpers import retained_producer_history_refusal, unavailable_live_contract
    from test_current_scan import NOW, iso
    payload = ({'wake_check':'python3 rollout_ready.py'} if event_kind=='wake_check_alive' else
               {'health':'ok','state':'external_running','observed_at':NOW-20,
                'next_due_at':NOW+880,'every':900,'consecutive_failures':0})
    retained_producer_history_refusal([
        {'id':21,'kind':event_kind,'payload':payload,'created_at':iso(NOW-20)}])
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_future_healthy_park_is_not_stuck_even_if_pr_is_merged',
        parameters=dict(event_kind=event_kind,happened=happened))


@pytest.mark.parametrize('condition', ['missing', 'stale', 'broken', 'wrong_command', 'old_episode', 'overdue'])
def test_long_wait_without_live_probe_still_nudged(condition):
    from sr_helpers import current_wire_scan, retained_producer_history_refusal, manual_nudge_target, assert_manual_nudge_refused
    from test_current_producer_wait import producer
    from test_current_scan import NOW, iso
    mod, finding = manual_nudge_target()
    assert_manual_nudge_refused(mod,finding)
    if condition == 'missing':
        row, data = producer()
        # Absence of a shell-health receipt cannot qualify the old opaque
        # command. A separate typed backstop positive above is not equivalence.
        row['waits'][0]['predicate'] = {'shell':'python3 rollout_ready.py'}
        out = current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
        assert out['findings'] == [] and out['error_count']
        assert out['coverage']['BS-long-wait'] == 'unavailable'
    elif condition == 'old_episode':
        row, data = producer()
        # Exact old receipt predates the new episode and cannot shelter it.
        data['events'].insert(0,{'id':10,'kind':'wake_check_alive',
            'payload':{'wake_check':'python3 rollout_ready.py'},'created_at':iso(NOW-50000)})
        out = current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
        current, = out['findings']
        assert current['variant'] == 'producer_backstop_overdue'
        assert current['evidence']['producer_state'] == 'unobserved'
        assert_manual_nudge_refused(mod,current)
    else:
        at = NOW-(30000 if condition=='stale' else 20)
        payload = {'wake_check':'python3 other.py' if condition=='wrong_command' else 'python3 rollout_ready.py'}
        events = [{'id':21,'kind':'wake_check_alive','payload':payload,'created_at':iso(at)}]
        if condition == 'broken':
            events.append({'id':22,'kind':'wake_check_broken','payload':{},'created_at':iso(NOW-10)})
        if condition == 'overdue':
            events.append({'id':22,'kind':'scheduled','payload':{
                'wake_at':NOW-1,'wake_check':'python3 rollout_ready.py'},'created_at':iso(NOW-40000)})
        retained_producer_history_refusal(events)
    # Original opaque-monitor health and automatic successful nudge remain
    # unobserved/unavailable; these are explicit retired mechanism controls.

@pytest.mark.parametrize('waited_s,expected', [(3000, 1), (1800, 0)])
def test_long_wait_ci_boundary(env, monkeypatch, waited_s, expected):
    monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {'state':'pending','happened':False})
    tid = F.long_wait(env.conn, env.now, waited_s=waited_s)
    fs = env.findings(rule='BS-long-wait', card=tid)
    assert len(fs) == expected
    if fs:
        assert fs[0]['fix']['kind'] == 'nudge'


@pytest.mark.parametrize('kind', ['ci', 'deploy', 'external'])
def test_long_wait_completed_green_at_five_minutes(kind):
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_long_wait_completed_green_at_five_minutes', parameters=dict(kind=kind))


@pytest.mark.parametrize('state', ['pending', 'readback_failed'])
@pytest.mark.parametrize('waited_s,expected', [(300, 0), (3000, 1)])
def test_deploy_wait_readback_age_fallback(state, waited_s, expected):
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_deploy_wait_readback_age_fallback', parameters=dict(state=state, waited_s=waited_s, expected=expected))


def test_long_wait_human_ask_and_running_never_nudged():
    from sr_helpers import current_wire_scan
    from test_current_producer_wait import producer
    from test_current_scan import NOW
    for guard in ('hold','running'):
        row, data = producer()
        baseline = current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
        assert baseline['findings']
        if guard == 'hold':
            row['holds'] = [{'kind':'human_decision','clear_authority':'human'}]
        else:
            row['status'] = 'running'
        out = current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
        assert out['findings'] == []
        if guard == 'hold': assert out['refusals'][row['id']] == 'held'
        assert out['_progress_snapshots'] == {}


@pytest.mark.parametrize('reason,waited_s,expected', [
    ('deploy rollout: waiting for worker update window', 3000, 'deploy'),
    ('CI run pending', 3000, 'ci'),
    ('waiting for vendor ticket', 3000, None),
    ('waiting for vendor ticket', 10900, 'external'),
    ('deploy rollout pending', 1800, None),
])
def test_long_wait_legacy_probe_with_backstop(env, monkeypatch, reason, waited_s, expected):
    monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {'state':'pending','happened':False})
    tid = F.legacy_probe_wait(env.conn, env.now, reason=reason, waited_s=waited_s)
    fs = env.findings(rule='BS-long-wait', card=tid)
    assert len(fs) == bool(expected)
    if expected:
        assert fs[0]['evidence']['kind'] == expected
        assert fs[0]['evidence']['waited_s'] == waited_s


def test_long_wait_legacy_deploy_wake_and_clock_exclusion():
    from sr_helpers import manual_nudge_target, assert_manual_nudge_refused, current_wire_scan
    from test_current_scan import clock, NOW
    mod, finding = manual_nudge_target()
    text = mod.message(finding, [])
    assert_manual_nudge_refused(mod, finding,
        receipt={'comment_id':12,'board':'default','card':finding['card']}, text=text)
    row, data = clock()
    out = current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)
    assert out['findings'] == [] and out['refusals'] == {}
    # This excludes a qualified pure clock, not an opaque shell predicate.
    assert out['coverage']['BS-long-wait'] == 'partial'


def test_long_wait_legacy_core_row_is_used_and_age_is_episode_fenced(env, monkeypatch):
    from hermes_cli import kanban_db as kb
    monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {'state':'pending','happened':False})
    tid = F.legacy_probe_wait(env.conn, env.now, reason='rollout pending')
    task = kb.get_task(env.conn, tid)
    row = {'wait':{'wait_state':'external_running','waiting_on':'deploy rollout PR42',
                   'waiting_since':env.now-20000}}
    card = env.scan_mod.Card(tid,'default',None,task,env.conn,row)
    f = env.scan_mod.rule_long_wait(card,env.sources()).to_dict()
    assert f['evidence']['kind']=='deploy' and f['evidence']['waited_s']==3000


def nudge_target(env, monkeypatch):
    from sr_helpers import PLUGIN, load
    from hermes_cli import kanban_db as kb
    mod = load('_sr_wake_patterns', PLUGIN/'nudge.py')
    monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {'state':'pending','happened':False})
    tid = F.long_wait(env.conn, env.now)
    f = one(env, 'BS-long-wait', tid)
    text = mod.message(f, []) + '\n[session-repair receipt test]'
    cid = kb.add_comment(env.conn, tid, 'session-repair', text)
    return mod, tid, f, text, {'comment_id':cid,'board':'default','card':tid}


def test_scheduled_nudge_wakes_owner_with_exact_idempotent_receipt():
    # The historical successful atomic/idempotent write is unavailable. A
    # manual diagnosis plus a receipt-shaped dict is explicitly NOT its port.
    from sr_helpers import manual_nudge_target, assert_manual_nudge_refused
    mod, finding = manual_nudge_target()
    text = mod.message(finding, [])
    rec = {'comment_id':12,'board':'default','card':finding['card']}
    first = assert_manual_nudge_refused(mod, finding, receipt=rec, text=text)
    second = assert_manual_nudge_refused(mod, finding, receipt=rec, text=text)
    assert first == second and 'event_id' not in second


@pytest.mark.parametrize('guard', ['human','running','clock','changed_park','new_comment','containment','spend','owner_event'])
def test_nudge_wake_transaction_refuses_changed_or_held_target(guard):
    import copy
    from sr_helpers import current_wire_scan, PLUGIN, load
    from test_current_producer_wait import producer
    from test_current_scan import clock, iso, NOW
    row, data = producer()
    original = current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)
    finding, = original['findings']
    assert finding['fix']['commands'] == []
    row, data = copy.deepcopy((row, data))
    if guard == 'human':
        row.update(status='blocked', block_kind='human',
                   holds=[{'kind':'human_decision','clear_authority':'human'}])
    elif guard == 'running':
        row.update(status='running', current_run_id='new-run', lease_owner='worker',
                   lease_expires_at=iso(NOW+300))
        data['runs'] = [{'id':'new-run','worker_id':'worker','status':'running',
            'started_at':iso(NOW-30),'last_heartbeat_at':iso(NOW-10),
            'lease_expires_at':row['lease_expires_at'],'ended_at':None}]
    elif guard == 'clock':
        row, data = clock()
    elif guard == 'changed_park':
        wait, event = row['waits'][0], data['events'][0]
        wait.update(id='replacement-episode', created_at=iso(NOW-30), wake_deadline_at=iso(NOW+300))
        event.update(created_at=wait['created_at'])
        event['payload'].update(wait_id=wait['id'], wake_deadline_at=wait['wake_deadline_at'])
        row['metadata']['scheduled_until'] = wait['wake_deadline_at']
    elif guard == 'new_comment':
        data['comments'] = [{'id':1,'author':'owner','author_kind':'agent',
            'body':'New instructions','created_at':iso(NOW-1)}]
    elif guard == 'containment':
        row['holds'] = [{'kind':'shared_wall','clear_authority':'owning_session'}]
    elif guard == 'spend':
        row['budget']['exceeded'] = True
    elif guard == 'owner_event':
        data['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(NOW-10)})
    data['card'] = row
    guarded = current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)
    assert not guarded['findings']

    # Contract replacement: canonical observations never obtained the removed
    # atomic wake permit. The old target guard matrix remains exercised above,
    # but GET+POST revalidation cannot recreate the historical transaction.
    class NoIO:
        def __getattr__(self, name):
            raise AssertionError('nudge attempted I/O: '+name)
    mod = load('_sr_current_nudge_guard', PLUGIN/'nudge.py')
    result = mod.wake_owner(NoIO(), NoIO(), finding, NoIO(), 'not a committed receipt')
    assert result == {'outcome':'wake_refused',
                      'reason':'canonical diagnostic has no atomic wake permit'}
    assert not {'event_id','comment_id','message_id','receipt'} & result.keys()


def test_nudge_transaction_rechecks_health_after_finding():
    from sr_helpers import manual_nudge_target, assert_manual_nudge_refused
    mod, finding = manual_nudge_target()
    # Adding the exact old post-observation healthy receipt cannot create a
    # transaction permit. No revalidation GET+POST replacement is attempted.
    finding['evidence']['saved_receipt'] = {
        'kind':'wake_check_alive', 'wake_check':'python3 rollout_ready.py'}
    assert_manual_nudge_refused(mod, finding, receipt={'comment_id':12})


def test_tick_recovers_committed_wake_without_candidates(tmp_path):
    # A historical acknowledgement cannot be fabricated from a current manual
    # finding. Keep frozen uncertain delivery intact, without legacy source I/O.
    from sr_helpers import manual_nudge_target, PLUGIN, load
    from test_current_scan import NOW
    mod, finding = manual_nudge_target()
    run = load('_sr_manual_recovery_run', PLUGIN/'run.py')
    class NoIO:
        def __getattr__(self, name):
            raise AssertionError('manual recovery crossed legacy source: '+name)
    sd = tmp_path/'session-repair'
    sd.mkdir()
    path = sd/'nudges-shadow.json'
    state = {'fps':{finding['fingerprint']:{'times':[], 'pending':{
        'at':NOW-10,'text':'frozen uncertain delivery','finding':finding}}},'sent':[NOW-10]}
    run._write_json(path,state)
    actions, escalations, mode = mod.process([],home=tmp_path,now=NOW,scan=NoIO(),runner=NoIO(),
        argv=[],read_json=run._read_json,write_json=run._write_json,append=run._append,run_mode='shadow')
    assert run._read_json(path,{}) == state
    assert escalations == []
    assert actions == [{'fingerprint':finding['fingerprint'],'outcome':'delivery_unknown',
                        'pending_at':NOW-10,'reason':'canonical diagnostic has no atomic wake permit',
                        'mode':'shadow'}]
    assert mode == 'shadow'


def test_probe_only_history_keeps_two_hour_cadence_and_escalation(tmp_path):
    from sr_helpers import manual_nudge_target, PLUGIN, load
    from test_current_scan import NOW
    mod, finding = manual_nudge_target()
    run = load('_sr_manual_cadence_run', PLUGIN/'run.py')
    class NoIO:
        def __getattr__(self, name):
            raise AssertionError('manual cadence crossed legacy source: '+name)
    sd = tmp_path/'session-repair'
    sd.mkdir()
    path = sd/'nudges-shadow.json'
    times = [NOW-21780,NOW-14520,NOW-7260]
    state = {'fps':{finding['fingerprint']:{'times':times}},'sent':times}
    run._write_json(path,state)
    # None of the exact old probe labels can convert an observation into a
    # send or escalation. Saved cooldown/receipt custody is retained.
    finding['evidence']['saved_probe_kinds'] = [
        'external_watch','wake_check_alive','wake_probe_unproven_notice']
    for offset in (0,18*60,7140,7260,14520,21780):
        actions, escalations, mode = mod.process([finding],home=tmp_path,now=NOW+offset,
            scan=NoIO(),runner=NoIO(),argv=[],read_json=run._read_json,
            write_json=run._write_json,append=run._append,run_mode='shadow')
        assert actions == [{'fingerprint':finding['fingerprint'],'outcome':'moved_on','mode':'shadow'}]
        assert mode == 'shadow'
        assert escalations == []
        saved = run._read_json(path,{})
        assert saved['fps'][finding['fingerprint']]['times'] == times
        assert saved['sent'] == times
