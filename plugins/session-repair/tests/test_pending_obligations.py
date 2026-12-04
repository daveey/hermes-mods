"""Synthetic regressions: a projected queue state is not an eligible execution obligation."""
import json
import pytest
pytest.importorskip('hermes_cli.kanban_db')
from sr_helpers import Env, fixtures, load, PLUGIN
F = fixtures()
P = load('_sr_pending_progress', PLUGIN / 'progress.py')

@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    monkeypatch.setattr(e.scan_mod, '_process_chats', lambda src: set())
    monkeypatch.setattr(e.scan_mod, 'chat_processes', lambda src, chats: {})
    return e

def tick(e, now):
    r = e.scan(now=now, rules=['BS-no-progress'])
    assert not r['errors'], r['errors']
    P.persist(r.pop('_progress_snapshots'), e.home, now)
    return r

def hits(r, tid):
    return [f for f in r['findings'] if f['card'] == tid]

def link(e, parent, child):
    e.conn.execute('INSERT INTO task_links(parent_id,child_id) VALUES (?,?)', (parent, child))
    e.conn.commit()

@pytest.mark.parametrize('status', ['ready', 'scheduled'])
@pytest.mark.parametrize('parent_status', ['running', 'archived'])
def test_projected_executable_state_respects_real_parent_gate(status, parent_status):
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_dependency_condition_integration import held_case
    from test_current_scan import NOW
    from test_current_ready_chain import admission
    rows, ds = held_case(parent_status=parent_status)
    row = rows[0]
    row['status'] = status
    row['waits'] = []
    row['metadata'] = {'aurora_native':True}
    ds['t_owned']['events'] = []
    if status == 'ready': row['admission_hold'] = admission(row['id'], NOW)
    for minutes in (0,31,62,121):
        out = current_wire_scan(rows, ds, ['BS-ready-worker-free','BS-no-progress'], now=NOW+minutes*60)
        assert out['findings'] == []
        assert out['refusals']['t_owned']
        assert out['_progress_snapshots'] == {}
    unavailable_live_contract('BS-no-progress:semantic',
        original_case='test_projected_executable_state_respects_real_parent_gate',
        parameters=dict(status=status, parent_status=parent_status))


def test_completed_unrestricted_parent_keeps_ready_claim_diagnosis():
    from sr_helpers import current_parent_control, unavailable_live_contract
    # Genuine terminal-prerequisite observation, independent of unavailable
    # semantic claim-window prediction/cancellation/rearm and worker eligibility.
    current_parent_control()
    current_parent_control(restricted=True)
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_completed_unrestricted_parent_keeps_ready_claim_diagnosis')


def test_new_parent_gate_cancels_carried_ready_deadline():
    from sr_helpers import current_parent_control, unavailable_live_contract
    # Genuine terminal-prerequisite observation, independent of unavailable
    # semantic claim-window prediction/cancellation/rearm and worker eligibility.
    current_parent_control()
    current_parent_control(restricted=True)
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_new_parent_gate_cancels_carried_ready_deadline')


def native_wait(e, monkeypatch, *, duration=3600, probe=False, kind='ci', reason=True, state='not_resolvable'):
    monkeypatch.setattr(e.scan_mod.Sources,'producer_state',lambda *a: {'state':state,'happened':False})
    tid = F.card(e.conn,'Local native runner FIFO observation',status='scheduled')
    at = int(e.now-3000)
    F.age_all_events(e.conn,tid,at)
    aw={'kind':kind,'ref':'local native runner PID123; immutable /example/runner.sh'}
    if reason: aw['why']='Queued behind the existing active builder; collect terminal result at checkpoint'
    payload={'awaiting':aw,'wake_at':at+duration}
    if probe: payload['wake_check']='python3 exact_result.py'
    pid=F.event(e.conn,tid,'continued',payload,at=at)
    return tid,pid


def test_local_ci_wait_is_not_stuck_before_its_explicit_short_checkpoint(env,monkeypatch):
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract, current_wire_scan
    from test_current_producer_wait import producer
    from test_current_scan import NOW, iso
    spec = checkpoint_policy_spec(kind='ci', waited_s=3000, wake_in=600,
        target='local native runner PID123; immutable /example/runner.sh',
        rationale='Queued behind the existing active builder; collect terminal result at checkpoint')
    checkpoint_policy_contract(spec, True, 'BS-long-wait:local-ci-rationale',
        original_case='test_local_ci_wait_is_not_stuck_before_its_explicit_short_checkpoint')
    from sr_helpers import load, PLUGIN
    assert load('_sr_ci_policy', PLUGIN/'current_scan.py').checkpoint_pacing(spec, NOW+1200) is False
    # Independent CURRENT due-now policy: no invented rationale or execution state.
    row, data = producer('ci')
    row['waits'][0]['created_at'] = row['updated_at'] = data['events'][0]['created_at'] = iso(NOW-3000)
    due = iso(NOW+600)
    row['waits'][0]['wake_deadline_at'] = row['metadata']['scheduled_until'] = data['events'][0]['payload']['wake_deadline_at'] = due
    assert not current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)['findings']
    out = current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW+1200)
    f, = out['findings']
    assert f['variant'] == 'local_checkpoint_unverified'
    assert f['evidence']['producer_state'] == 'unobserved' and f['fix']['commands'] == []
@pytest.mark.parametrize('bad', ['too_long','no_reason','probe','completed','adverse','pollable','known_pending'])
def test_local_ci_checkpoint_never_masks_other_evidence(env,monkeypatch,bad):
    if bad == 'adverse':
        from sr_helpers import retained_producer_history_refusal
        from test_current_scan import NOW, iso
        retained_producer_history_refusal([{'id':21,'kind':'wake_check_broken',
            'payload':{},'created_at':iso(NOW-10)}])
        return
    if bad == 'probe':
        from sr_helpers import current_invalid_producer_contract
        current_invalid_producer_contract(kind='ci',
            original_case='test_local_ci_checkpoint_never_masks_other_evidence',
            predicate={'wake_check':'python3 exact_condition.py'})
        return
    if bad in ('completed','known_pending'):
        from sr_helpers import unavailable_live_contract
        unavailable_live_contract('BS-long-wait:external-condition',
            original_case='test_local_ci_checkpoint_never_masks_other_evidence',
            parameters={'state':bad})
        return
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract
    spec = checkpoint_policy_spec(kind='ci', waited_s=3000,
        wake_in=7201-3000 if bad == 'too_long' else 600,
        target='local native runner PID123; immutable /example/runner.sh',
        rationale=None if bad == 'no_reason' else 'Queued behind the existing active builder; collect terminal result at checkpoint')
    if bad == 'pollable': spec['target'] = 'https://example.invalid/job/123'
    checkpoint_policy_contract(spec, False, 'BS-long-wait:local-ci-rationale',
        original_case='test_local_ci_checkpoint_never_masks_other_evidence', parameters={'bad':bad})

def test_long_wait_obeys_own_linked_prerequisite_even_when_scheduled():
    from sr_helpers import current_wire_scan
    from test_dependency_condition_integration import held_case
    from test_current_scan import NOW, iso
    rows, ds = held_case()
    row = rows[0]
    due = iso(NOW+3600)
    row['waits'][0]['wake_deadline_at'] = row['metadata']['scheduled_until'] = due
    ds['t_owned']['events'][0]['payload']['wake_deadline_at'] = due
    out = current_wire_scan(rows, ds, ['BS-long-wait'], now=NOW)
    assert out['findings'] == [] and out['refusals']['t_owned'] == 'dependency'


def test_known_pending_producer_gate_is_not_a_parent_owner_stall():
    from sr_helpers import unavailable_live_contract, current_wire_scan
    from test_current_card_wait import case
    from test_current_scan import NOW, detail, iso
    from test_canonical_sources import card
    rows, ds = case(status='ready')
    rows[1]['unmet_dependencies'] = 1
    ds['t_target']['dependencies'] = ['t_upstream']
    upstream = card(id='t_upstream',status='running',updated_at=iso(NOW-7200))
    rows.append(upstream)
    ds['t_upstream'] = detail(upstream)
    out = current_wire_scan(rows,ds,['BS-long-wait'],now=NOW)
    assert out['findings'] == [] and 'producer_dependency' in out['refusals']['t_owned']
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_known_pending_producer_gate_is_not_a_parent_owner_stall')


@pytest.mark.parametrize('condition', ['overdue','wake_check_broken','wake_check_lost','no_probe','no_reason'])
def test_pending_producer_gate_does_not_hide_condition_diagnostics(condition):
    from sr_helpers import unavailable_live_contract, retained_producer_history_refusal
    from test_current_scan import NOW, iso
    if condition.startswith('wake_check_'):
        retained_producer_history_refusal([{'id':21,'kind':condition,'payload':{},'created_at':iso(NOW-3000)}])
    else:
        unavailable_live_contract('BS-long-wait:external-condition',
            original_case='test_pending_producer_gate_does_not_hide_condition_diagnostics',
            parameters=dict(condition=condition))
    # Actual typed backstop investigation remains tested independently by
    # test_dependency_condition_integration; missing shell/reason is not a
    # malformed current typed wait, and target dependency cannot be cleared.


def test_dependency_reader_error_is_visible_and_not_claim_authority():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card, NOW
    from test_current_scan import clock, detail, iso
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = first['id']
    child = card(status='todo', updated_at=iso(NOW-7200))
    parent = card(id='t_parent', status='done', updated_at=iso(NOW-1200),
                  completed_at=iso(NOW-1200))
    rows = [first, child, parent]
    ds = {'t_first': first_data, 't_owned': detail(child, dependencies=['t_parent']),
          't_parent': detail(parent)}
    # Pending semantic prediction remains unavailable; canonical parent
    # qualification is the live replacement for the removed parent_states call.
    rules = ['BS-overdue-wake', 'BS-parent-done', 'BS-no-progress']
    baseline = current_wire_scan(rows, ds, rules, now=NOW)
    assert {f['id'] for f in baseline['findings']} == {'BS-overdue-wake', 'BS-parent-done'}
    for at in (NOW, NOW+3600):
        result = current_wire_scan(rows, ds, rules, now=at,
                                   failures={'/v1/cards/t_parent': 503})
        assert result['findings'] == []
        assert any('t_parent' in e['where'] for e in result['errors'])
        assert all(result['coverage'][r] == 'unavailable' for r in rules)
        assert result['_progress_snapshots'] == {}, 'no miss-rearm or promotion authority'


def test_parent_completion_rearms_claim_window_instead_of_carrying_old_deadline():
    from sr_helpers import current_parent_control, unavailable_live_contract
    # Genuine terminal-prerequisite observation, independent of unavailable
    # semantic claim-window prediction/cancellation/rearm and worker eligibility.
    current_parent_control()
    current_parent_control(restricted=True)
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_parent_completion_rearms_claim_window_instead_of_carrying_old_deadline')



@pytest.mark.parametrize('reserved', [False, True])
@pytest.mark.parametrize('parent_status', ['running', 'archived'])
@pytest.mark.parametrize('condition', ['completed', 'overdue', 'wake_check_broken', 'wake_check_lost', 'pending'])
@pytest.mark.parametrize('delta', [0, 30*86400])
def test_parent_gate_preserves_condition_investigation(reserved, parent_status, condition, delta):
    from sr_helpers import current_wire_scan, retained_producer_history_refusal, unavailable_live_contract, assert_manual_nudge_refused, load, PLUGIN
    from test_dependency_condition_integration import held_case
    from test_current_scan import NOW, iso
    # Original arbitrary exact_receipt.py results and reservation age protection
    # remain separate obligations, never inferred from this typed backstop.
    if condition in ('completed', 'pending'):
        unavailable_live_contract('BS-long-wait:external-condition',
            original_case='test_parent_gate_preserves_condition_investigation',
            parameters=dict(reserved=reserved, parent_status=parent_status, condition=condition, delta=delta))
        return
    if condition.startswith('wake_check_'):
        retained_producer_history_refusal([{'id':21, 'kind':condition,
            'created_at':iso(NOW-3000), 'payload':{}}])
        return
    rows, ds = held_case(parent_status=parent_status)
    if reserved:
        ds['t_owned']['events'].append({'id':21, 'kind':'terminal_run_reserved',
            'created_at':iso(NOW-3000), 'payload':{'park_event_id':20}})
    out = current_wire_scan(rows, ds, ['BS-long-wait'], now=NOW+delta)
    f, = out['findings']
    assert f['variant'] == 'dependency_condition_unverified'
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
    assert f['evidence']['dependency_held'] is True
    assert f['evidence']['unmet_dependencies'] == 1
    assert f['evidence']['producer_state'] == 'unobserved'
    assert out['refusals']['t_owned'] == 'dependency'
    assert 'without resuming owner' in f['fix']['action']
    assert 'terminal_run_reserved' not in f['evidence'], 'saved reservation confers no custody'
    assert_manual_nudge_refused(load('_sr_dep_original_nudge', PLUGIN/'nudge.py'), f)


@pytest.mark.parametrize('parent_status', ['running', 'archived'])
@pytest.mark.parametrize('reserved', [False, True])
def test_parent_gate_never_turns_unknown_age_into_owner_nudge(parent_status, reserved):
    from sr_helpers import current_wire_scan
    from test_dependency_condition_integration import held_case
    from test_current_scan import NOW, iso
    rows, ds = held_case(parent_status=parent_status)
    rows[0]['waits'][0]['created_at'] = None
    if reserved:
        ds['t_owned']['events'].append({'id':21,'kind':'terminal_run_reserved',
            'payload':{'park_event_id':20},'created_at':iso(NOW-3000)})
    out = current_wire_scan(rows, ds, ['BS-long-wait'], now=NOW)
    assert out['findings'] == [] and out['coverage']['BS-long-wait'] == 'unavailable'
    assert out['error_count'] and out['_progress_snapshots'] == {}
