"""Rollout audit regressions: real shell receipts and producer/condition boundaries."""
import json
import pytest
pytest.importorskip('hermes_cli.kanban_db')
from sr_helpers import Env, fixtures
F = fixtures()

@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    monkeypatch.setattr(e.scan_mod.Sources, 'producer_state', lambda *a: {'state':'not_resolvable','happened':False})
    monkeypatch.setattr(e.scan_mod.Sources, 'outcome_rows', lambda *a: [])
    return e

@pytest.mark.parametrize('kind', ['external', 'deploy', 'ci'])
@pytest.mark.parametrize('bad', [None, 'stale', 'broken', 'overdue', 'old_episode', 'wrong_command'])
def test_shell_listener_with_future_backstop(kind, bad):
    # Historical shell receipts have no current CP health authority. Preserve
    # every saved payload variant, but do not call their absence healthy or
    # replace a live probe with an invented atomic nudge.
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import iso, NOW
    park = {'awaiting':{'kind':kind,'ref':'listener'},
            'wake_check':'python3 rollout_ready.py',
            'reason':'deploy rollout: waiting for worker update window', 'wake_at':NOW+2700}
    if bad=='overdue': park['wake_at']=NOW-1
    at = NOW-(50000 if bad=='old_episode' else 30000 if bad=='stale' else 20)
    payload={'adapter':'shell','health':'ok','state':'external_unknown','observed_at':at,
             'next_due_at':at+900,'every':900,'consecutive_failures':0}
    if bad=='wrong_command': payload['wake_check']='other command'
    events = [
        {'id':21,'kind':'scheduled','payload':park,'created_at':iso(NOW-40000)},
        {'id':22,'kind':'external_watch','payload':payload,'created_at':iso(at)}]
    if bad=='broken':
        events.append({'id':23,'kind':'wake_check_broken','payload':{},'created_at':iso(NOW-10)})
    retained_producer_history_refusal(events)

@pytest.mark.parametrize('kind', ['deploy','external'])
def test_pr_terminal_is_not_a_custom_probe_result(env,monkeypatch,kind):
    tid=F.legacy_probe_wait(env.conn,env.now,waited_s=1200)
    env.conn.execute("UPDATE task_events SET payload=json_set(payload,'$.awaiting',json(?)) WHERE task_id=? AND kind='scheduled'",(json.dumps({'kind':kind,'ref':'https://github.com/example/project/pull/12'}),tid));env.conn.commit()
    monkeypatch.setattr(env.scan_mod.Sources,'producer_state',lambda *a: {'state':{'state':'MERGED','url':'https://github.com/example/project/pull/12'},'happened':True,'happened_at':env.now-1000})
    assert not env.findings(rule='BS-long-wait',card=tid)
    # No healthy receipt: still diagnose after the actual wait limit.
    env.conn.execute("UPDATE task_events SET created_at=? WHERE task_id=?",(env.now-40000,tid));env.conn.commit()
    assert env.findings(rule='BS-long-wait',card=tid)[0]['variant']=='too_long'



@pytest.mark.parametrize('bad', [None, 'stale', 'broken', 'overdue', 'wrong_ref', 'shell_without_command'])
def test_native_ci_receipt_does_not_require_shell_command(bad):
    # The saved github_run receipt is not today's authenticated GitHub read.
    # Its old healthy-suppression premise is retired, not producer completion.
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import iso, NOW
    ref = 'https://github.com/example/project/actions/runs/123'
    park = {'awaiting':{'kind':'ci','ref':ref},
            'reason':'deploy rollout: waiting for worker update window',
            'wake_at':NOW-1 if bad=='overdue' else NOW+2700}
    at = NOW-(30000 if bad=='stale' else 20)
    payload = {'adapter':'shell' if bad=='shell_without_command' else 'github_run',
        'url':'other' if bad=='wrong_ref' else ref,'health':'ok','state':'external_running',
        'observed_at':at,'next_due_at':at+300,'every':300,'consecutive_failures':0}
    events = [
        {'id':21,'kind':'scheduled','payload':park,'created_at':iso(NOW-10000)},
        {'id':22,'kind':'external_watch','payload':payload,'created_at':iso(at)}]
    if bad=='broken':
        events.append({'id':23,'kind':'wake_check_broken','payload':{},'created_at':iso(NOW-10)})
    retained_producer_history_refusal(events)

@pytest.mark.parametrize('bad', [None, 'no_widen', 'wrong_run', 'bool_run', 'wrong_head',
    'wrong_repo', 'empty_pending', 'bad_pending', 'old_widen', 'future_watch',
    'old_watch', 'stale', 'failed', 'broken', 'lost', 'condition_met', 'overdue',
    'ambiguous_watch', 'ambiguous_widen', 'history_overflow', 'arrival_remap',
    'old_park_remap', 'ambiguous_park', 'future_park'])
def test_completed_component_does_not_complete_widened_commit_wait(bad):
    # ci_wait_widened/external_watch are historical local receipt mechanisms,
    # not current typed CP waits. None may widen a run target or certify that
    # all checks of a commit completed. Keep every original mutation and raw
    # parameter ID; actual GitHub/commit producer semantics remain a separate
    # live acquisition contract, not asserted by these saved-event controls.
    import copy
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import iso, NOW
    ref = 'https://github.com/example/project/actions/runs/123'
    sha = 'a' * 40
    park = {'awaiting':{'kind':'ci','ref':ref},
            'reason':'deploy rollout: waiting for worker update window',
            'wake_at':NOW-1 if bad=='overdue' else NOW+2700}
    widen = {'from_run':123,'head_sha':sha,'pending_runs':[124,125],'since':NOW-1000}
    watch = {'adapter':'github_run','url':'https://github.com/example/project/commit/'+sha,
             'health':'ok','state':'external_running','observed_at':NOW-20,
             'next_due_at':NOW+280,'every':300,'consecutive_failures':0}
    for case, key, value in [('wrong_run','from_run',999),('bool_run','from_run',True),('wrong_head','head_sha','b'*40),('empty_pending','pending_runs',[]),('bad_pending','pending_runs',[True])]:
        if bad == case: widen[key] = value
    if bad == 'wrong_repo': watch['url'] = 'https://github.com/other/project/commit/'+sha
    if bad == 'future_watch': watch['observed_at'] = NOW+1
    if bad == 'stale': watch.update(observed_at=NOW-2000,next_due_at=NOW-1700)
    widen_at = NOW-(20000 if bad=='old_widen' else 900)
    watch_at = NOW-(1000 if bad=='old_watch' else 10)
    events = []
    def saved(kind, payload, at):
        events.append({'id':21+len(events),'kind':kind,
                       'payload':copy.deepcopy(payload),'created_at':iso(at)})
    saved('scheduled',park,NOW-10000)
    if bad != 'no_widen': saved('ci_wait_widened',widen,widen_at)
    saved('external_watch',watch,watch_at)
    if bad == 'arrival_remap': saved('external_watch',{'health':'error'},NOW-500)
    if bad == 'ambiguous_watch': saved('external_watch',watch,watch_at)
    if bad == 'ambiguous_widen': saved('ci_wait_widened',widen,widen_at)
    if bad == 'history_overflow':
        for offset in range(100): saved('external_watch',watch,NOW-100-offset)
    if bad in ('broken','lost','condition_met'):
        saved({'broken':'wake_check_broken','lost':'wake_check_lost','condition_met':'condition_met'}[bad],{},NOW-5)
    if bad in ('old_park_remap','ambiguous_park','future_park'):
        at = {'old_park_remap':NOW-500,'ambiguous_park':NOW-10000,'future_park':NOW+1}[bad]
        saved('scheduled',park,at)
        if bad == 'old_park_remap': events[0]['id'] = events[-1]['id']+100000
    result = retained_producer_history_refusal(events)
    assert not any(f.get('variant') in ('event_happened','commit_completed') for f in result['findings'])
    # The old monkeypatched completed-component readback no longer has an
    # authorized source seam here; neither success nor failure is fabricated.






@pytest.mark.parametrize('recent', [True, False])
@pytest.mark.parametrize('wake', ['continuation_woken','condition_met'])
def test_ready_age_fenced_by_new_wake_even_when_ready_since_old(env, recent, wake):
    tid=F.card(env.conn,'Ready',status='ready')
    if not env.scan_mod._col(env.conn,'tasks','ready_since'):
        env.conn.execute('ALTER TABLE tasks ADD COLUMN ready_since INTEGER')
    env.conn.execute('UPDATE tasks SET ready_since=? WHERE id=?',((env.now-7200)*1000,tid))
    F.event(env.conn,tid,wake,{},at=env.now-(10 if recent else 4000));env.conn.commit()
    card=env.scan_mod.Card(tid,'default',None,env.sources().task('default',tid)[0],env.conn,None)
    assert env.scan_mod._ready_since(env.conn,card) == pytest.approx(env.now-(10 if recent else 4000))

@pytest.mark.parametrize('new_status', ['running','scheduled'])
def test_stale_ready_object_does_not_describe_current_executor(env,new_status):
    tid=F.card(env.conn,'Ready',status='ready')
    F.age_all_events(env.conn,tid,env.now-7200)
    if not env.scan_mod._col(env.conn,'tasks','ready_since'):
        env.conn.execute('ALTER TABLE tasks ADD COLUMN ready_since INTEGER')
    env.conn.execute('UPDATE tasks SET ready_since=? WHERE id=?',((env.now-7200)*1000,tid));env.conn.commit()
    src=env.sources(); task=src.task('default',tid)[0]
    stale=env.scan_mod.Card(tid,'default',None,task,env.conn,None)
    assert env.scan_mod._current_idle_status(stale,'ready')
    env.conn.execute('UPDATE tasks SET status=? WHERE id=?',(new_status,tid));env.conn.commit()
    assert env.scan_mod.rule_ready_worker_free(stale,src) is None

@pytest.mark.parametrize('new_status', ['scheduled','running'])
def test_stale_review_object_does_not_restart_parked_reviewer(env,new_status):
    tid=F.card(env.conn,'Review',status='review')
    F.event(env.conn,tid,'review_requested',{},at=env.now-7200);env.conn.commit()
    src=env.sources(); stale=env.scan_mod.Card(tid,'default',None,src.task('default',tid)[0],env.conn,None)
    env.conn.execute('UPDATE tasks SET status=? WHERE id=?',(new_status,tid));env.conn.commit()
    assert env.scan_mod.rule_review_no_reviewer(stale,src) is None

@pytest.mark.parametrize('recent', [True,False])
@pytest.mark.parametrize('wake', ['continuation_woken','condition_met'])
def test_review_wake_starts_new_idle_episode(recent,wake):
    # The old labels are retained history, not claims that a current wake
    # producer emits them. Complete CP activity (including any event) bounds
    # manual review idleness; it never proves a wake, dispatch or ownership.
    from test_canonical_sources import card, NOW
    from test_current_scan import detail, iso
    from sr_helpers import current_wire_scan
    row = card(status='review', updated_at=iso(NOW-7200))
    data = detail(row, events=[
        {'id':20,'kind':'card.review_requested','payload':{},'created_at':iso(NOW-7200)},
        {'id':21,'kind':wake,'payload':{},'created_at':iso(NOW-(10 if recent else 4000))}])
    out = current_wire_scan([row], {row['id']:data}, ['BS-review-no-reviewer'], now=NOW)
    assert not out['error_count']
    assert bool(out['findings']) != recent
    if not recent:
        f, = out['findings']
        assert f['variant'] == 'idle_manual_review' and f['fix']['commands'] == []
        assert f['evidence']['idle_s'] == 4000
    # Current holds remain effective even after the full idle interval.
    row['holds'] = [{'id':'held-review','kind':'approval','active':True}]
    denied = current_wire_scan([row], {row['id']:data}, ['BS-review-no-reviewer'], now=NOW)
    assert denied['findings'] == [] and denied['refusals'][row['id']] == 'held'

@pytest.mark.parametrize('rule,status',[('rule_ready_worker_free','ready'),('rule_review_no_reviewer','review')])
def test_running_successor_not_diagnosed_from_idle_task_pointer(env,rule,status):
    tid=F.card(env.conn,'Idle',status=status)
    F._run(env.conn,tid,env.now,started_s=10)
    env.conn.execute('UPDATE tasks SET current_run_id=NULL WHERE id=?',(tid,));env.conn.commit()
    src=env.sources(); card=env.scan_mod.Card(tid,'default',None,src.task('default',tid)[0],env.conn,None)
    assert not env.scan_mod._current_idle_status(card,status)
    assert getattr(env.scan_mod,rule)(card,src) is None
