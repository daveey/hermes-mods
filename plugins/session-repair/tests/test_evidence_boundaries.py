"""Qualification regressions: evidence boundaries, not elapsed-time stall inference."""
import json
import pytest
pytest.importorskip('hermes_cli.kanban_db')
from sr_helpers import Env, fixtures, load, PLUGIN
F=fixtures()
P=load('_sr_evidence_progress', PLUGIN/'progress.py')

@pytest.fixture
def env(tmp_path,monkeypatch):
    e=Env(tmp_path,monkeypatch)
    monkeypatch.setattr(e.scan_mod,'_process_chats',lambda src:set())
    monkeypatch.setattr(e.scan_mod,'chat_processes',lambda src,chats:{})
    return e

def tick(e,now):
    r=e.scan(now=now,rules=['BS-no-progress'])
    assert not r['errors'],r['errors']
    P.persist(r.pop('_progress_snapshots'),e.home,now)
    return r

def hits(r,tid):
    return [f for f in r['findings'] if f['card']==tid]

@pytest.mark.parametrize('minutes',[31,62])
def test_null_run_heartbeat_uses_exact_current_run_event(minutes):
    from sr_helpers import current_wire_scan, current_runtime_control
    from test_current_scan import NOW, iso
    row, data, positive = current_runtime_control(age=5*3600, now=NOW+minutes*60)
    assert positive['findings'], 'independent current matching-run visibility positive'
    data['runs'][0]['last_heartbeat_at'] = None
    data['events'].append({'id':99, 'kind':'heartbeat', 'run_id':row['current_run_id'],
        'created_at':iso(NOW+minutes*60-12), 'payload':{}})
    out = current_wire_scan([row], {row['id']:data}, ['BS-no-progress'], now=NOW+minutes*60)
    assert out['findings'] == [] and out['error_count']
    assert out['coverage']['BS-no-progress'] == 'unavailable'
    assert out['_progress_snapshots'] == {}, 'saved event cannot fabricate current run custody'

@pytest.mark.parametrize('offset,other_run',[(-301,False),(1,False),(-12,True)])
def test_invalid_event_heartbeat_does_not_lend_runtime_liveness(offset, other_run):
    from sr_helpers import current_wire_scan, current_runtime_control
    from test_current_scan import NOW, iso
    row, data, _ = current_runtime_control(age=5*3600)
    data['runs'][0]['last_heartbeat_at'] = None
    data['events'].append({'id':99, 'kind':'heartbeat',
        'run_id':None if other_run else row['current_run_id'],
        'created_at':iso(NOW+offset), 'payload':{}})
    out = current_wire_scan([row], {row['id']:data}, ['BS-no-progress'], now=NOW)
    assert out['findings'] == [] and out['error_count']
    assert out['coverage']['BS-no-progress'] == 'unavailable'
    assert out['_progress_snapshots'] == {}

def test_event_heartbeats_do_not_extend_four_hour_ceiling():
    from sr_helpers import current_runtime_control
    from test_canonical_sources import NOW
    # Current CP heartbeat producer updates row fields, not heartbeat card_events.
    for minutes in range(15, 481, 15):
        current_runtime_control(minutes*60, now=NOW+minutes*60)
    for seconds in (14399, 14400, 14401):
        current_runtime_control(seconds, now=NOW+seconds)


@pytest.mark.parametrize('condition', ['completed', 'overdue', 'wake_check_broken', 'wake_check_lost'])
def test_reserved_run_keeps_condition_evidence_as_investigation(condition):
    from sr_helpers import current_wire_scan, assert_manual_nudge_refused, load, PLUGIN
    from test_current_scan import NOW, iso
    from test_current_producer_wait import producer
    from test_current_card_wait import case
    if condition == 'completed':
        # Different, explicitly observable premise: a current typed card
        # predicate, NOT the original opaque shell/external completion.
        rows, data = case()
    else:
        row, target_data = producer()
        rows, data = [row], {row['id']:target_data}
    row = rows[0]
    data[row['id']]['events'].append({'id':21,'kind':'terminal_run_reserved',
        'payload':{'park_event_id':20},'created_at':iso(NOW-4000)})
    out = current_wire_scan(rows,data,['BS-long-wait'],now=NOW)
    finding, = out['findings']
    assert finding['fix']['kind'] == 'card' and finding['fix']['commands'] == []
    assert 'terminal_run_reserved' not in finding['evidence']
    if condition == 'completed':
        assert finding['variant'] == 'card_condition_observed'
    else:
        assert finding['variant'] == 'producer_backstop_overdue'
        assert finding['evidence']['producer_state'] == 'unobserved'
    assert_manual_nudge_refused(load('_sr_reserved_condition_nudge',PLUGIN/'nudge.py'),finding)
    if condition in ('wake_check_broken','wake_check_lost'):
        data[row['id']]['events'].append({'id':22,'kind':condition,
            'payload':{},'created_at':iso(NOW-10)})
        unavailable = current_wire_scan(rows,data,['BS-long-wait'],now=NOW)
        assert unavailable['findings'] == [] and unavailable['error_count']
        assert unavailable['coverage']['BS-long-wait'] == 'unavailable'
        # Retired monitor labels do not supply a current adverse observation.


def test_missing_private_reservation_reader_keeps_base_long_wait():
    import importlib.util
    from sr_helpers import current_wire_scan
    from test_current_producer_wait import producer
    from test_current_scan import NOW
    assert importlib.util.find_spec('hermes_cli.kanban_continuation') is None
    row, data = producer()
    out = current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)
    f, = out['findings']
    assert f['variant'] == 'producer_backstop_overdue'
    assert f['evidence']['producer_state'] == 'unobserved'
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []


@pytest.mark.parametrize('source', ['chat_wait_unclaimed', 'dispatch_skipped'])
@pytest.mark.parametrize('deadline', [float('inf'), float('nan'), 10**400])
def test_admission_deadline_is_finite_and_bounded(env, source, deadline):
    tid = F.card(env.conn, 'Invalid admission deadline', status='ready')
    F.age_all_events(env.conn, tid, env.now-3600)
    until = deadline if isinstance(deadline, int) and deadline > 10**100 else env.now+deadline
    payload = ({'reason': 'llm_pacing', 'until': until} if source == 'dispatch_skipped' else
               {'admission': {'reason': 'llm_pacing', 'status': 'held',
                              'providers': [{'state': 'held', 'until': until}]}})
    F.event(env.conn, tid, source, payload, at=env.now-30)
    task, c = env.sources().task('default', tid)
    card = env.scan_mod.Card(tid, 'default', F.CHAT, task, c, None)
    assert env.scan_mod.ready_admission_until(card, env.now) is None


def test_cpu_skip_is_not_an_admission_deadline(env):
    tid = F.card(env.conn, 'CPU busy is not pacing', status='ready')
    F.age_all_events(env.conn, tid, env.now-3600)
    F.event(env.conn, tid, 'dispatch_skipped', {'reason': 'cpu_busy', 'until': env.now+3600}, at=env.now-30)
    task, c = env.sources().task('default', tid)
    card = env.scan_mod.Card(tid, 'default', F.CHAT, task, c, None)
    assert env.scan_mod.ready_admission_until(card, env.now) is None


def test_recorded_admission_until_not_generic_two_hour_prediction():
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    until = NOW+8*3600
    row = card(status='ready', updated_at=iso(NOW-3600),
               admission_hold={'code':'llm_pacing','until':iso(until)})
    for minutes in (31,62,121,240,479):
        out = current_wire_scan([row], {row['id']:detail(row)},
            ['BS-ready-worker-free','BS-no-progress'], now=NOW+minutes*60)
        assert out['findings'] == [] and out['refusals'][row['id']]
        assert out['_progress_snapshots'] == {}
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_recorded_admission_until_not_generic_two_hour_prediction',
                              parameters=dict())

def wait(e,monkeypatch,*,kind='external',probe=True,window=False):
    monkeypatch.setattr(e.scan_mod.Sources,'producer_state',lambda *a:{'state':'not_resolvable','happened':False})
    tid=F.card(e.conn,'Deliberate condition wait',status='scheduled')
    at=int(e.now-4*3600)
    F.age_all_events(e.conn,tid,at)
    aw: dict = {'kind':kind,'ref':'existing producer','why':'Wait for its actual condition; no repeated followup'}
    if window: aw['deploy_window']={'state':'blocked','observed_at':at,'window_at':at,'drain_bound_s':7200}
    payload={'awaiting':aw,'wake_at':e.now+3600}
    if probe:payload['wake_check']='python3 exact_condition.py'
    pid=F.event(e.conn,tid,'scheduled',payload,at=at)
    return tid,pid

def test_reserved_final_condition_never_gets_age_only_owner_nudge():
    from sr_helpers import manual_nudge_target, assert_manual_nudge_refused, current_wire_scan
    from test_current_producer_wait import producer
    from test_current_scan import iso, NOW
    mod, finding = manual_nudge_target()
    finding['evidence']['saved_reservation'] = {'kind':'terminal_run_reserved','park_event_id':20}
    assert_manual_nudge_refused(mod,finding)
    row, data = producer()
    due = iso(NOW+3600)
    row['waits'][0]['wake_deadline_at'] = due
    row['metadata']['scheduled_until'] = due
    data['events'][0]['payload']['wake_deadline_at'] = due
    pacing = current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
    assert pacing['findings'] == [] and pacing['refusals'] == {}
    assert pacing['coverage']['BS-long-wait'] == 'partial'
    # Future typed pacing is not old exact_condition.py health/completion.
    row['waits'][0]['predicate'] = {'shell':'python3 exact_condition.py'}
    unknown = current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
    assert unknown['findings'] == [] and unknown['error_count']
    assert unknown['coverage']['BS-long-wait'] == 'unavailable'

@pytest.mark.parametrize('kind',['external','deploy'])
def test_deliberate_condition_missing_monitor_is_not_producer_stall(kind):
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_current_producer_wait import producer
    from test_current_scan import NOW
    if kind=='external':
        unavailable_live_contract('BS-long-wait:external-condition',
            original_case='test_deliberate_condition_missing_monitor_is_not_producer_stall',
            parameters=dict(kind=kind))
        return
    row, data = producer(kind)
    out=current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
    f,=out['findings']
    assert f['variant']=='producer_backstop_overdue'
    assert f['fix']['kind']=='card' and f['fix']['commands']==[]
    assert f['evidence']['producer_state']=='unobserved'
    assert 'continue' not in f['fix']['action']
    assert out['_progress_snapshots']=={}

def test_blocked_unprobed_deployment_checkpoint_is_not_early_nudge():
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract
    spec = checkpoint_policy_spec(mode='window', waited_s=4*3600, wake_in=3600,
        target='existing producer', rationale='Wait for its actual condition; no repeated followup')
    checkpoint_policy_contract(spec, True, 'BS-long-wait:deploy-window-observation',
        original_case='test_blocked_unprobed_deployment_checkpoint_is_not_early_nudge')
def test_deliberate_condition_does_not_hide_completion():
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_deliberate_condition_does_not_hide_completion', parameters=dict())


@pytest.mark.parametrize('change', ['released','other_route','expired','future','prior_episode','newer_skip','missing_reason','unknown_reason'])
def test_admission_observation_requires_current_all_route_hold(env,change):
    tid=F.card(env.conn,'Ready admission control',status='ready')
    F.age_all_events(env.conn,tid,env.now-3600)
    payload={'admission':{'reason':'llm_pacing','status':'held','providers':[{'state':'held','until':env.now+10000}]}}
    at=env.now-30
    if change=='missing_reason':payload['admission'].pop('reason')
    if change=='unknown_reason':payload['admission']['reason']='unknown'
    if change=='released':payload['admission']['status']='eligible'
    if change=='other_route':payload['admission']['providers'].append({'state':'eligible'})
    if change=='expired':payload['admission']['providers'][0]['until']=env.now-1
    if change=='future':at=env.now+1
    if change=='prior_episode':at=env.now-7200
    F.event(env.conn,tid,'chat_wait_unclaimed',payload,at=at)
    if change=='newer_skip':F.event(env.conn,tid,'dispatch_skipped',{'reason':'other','until':env.now-1},at=env.now-10)
    task,c=env.sources().task('default',tid)
    card=env.scan_mod.Card(tid,'default',F.CHAT,task,c,None)
    assert env.scan_mod.ready_admission_until(card,env.now) is None


def test_direct_dispatch_until_preserves_real_claim_deadline():
    from sr_helpers import current_wire_scan, unavailable_live_contract
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    until = NOW+8*3600
    row = card(status='ready', updated_at=iso(NOW-3600),
               admission_hold={'code':'llm_pacing','until':iso(until)})
    for minutes in (31,62,121,240,479):
        out = current_wire_scan([row], {row['id']:detail(row)},
            ['BS-ready-worker-free','BS-no-progress'], now=NOW+minutes*60)
        assert out['findings'] == [] and out['refusals'][row['id']]
        assert out['_progress_snapshots'] == {}
    unavailable_live_contract('BS-no-progress:semantic', original_case='test_direct_dispatch_until_preserves_real_claim_deadline',
                              parameters=dict())


@pytest.mark.parametrize('source', ['chat_wait_unclaimed', 'dispatch_skipped'])
@pytest.mark.parametrize('offset', [0, 1, 10*365*86400])
def test_admission_cap_anchors_to_observation(env, source, offset):
    tid = F.card(env.conn, 'Admission cap edge', status='ready')
    F.age_all_events(env.conn, tid, env.now-3600)
    observed = int(env.now-30)
    until = observed+24*3600+offset
    payload = ({'reason': 'llm_pacing', 'until': until} if source == 'dispatch_skipped' else
               {'admission': {'reason': 'llm_pacing', 'status': 'held',
                              'providers': [{'state': 'held', 'until': until}]}})
    F.event(env.conn, tid, source, payload, at=observed)
    task, c = env.sources().task('default', tid)
    card = env.scan_mod.Card(tid, 'default', F.CHAT, task, c, None)
    assert env.scan_mod.ready_admission_until(card, env.now) == observed+24*3600
    assert env.scan_mod.ready_admission_until(card, observed+24*3600) is None


@pytest.mark.parametrize('change',['overdue','too_long','missing_stamp','stale_stamp','future_stamp','adverse','completed'])
def test_blocked_deployment_guard_is_bounded_and_not_health(env,monkeypatch,change):
    if change == 'adverse':
        from sr_helpers import retained_producer_history_refusal
        from test_current_scan import NOW, iso
        retained_producer_history_refusal([{'id':21,'kind':'condition_met',
            'payload':{},'created_at':iso(NOW-10)}])
        return
    if change == 'completed':
        from sr_helpers import unavailable_live_contract
        unavailable_live_contract('BS-long-wait:external-condition',
            original_case='test_blocked_deployment_guard_is_bounded_and_not_health',
            parameters={'state':'done'})
        return
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract
    from test_current_scan import NOW, iso
    spec = checkpoint_policy_spec(mode='window', waited_s=4*3600, wake_in=3600,
        target='workstation batch containing example-revision', rationale='batch')
    at = NOW-4*3600
    if change == 'overdue': spec['deadline_at'] = iso(NOW)
    if change == 'too_long': spec['deadline_at'] = iso(at+24*3600+1)
    if change == 'missing_stamp': spec['observed_at'] = None
    if change == 'stale_stamp': spec['observed_at'] = iso(at-901)
    if change == 'future_stamp': spec['observed_at'] = iso(at+1)
    checkpoint_policy_contract(spec, False, 'BS-long-wait:deploy-window-observation',
        original_case='test_blocked_deployment_guard_is_bounded_and_not_health', parameters={'change':change})

def test_stale_reserved_episode_cannot_protect_a_successor_park():
    from sr_helpers import current_wire_scan
    from test_current_producer_wait import producer
    from test_current_scan import iso, NOW
    row, data = producer()
    data['events'].insert(0, {'id':19,'kind':'terminal_run_reserved',
        'payload':{'park_event_id':18},'created_at':iso(NOW-7300)})
    out = current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)
    f, = out['findings']
    assert f['evidence']['wait_id'] == 'producer-episode'
    assert f['variant'] == 'producer_backstop_overdue'
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []


def test_adverse_evidence_imported_before_older_origin_park_still_counts():
    from sr_helpers import current_wire_scan, assert_manual_nudge_refused, load, PLUGIN
    from test_current_producer_wait import producer
    from test_current_scan import clock, NOW, iso
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = 't_first'
    row, data = producer('deploy')
    # IDs encode arrival, timestamps encode the episode. A later-time adverse
    # receipt imported before the older park may not become healthy absence.
    data['events'][0]['id'] = 30
    data['events'][0]['created_at'] = iso(NOW-4*3600)
    row['waits'][0]['created_at'] = row['updated_at'] = iso(NOW-4*3600)
    rows = [first,row]
    details = {'t_first':first_data, row['id']:data}
    rules = ['BS-overdue-wake','BS-long-wait']
    positive = current_wire_scan(rows,details,rules,now=NOW)
    assert {f['id'] for f in positive['findings']} == set(rules)
    finding, = [f for f in positive['findings'] if f['id']=='BS-long-wait']
    data['events'].insert(0, {'id':29,'kind':'condition_met','payload':{},
                              'created_at':iso(NOW-10)})
    assert data['events'][0]['id'] < data['events'][1]['id']
    assert data['events'][0]['created_at'] > data['events'][1]['created_at']
    out = current_wire_scan(rows,details,rules,now=NOW)
    assert out['findings'] == [] and out['error_count']
    assert all(out['coverage'][rule]=='unavailable' for rule in rules)
    assert 'retired receipt' in out['refusals'][row['id']]
    assert out['_progress_snapshots'] == {}
    assert_manual_nudge_refused(load('_sr_imported_receipt_nudge',PLUGIN/'nudge.py'),finding)
    # A genuinely pre-episode lower-ID receipt is not a current completion.
    data['events'][0]['created_at'] = iso(NOW-4*3600-1)
    older = current_wire_scan(rows,details,rules,now=NOW)
    assert {f['id'] for f in older['findings']} == set(rules)
    assert all(f['fix']['commands']==[] for f in older['findings'])


@pytest.mark.parametrize('change',['valid','url','probe','too_long','no_reason'])
def test_declared_batch_checkpoint_boundary(env,monkeypatch,change):
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract, current_invalid_producer_contract
    if change == 'probe':
        current_invalid_producer_contract(original_case='test_declared_batch_checkpoint_boundary',
            predicate={'wake_check':'python3 exact_condition.py'})
        return
    spec = checkpoint_policy_spec(mode='batch', waited_s=4*3600, wake_in=3600,
        target='workstation batch containing example-revision', rationale='batch', clock_only=True)
    from test_current_scan import NOW, iso
    if change == 'url': spec['target'] = 'https://example.test/deployment'
    if change == 'too_long': spec['deadline_at'] = iso(NOW-4*3600+8*3600+1)
    if change == 'no_reason': spec['rationale'] = ''
    checkpoint_policy_contract(spec, change == 'valid', 'BS-long-wait:batch-declaration',
        original_case='test_declared_batch_checkpoint_boundary', parameters={'change':change})

def test_event_liveness_ceiling_survives_snapshot_restart():
    from sr_helpers import current_runtime_control
    from test_canonical_sources import NOW
    # Independent fresh acquisitions have no snapshot to re-anchor a run.
    for age in (5*3600, 5*3600+31*60):
        current_runtime_control(age, now=NOW+age)


@pytest.mark.parametrize('case', ['superseded_failure', 'explicit_pr_probe', 'fresh_completion', 'not_yet_overdue'])
def test_reserved_condition_negative_controls(case):
    from sr_helpers import retained_producer_history_refusal, current_wire_scan, unavailable_live_contract
    from test_current_producer_wait import producer
    from test_current_scan import NOW, iso
    events=[{'id':21,'kind':'terminal_run_reserved','payload':{'park_event_id':20},
             'created_at':iso(NOW-100)}]
    if case=='superseded_failure':
        events.extend([
            {'id':22,'kind':'wake_check_broken','payload':{},'created_at':iso(NOW-20)},
            {'id':23,'kind':'wake_check_alive','payload':{'wake_check':'python3 exact_condition.py'},
             'created_at':iso(NOW-10)}])
        retained_producer_history_refusal(events)
    elif case=='not_yet_overdue':
        row,data=producer()
        due=iso(NOW-1799)
        row['waits'][0]['wake_deadline_at']=row['metadata']['scheduled_until']=due
        data['events'][0]['payload']['wake_deadline_at']=due
        # The historical negative was protected by a terminal-run reservation.
        # That writer is retired; the earlier typed port accidentally replaced
        # it with the unrelated 1800s generic backstop grace. Preserve the exact
        # -1799 deadline, retain the saved reservation as inert history, and
        # prove the current manual observation still cannot nudge the owner.
        data['events'].extend(events)
        out=current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
        assert not out['findings'] and not out['refusals']
        # The actual recent reservation event is board activity, not current
        # reservation authority. Once that activity is quiet, saved reservation
        # history must not suppress the independent manual checkpoint diagnosis.
        data['events'][-1]['created_at'] = iso(NOW-3000)
        out=current_wire_scan([row],{row['id']:data},['BS-long-wait'],now=NOW)
        f, = out['findings']
        assert f['variant'] == 'local_checkpoint_unverified'
        assert f['evidence']['producer_state'] == 'unobserved'
        assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
        from sr_helpers import load, PLUGIN, assert_manual_nudge_refused
        mod = load('_session_repair_current_scan', PLUGIN/'current_scan.py')
        capability = mod.rule_module('producer_rules').CAPABILITIES['BS-long-wait']['contracts']['terminal_run_reservation']
        assert capability['status'] == 'retired' and 'no authority' in capability['reason']
        assert_manual_nudge_refused(load('_sr_reserved_negative_nudge', PLUGIN/'nudge.py'), f,
                                    receipt={'kind':'terminal_run_reserved','park_event_id':20})
    else:
        unavailable_live_contract('BS-long-wait:external-condition',
            original_case='test_reserved_condition_negative_controls',parameters=dict(case=case))


@pytest.mark.parametrize('case', ['down', 'auth_failed', 'mismatch', 'missing_command', 'stale', 'healthy', 'healthy_overdue'])
def test_reserved_failure_requires_fresh_command_matched_healthy_supersession(case):
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import iso, NOW
    data = {'adapter':'shell', 'state':'external_unknown', 'health':'ok',
            'consecutive_failures':0, 'observed_at':NOW-10,
            'next_due_at':NOW+290, 'every':300,
            'wake_check':'python3 exact_condition.py'}
    if case in ('down','auth_failed'):
        data.update(state='external_down',health=case,consecutive_failures=3)
    elif case=='mismatch': data['wake_check']='python3 foreign_condition.py'
    elif case=='missing_command': del data['wake_check']
    elif case=='stale': data.update(observed_at=NOW-2000,next_due_at=NOW-1700)
    park = {'wake_at':NOW-1801 if case=='healthy_overdue' else NOW+3600,
            'wake_check':'python3 exact_condition.py',
            'awaiting':{'kind':'external','ref':'existing producer'}}
    events = [
        {'id':21,'kind':'scheduled','payload':park,'created_at':iso(NOW-7200)},
        {'id':22,'kind':'terminal_run_reserved','payload':{'park_event_id':21},'created_at':iso(NOW-100)},
        {'id':23,'kind':'wake_check_broken','payload':{},'created_at':iso(NOW-20)},
        {'id':24,'kind':'external_watch','payload':data,'created_at':iso(NOW-10)}]
    # Even the formerly healthy positive cannot supersede a failure now: that
    # receipt/reservation producer is retired. Every original case remains an
    # explicit refusal, with an independent typed-backstop positive control.
    result = retained_producer_history_refusal(events)
    assert any('retired receipt' in e['error'] for e in result['errors'])


@pytest.mark.parametrize('field', ['observed_at', 'every', 'next_due_at', 'check_every'])
@pytest.mark.parametrize('value', [10**400, float('inf'), float('nan')])
def test_reserved_receipt_invalid_numbers_keep_overdue_investigation(field, value):
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import iso, NOW
    # Contract replacement: _reserved_for and its healthy-receipt writer are
    # retired, not a current manual-investigation variant. Keep every original
    # field/value as untrusted retained history. NaN/inf invalidate acquisition;
    # finite huge values still cannot qualify the retired receipt mechanism.
    park = {'awaiting':{'kind':'external','ref':'existing producer'},
            'wake_at':NOW-1801, 'check_every':value if field=='check_every' else 300}
    data = {'adapter':'shell', 'state':'external_unknown', 'health':'ok',
            'consecutive_failures':0, 'observed_at':NOW-10,
            'next_due_at':NOW+290, 'every':300,
            'wake_check':'python3 exact_condition.py'}
    kind = 'wake_check_alive' if field=='check_every' else 'external_watch'
    if field!='check_every': data[field] = value
    events = [
        {'id':21,'kind':'scheduled','payload':park,'created_at':iso(NOW-7200)},
        {'id':22,'kind':'terminal_run_reserved','payload':{'park_event_id':21},'created_at':iso(NOW-100)},
        {'id':23,'kind':kind,'payload':data,'created_at':iso(NOW-10)}]
    result = retained_producer_history_refusal(events)
    assert any('non-finite' in e['error'] or 'retired receipt' in e['error']
               for e in result['errors'])


def test_core_shaped_commandless_shell_receipt_does_not_supersede_reserved_failure():
    import importlib.util
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import iso, NOW
    # There is no current note_probe producer to invoke. This is an explicitly
    # retained receipt-shape replay, not a synthetic replacement writer.
    assert importlib.util.find_spec('hermes_cli.kanban_external_watch') is None
    receipt = {'adapter':'shell', 'health':'ok', 'state':'external_unknown',
               'observed_at':NOW-10,'next_due_at':NOW+290,'every':300,
               'consecutive_failures':0}
    assert not receipt.get('wake_check') and not receipt.get('_wake_episode_v1')
    result = retained_producer_history_refusal([
        {'id':21,'kind':'terminal_run_reserved','payload':{'park_event_id':20},'created_at':iso(NOW-100)},
        {'id':22,'kind':'wake_check_broken','payload':{},'created_at':iso(NOW-20)},
        {'id':23,'kind':'external_watch','payload':receipt,'created_at':iso(NOW-10)}])
    assert any('retired receipt' in e['error'] for e in result['errors'])
