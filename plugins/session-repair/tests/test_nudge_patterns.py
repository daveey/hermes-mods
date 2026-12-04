"""Boundary and safety coverage for the two nudge detectors."""
import json
import pytest
pytest.importorskip('hermes_cli.kanban_db')
from sr_helpers import Env, fixtures
F = fixtures()

@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    monkeypatch.setattr(e.scan_mod.Sources, 'producer_state', lambda self, kind, ref: {'state': 'pending', 'happened': False})
    monkeypatch.setattr(e.scan_mod.Sources, 'outcome_rows', lambda self: [])
    return e

def wait(env, age=3000, kind='ci', ref='https://github.com/example/project/actions/runs/123', status='scheduled'):
    tid = F.card(env.conn, 'Waiting for producer', status=status)
    F.age_all_events(env.conn, tid, env.now-age)
    F.event(env.conn, tid, 'scheduled', {'awaiting': {'kind': kind, 'ref': ref}, 'reason': 'producer', 'wake_at': env.now+86400}, at=env.now-age)
    return tid

def hits(env, tid):
    return env.findings(rule='BS-long-wait', card=tid)

@pytest.mark.parametrize('age,expected', [(3000,1),(1800,0)])
def test_ci_age(age, expected):
    from test_current_producer_wait import producer
    from test_current_scan import iso, NOW
    from sr_helpers import current_wire_scan
    row, data = producer('ci')
    row['updated_at'] = iso(NOW-age)
    out = current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)
    result = out['findings']
    assert len(result) == expected
    assert out['coverage']['BS-long-wait'] == 'partial'
    if result:
        # Same silence threshold, but current evidence grants manual
        # investigation only, not the removed atomic nudge command.
        assert result[0]['fix']['kind'] == 'card'
        assert result[0]['fix']['commands'] == []
        assert result[0]['evidence']['quiet_s'] == age and age >= 2700
        assert result[0]['evidence']['producer_state'] == 'unobserved'

def test_completed_green_immediate():
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_completed_green_immediate', parameters=dict())

def test_human_and_running_excluded():
    from test_current_producer_wait import producer
    from test_current_scan import running, NOW
    from sr_helpers import current_wire_scan
    row, data = producer()
    row.update(status='blocked', block_kind='human',
               holds=[{'kind':'human_decision','clear_authority':'human'}])
    out = current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)
    assert not out['findings']
    row, data = running()
    assert not current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)['findings']

def test_live_run_even_on_scheduled_card_excluded():
    from test_current_producer_wait import producer
    from test_current_scan import running, NOW
    from sr_helpers import current_wire_scan
    row, data = producer()
    _, active = running()
    data['runs'] = active['runs']
    out = current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)
    assert not out['findings']
    assert out['refusals']['t_owned'] == 'history_execution_owned'

def test_latest_park_and_run_boundary():
    from test_current_producer_wait import producer
    from test_current_scan import iso, NOW
    from sr_helpers import current_wire_scan
    row, data = producer()
    wait, event = row['waits'][0], data['events'][0]
    wait.update(id='latest-wait', created_at=iso(NOW-60), wake_deadline_at=iso(NOW+300))
    event.update(created_at=wait['created_at'])
    event['payload'].update(wait_id=wait['id'], wake_deadline_at=wait['wake_deadline_at'])
    row['metadata']['scheduled_until'] = wait['wake_deadline_at']
    assert not current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)['findings']
    row, data = producer()
    data['runs'] = [{'id':'later-completed','status':'released','worker_id':'worker',
        'started_at':iso(NOW-100),'ended_at':iso(NOW-50),
        'last_heartbeat_at':iso(NOW-60),'lease_expires_at':iso(NOW-40)}]
    out = current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)
    assert not out['findings'] and out['refusals']

def test_clock_never_and_resource_threshold(env):
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_current_scan import NOW, clock
    row, data = clock()
    assert not current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)['findings']
    for age, expected in ((7201,True),(7199,False)):
        unavailable_live_contract('BS-long-wait:resource-target',
            original_case='test_clock_never_and_resource_threshold', parameters=dict(age=age, expected=expected))
def test_card_requires_quiet_producer(env):
    from sr_helpers import current_wire_scan, unmatched_target_case
    from test_current_scan import NOW, iso
    rows, details = unmatched_target_case(waited_s=14401, quiet_s=0)
    assert not current_wire_scan(rows, details, ['BS-long-wait'], now=NOW)['findings']
    rows[1]['updated_at'] = iso(NOW-3601)
    out = current_wire_scan(rows, details, ['BS-long-wait'], now=NOW)
    finding, = out['findings']
    assert finding['variant'] == 'unmatched_target_quiet'
    assert finding['evidence']['producer_quiet_s'] == 3601
    assert finding['evidence']['waited_s'] == 14401
    assert finding['evidence']['condition_satisfied'] is False
    assert finding['fix']['commands'] == []

def test_failed_readback_still_ages():
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_failed_readback_still_ages', parameters=dict())





















def test_real_revalidation_rejects_moved_card():
    from sr_helpers import manual_nudge_target, assert_manual_nudge_refused
    import copy
    mod, finding = manual_nudge_target()
    assert_manual_nudge_refused(mod, finding)
    moved = copy.deepcopy(finding)
    moved['evidence']['last_event'] = {'id':21,'kind':'card.comment_created'}
    # Even an unchanged read never receives legacy revalidation authority;
    # a moved observation certainly cannot regain it.
    assert_manual_nudge_refused(mod, moved)
