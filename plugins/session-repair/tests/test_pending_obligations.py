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
def test_projected_executable_state_respects_real_parent_gate(env, status, parent_status):
    parent = F.card(env.conn, 'Prerequisite owner', status=parent_status, session=None)
    if parent_status == 'archived':
        F.event(env.conn, parent, 'decision_hold_restricted', {'cause': 'scope_stopped'}, at=env.now-3600)
    tid = F.card(env.conn, 'Wait for real prerequisite', status=status)
    F.age_all_events(env.conn, tid, env.now-7200)
    link(env, parent, tid)
    tick(env, env.now)
    for minutes in (31, 62, 121):
        assert not hits(tick(env, env.now+minutes*60), tid)
        assert P.load_snapshot(env.home,F.CHAT)['cards'][tid]['prediction']['due_at'] is None


def test_completed_unrestricted_parent_keeps_ready_claim_diagnosis(env):
    parent = F.card(env.conn, 'Ordinary completed prerequisite', status='done', session=None)
    tid = F.card(env.conn, 'Eligible but unclaimed', status='ready')
    link(env,parent,tid)
    tick(env,env.now)
    assert hits(tick(env,env.now+31*60),tid)


def test_new_parent_gate_cancels_carried_ready_deadline(env):
    tid = F.card(env.conn,'Originally ready',status='ready')
    tick(env,env.now)
    parent = F.card(env.conn,'New implementation prerequisite',status='running',session=None)
    link(env,parent,tid)
    assert not hits(tick(env,env.now+31*60),tid)
    assert not hits(tick(env,env.now+62*60),tid)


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
    tid,_=native_wait(env,monkeypatch)
    assert not env.findings(rule='BS-long-wait',card=tid)
    assert env.findings(rule='BS-long-wait',card=tid,now=env.now+1200)

@pytest.mark.parametrize('bad', ['too_long','no_reason','probe','completed','adverse','pollable','known_pending'])
def test_local_ci_checkpoint_never_masks_other_evidence(env,monkeypatch,bad):
    tid,pid=native_wait(env,monkeypatch,duration=7201 if bad=='too_long' else 3600,
                        probe=bad=='probe',reason=bad!='no_reason',state='pending' if bad=='known_pending' else 'not_resolvable')
    if bad=='completed':
        monkeypatch.setattr(env.scan_mod.Sources,'producer_state',lambda *a: {'state':'done','happened':True,'happened_at':env.now-601})
    if bad=='adverse':F.event(env.conn,tid,'wake_check_broken',{},at=env.now-10)
    if bad=='pollable':
        raw=json.loads(env.conn.execute('select payload from task_events where id=?',(pid,)).fetchone()[0])
        raw['awaiting']['ref']='https://example.invalid/job/123'
        env.conn.execute('update task_events set payload=? where id=?',(json.dumps(raw),pid));env.conn.commit()
    assert env.findings(rule='BS-long-wait',card=tid)


def test_long_wait_obeys_own_linked_prerequisite_even_when_scheduled(env,monkeypatch):
    tid,_=native_wait(env,monkeypatch,duration=7201)
    parent=F.card(env.conn,'Independent held prerequisite',status='running',session=None)
    link(env,parent,tid)
    assert not env.findings(rule='BS-long-wait',card=tid)


def test_known_pending_producer_gate_is_not_a_parent_owner_stall(env):
    upstream=F.card(env.conn,'Structural implementation',status='running',session=None)
    producer=F.card(env.conn,'Performance evidence producer',status='todo',session=None)
    F.age_all_events(env.conn,producer,env.now-20000)
    link(env,upstream,producer)
    tid=F.card(env.conn,'Integration awaits new real passing receipt',status='scheduled')
    F.age_all_events(env.conn,tid,env.now-18000)
    F.event(env.conn,tid,'scheduled',{'awaiting':{'kind':'card','ref':producer,'why':'Only the producer can publish its passing receipt'},
        'wake_check':'python3 exact_receipt.py','wake_at':env.now+86400},at=env.now-18000)
    assert not env.findings(rule='BS-long-wait',card=tid)
    # Once the gate clears, existing stale-producer diagnosis remains available.
    env.conn.execute("update tasks set status='done' where id=?",(upstream,));env.conn.commit()
    assert env.findings(rule='BS-long-wait',card=tid)


@pytest.mark.parametrize('condition', ['overdue','wake_check_broken','wake_check_lost','no_probe','no_reason'])
def test_pending_producer_gate_does_not_hide_condition_diagnostics(env, condition):
    upstream=F.card(env.conn,'Structural implementation',status='running',session=None)
    producer=F.card(env.conn,'Performance evidence producer',status='todo',session=None)
    F.age_all_events(env.conn,producer,env.now-20000)
    link(env,upstream,producer)
    tid=F.card(env.conn,'Integration condition',status='scheduled')
    F.age_all_events(env.conn,tid,env.now-18000)
    payload={'awaiting':{'kind':'card','ref':producer,'why':'Actual receipt condition'},
             'wake_check':'python3 exact_receipt.py','wake_at':env.now+86400}
    if condition=='overdue':payload['wake_at']=env.now-1801
    if condition=='no_probe':payload.pop('wake_check')
    if condition=='no_reason':payload['awaiting'].pop('why')
    F.event(env.conn,tid,'scheduled',payload,at=env.now-18000)
    if condition.startswith('wake_check_'):F.event(env.conn,tid,condition,{},at=env.now-10)
    assert env.findings(rule='BS-long-wait',card=tid)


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


def test_parent_completion_rearms_claim_window_instead_of_carrying_old_deadline(env):
    parent=F.card(env.conn,'Prerequisite',status='running',session=None)
    tid=F.card(env.conn,'Wait then claim',status='ready')
    link(env,parent,tid)
    tick(env,env.now)
    tick(env,env.now+3600)
    env.conn.execute("update tasks set status='done' where id=?",(parent,));env.conn.commit()
    assert not hits(tick(env,env.now+7200),tid)
    assert hits(tick(env,env.now+7200+1860),tid)



@pytest.mark.parametrize('reserved', [False, True])
@pytest.mark.parametrize('parent_status', ['running', 'archived'])
@pytest.mark.parametrize('condition', ['completed', 'overdue', 'wake_check_broken', 'wake_check_lost', 'pending'])
@pytest.mark.parametrize('delta', [0, 30*86400])
def test_parent_gate_preserves_condition_investigation(env, monkeypatch, reserved, parent_status, condition, delta):
    from test_evidence_boundaries import wait
    from hermes_cli import kanban_continuation as kc
    tid, pid = wait(env, monkeypatch)
    parent = F.card(env.conn, 'Execution prerequisite', status=parent_status, session=None)
    if parent_status == 'archived':
        F.event(env.conn, parent, 'decision_hold_restricted', {'cause':'scope_stopped'}, at=env.now-3600)
    link(env, parent, tid)
    if reserved:
        F.event(env.conn, tid, 'terminal_run_reserved', {'park_event_id':pid}, at=env.now-100)
        assert kc._reserved_for(env.conn, tid, kc.park_state(env.conn, tid))
    if condition == 'completed':
        monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {
            'state':'done', 'happened':True, 'happened_at':env.now-601})
    elif condition == 'pending':
        monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {'state':'pending','happened':False})
    elif condition == 'overdue':
        payload = json.loads(env.conn.execute('SELECT payload FROM task_events WHERE id=?',(pid,)).fetchone()[0])
        payload['wake_at'] = env.now-1801
        env.conn.execute('UPDATE task_events SET payload=? WHERE id=?',(json.dumps(payload),pid));env.conn.commit()
    else:
        F.event(env.conn, tid, condition, {}, at=env.now-10)
    before = list(env.conn.execute('SELECT * FROM task_events WHERE task_id IN (?,?) ORDER BY id',(tid,parent)))
    r = env.scan(now=env.now+delta, rules=['BS-long-wait'])
    assert not r['errors'], r['errors']
    fs = hits(r,tid)
    # Reservation without condition evidence keeps its age-only protection.
    if reserved and condition == 'pending' and not delta:
        assert not fs
    else:
        assert fs
        assert fs[0]['variant'] == ('reserved_condition_unverified' if reserved else 'dependency_condition_unverified')
        assert fs[0]['fix']['kind'] == 'card'
        assert fs[0]['fix']['commands'] == []
        assert fs[0]['evidence']['terminal_run_reserved'] is reserved
        assert fs[0]['evidence']['dependency_held'] is True
        assert 'without resuming owner' in fs[0]['fix']['action']
    assert before == list(env.conn.execute('SELECT * FROM task_events WHERE task_id IN (?,?) ORDER BY id',(tid,parent)))
    assert env.conn.execute('SELECT status FROM tasks WHERE id=?',(parent,)).fetchone()[0] == parent_status


@pytest.mark.parametrize('parent_status', ['running', 'archived'])
@pytest.mark.parametrize('reserved', [False, True])
def test_parent_gate_never_turns_unknown_age_into_owner_nudge(env, monkeypatch, parent_status, reserved):
    from test_evidence_boundaries import wait
    tid,pid = wait(env,monkeypatch)
    parent = F.card(env.conn,'Execution prerequisite',status=parent_status,session=None)
    if parent_status == 'archived':
        F.event(env.conn,parent,'decision_hold_restricted',{'cause':'scope_stopped'},at=env.now-3600)
    link(env,parent,tid)
    if reserved:F.event(env.conn,tid,'terminal_run_reserved',{'park_event_id':pid},at=env.now-100)
    assert not env.findings(rule='BS-long-wait',card=tid)
