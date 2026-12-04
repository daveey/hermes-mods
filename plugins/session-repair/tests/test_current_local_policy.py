"""Owned local-policy integration; never changes CP condition predicates."""
import copy
import pytest


@pytest.fixture
def current():
    pytest.importorskip('hermes_cli.control_plane')
    from sr_helpers import current_wire_scan, unmatched_target_case
    from test_current_scan import NOW, iso
    return current_wire_scan, unmatched_target_case, NOW, iso


@pytest.mark.parametrize('status', ['ready', 'triage', 'scheduled'])
@pytest.mark.parametrize('waited,quiet,expected', [
    (14399, 8000, False), (14400, 3600, True), (14401, 3599, False), (14401, 3601, True)])
def test_unmatched_target_preserves_original_independent_age_bounds(current, status, waited, quiet, expected):
    scan, case, now, _ = current
    rows, ds = case(status=status, waited_s=waited, quiet_s=quiet)
    before = copy.deepcopy(rows[0]['waits'][0]['predicate'])
    out = scan(rows, ds, ['BS-long-wait'], now=now)
    assert bool(out['findings']) is expected
    assert out['refusals'] == ({'t_target':'scheduled_without_typed_wait'} if status == 'scheduled' else {})
    assert rows[0]['waits'][0]['predicate'] == before == {'card_id':'t_target'}
    if expected:
        f, = out['findings']
        assert f['variant'] == 'unmatched_target_quiet'
        assert f['evidence']['producer_state'] == 'unmatched'
        assert f['evidence']['condition_satisfied'] is False
        assert f['fix']['commands'] == []
        from sr_helpers import load, PLUGIN, assert_manual_nudge_refused
        assert_manual_nudge_refused(load('_sr_local_policy_nudge', PLUGIN/'nudge.py'), f)


@pytest.mark.parametrize('side', [0, 1])
@pytest.mark.parametrize('guard', ['hold','budget','breaker','dependency','admission','decision','lease','expiry','stop','spend','running_history'])
def test_unmatched_target_preserves_both_sides_authority_guards(current, side, guard):
    scan, case, now, iso = current
    rows, ds = case()
    baseline = scan(rows, ds, ['BS-long-wait'], now=now)
    assert len(baseline['findings']) == 1
    row = rows[side]
    if guard == 'hold': row['holds'] = [{'kind':'human_decision','clear_authority':'human'}]
    if guard == 'budget': row['budget']['exceeded'] = True
    if guard == 'breaker': row['circuit_breaker']['tripped'] = True
    if guard == 'dependency':
        row['unmet_dependencies'] = 1
        ds[row['id']]['dependencies'] = ['t_other']
    if guard == 'admission': row['admission_hold'] = {'pending_worker_claim':True}
    if guard == 'decision': row['blocking_question'] = 'approval?'
    if guard == 'lease': row['lease_owner'] = 'worker'
    if guard == 'expiry': row['lease_expires_at'] = iso(now-100)
    if guard == 'stop': row['metadata']['no_followup'] = True
    if guard == 'spend': row['metadata']['spend'] = {'approved':False}
    if guard == 'running_history':
        ds[row['id']]['runs'] = [{'id':'unowned-run','status':'running','worker_id':'worker',
            'started_at':iso(now-20000),'last_heartbeat_at':iso(now-10),
            'lease_expires_at':iso(now+600),'ended_at':None}]
    out = scan(rows, ds, ['BS-long-wait'], now=now)
    assert out['findings'] == [] and (out['refusals'] or out['error_count'])
    assert out['_progress_snapshots'] == {}


@pytest.mark.parametrize('offset,expected', [(1,False),(0,True),(-600,True)])
def test_unmatched_target_exact_clock_is_pacing_only_until_due(current, offset, expected):
    scan, case, now, _ = current
    rows, ds = case(status='scheduled', wake_in=offset)
    out = scan(rows, ds, ['BS-long-wait'], now=now)
    assert bool(out['findings']) is expected
    if expected:
        assert out['findings'][0]['evidence']['condition_satisfied'] is False


@pytest.mark.parametrize('predicate', [{'until_statuses':['review']}, {'from_statuses':['ready']}])
def test_unmatched_investigation_does_not_replace_explicit_cp_predicate(current, predicate):
    scan, case, now, _ = current
    rows, ds = case(status='ready')
    rows[0]['waits'][0]['predicate'].update(predicate)
    rows[0]['metadata']['wake_on_card'] = copy.deepcopy(rows[0]['waits'][0]['predicate'])
    assert scan(rows, ds, ['BS-long-wait'], now=now)['findings'] == []


@pytest.mark.parametrize('change', ['foreign','history','future','missing_event','new_lease','predicate','deadline','failure'])
def test_unmatched_target_bad_acquisition_discards_positive_prefix(current, change):
    scan, case, now, iso = current
    from test_current_scan import clock
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = 't_first'
    rows, ds = case()
    rows.insert(0, first)
    ds['t_first'] = first_data
    rules = ['BS-overdue-wake','BS-long-wait']
    positive = scan(rows, ds, rules, now=now)
    assert {f['id'] for f in positive['findings']} == set(rules)
    target = rows[2]
    failure = None
    if change == 'foreign': target['owning_session_id'] = 'foreign'
    if change == 'history': ds['t_target']['runs_complete'] = False
    if change == 'future': target['updated_at'] = iso(now+1)
    if change == 'missing_event': ds['t_owned']['events'].clear()
    if change == 'new_lease': ds['t_owned']['events'].append({'id':30,'kind':'lease.claimed','payload':{},'created_at':iso(now-15000)})
    if change == 'predicate': rows[1]['waits'][0]['predicate']['card_id'] = 't_other'
    if change == 'deadline': ds['t_owned']['events'][0]['payload']['wake_deadline_at'] = iso(now+86401)
    if change == 'failure': failure = {'/v1/cards/t_target':503}
    out = scan(rows, ds, rules, now=now, failures=failure)
    assert out['findings'] == [] and out['error_count']
    assert all(out['coverage'][r] == 'unavailable' for r in rules)


@pytest.mark.parametrize('rules', [None, ['BS-overdue-wake','BS-long-wait']])
def test_scheduled_target_without_wait_is_not_a_whole_scan_acquisition_failure(current, rules):
    scan, case, now, _ = current
    from test_current_scan import clock
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = 't_first'
    rows, ds = case(status='scheduled')
    rows.insert(0, first)
    ds['t_first'] = first_data
    if rules is None:
        from sr_helpers import load, PLUGIN
        rules = load('_sr_default_policy_rules', PLUGIN/'scan.py').RULES
    out = scan(rows, ds, rules, now=now)
    assert {f['card'] for f in out['findings']} == {'t_first','t_owned'}
    assert 'scheduled_without_typed_wait' in out['refusals']['t_target'].split('; ')
    assert out['coverage']['BS-long-wait'] == 'partial'
    assert not any(x['where'].startswith('canonical rule') for x in out['errors'])


@pytest.mark.parametrize('guard', ['hold','budget','breaker','dependency','admission','decision','lease','expiry','stop','spend','adverse','new_lease','recent','unqualified_history'])
def test_local_checkpoint_adapter_keeps_all_guards(current, guard):
    scan, _, now, iso = current
    from sr_helpers import current_deploy_checkpoint
    row, ds = current_deploy_checkpoint(wake_in=0)
    assert len(scan([row], {row['id']:ds}, ['BS-long-wait'], now=now)['findings']) == 1
    if guard == 'hold': row['holds'] = [{'kind':'human_decision'}]
    if guard == 'budget': row['budget']['exceeded'] = True
    if guard == 'breaker': row['circuit_breaker']['tripped'] = True
    if guard == 'dependency':
        row['unmet_dependencies'] = 1
        ds['dependencies'] = ['t_other']
    if guard == 'admission': row['admission_hold'] = {'pending_worker_claim':True}
    if guard == 'decision': row['blocking_question'] = 'approval?'
    if guard == 'lease': row['lease_owner'] = 'worker'
    if guard == 'expiry': row['lease_expires_at'] = iso(now-100)
    if guard == 'stop': row['metadata']['no_followup'] = True
    if guard == 'spend': row['metadata']['spend'] = {'approved':False}
    if guard == 'adverse': ds['events'].append({'id':21,'kind':'condition_met','payload':{},'created_at':iso(now-10)})
    if guard == 'new_lease': ds['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(now-10)})
    if guard == 'recent': row['updated_at'] = iso(now-10)
    if guard == 'unqualified_history': ds['runs_complete'] = False
    out = scan([row], {row['id']:ds}, ['BS-long-wait'], now=now)
    assert out['findings'] == []
    if guard != 'recent': assert out['refusals'] or out['error_count']


@pytest.fixture
def policy():
    from datetime import datetime, timezone
    from sr_helpers import load, PLUGIN
    mod = load('_session_repair_current_scan', PLUGIN/'current_scan.py')
    now = datetime(2026, 11, 20, tzinfo=timezone.utc).timestamp()
    def iso(at): return datetime.fromtimestamp(at, timezone.utc).isoformat()
    def spec(mode='short', *, elapsed=3000, duration=3600, kind='deploy'):
        at = now-elapsed
        return {'mode':mode, 'kind':kind, 'target':'opaque-rollout',
            'episode_at':iso(at), 'deadline_at':iso(at+duration), 'note':'owner note',
            'rationale':'independently observed rationale', 'clock_only':mode == 'batch',
            'observed_at':iso(at) if mode == 'window' else None,
            'window_state':'blocked' if mode == 'window' else None}
    return mod, spec, now, iso


@pytest.mark.parametrize('mode,cap', [('short',7200),('batch',28800),('window',86400)])
@pytest.mark.parametrize('delta,expected', [(0,True),(1,False)])
def test_original_local_policy_caps_are_preserved_as_pure_rules_not_acquisition(policy, mode, cap, delta, expected):
    mod, spec, now, _ = policy
    assert mod.checkpoint_pacing(spec(mode, duration=cap+delta), now) is expected


@pytest.mark.parametrize('mode', ['short','batch','window'])
@pytest.mark.parametrize('delta,expected', [(1,True),(0,False),(-1,False)])
def test_local_policy_due_now_boundary_is_not_1800_second_grace(policy, mode, delta, expected):
    mod, spec, now, _ = policy
    assert mod.checkpoint_pacing(spec(mode, duration=3000+delta), now) is expected


@pytest.mark.parametrize('offset,expected', [(0,True),(-900,True),(-901,False),(1,False)])
def test_window_observed_at_is_independent_from_wait_creation(policy, offset, expected):
    mod, spec, now, iso = policy
    s = spec('window')
    s['observed_at'] = iso(mod.stamp(s['episode_at'])+offset)
    assert mod.checkpoint_pacing(s, now) is expected


@pytest.mark.parametrize('mode,kind', [('batch','deploy'),('window','deploy'),('short','ci')])
def test_note_cannot_fabricate_independent_rationale(policy, mode, kind):
    mod, spec, now, _ = policy
    s = spec(mode, kind=kind)
    s['rationale'] = None
    assert mod.checkpoint_pacing(s, now) is False


@pytest.mark.parametrize('change', ['extra','missing','bool_time','nozone','future','backwards','bad_flag','bad_note'])
def test_policy_evidence_shape_is_machine_checked(policy, change):
    mod, spec, now, iso = policy
    s = spec()
    if change == 'extra': s['automatic_wake'] = True
    if change == 'missing': del s['rationale']
    if change == 'bool_time': s['episode_at'] = True
    if change == 'nozone': s['episode_at'] = '2026-11-19T23:00:00'
    if change == 'future': s['episode_at'] = iso(now+1)
    if change == 'backwards': s['deadline_at'] = iso(now-5000)
    if change == 'bad_flag': s['clock_only'] = 1
    if change == 'bad_note': s['note'] = {'rationale':'not a string'}
    with pytest.raises(mod.EvidenceUnavailable): mod.checkpoint_pacing(s, now)


@pytest.mark.parametrize('path', ['batch-declaration','deploy-window-observation','local-ci-rationale','legacy-prose-target','resource-target'])
def test_each_unacquired_annotation_or_identity_refuses_without_io(path):
    from sr_helpers import unavailable_live_contract
    unavailable_live_contract('BS-long-wait:'+path,
        original_case='test_each_unacquired_annotation_or_identity_refuses_without_io')


@pytest.mark.parametrize('kind', ['ci','deploy'])
@pytest.mark.parametrize('offset,expected', [(1,False),(0,True),(-600,True)])
def test_actual_wire_checkpoint_due_now_and_600_second_boundary(current, kind, offset, expected):
    scan, _, now, iso = current
    from sr_helpers import current_deploy_checkpoint
    row, ds = current_deploy_checkpoint(waited_s=3300, wake_in=offset)
    if kind == 'ci':
        row['waits'][0]['kind'] = row['metadata']['wait']['kind'] = kind
        ds['events'][0]['payload']['kind'] = kind
    out = scan([row], {row['id']:ds}, ['BS-long-wait'], now=now)
    assert bool(out['findings']) is expected
    if expected:
        f, = out['findings']
        assert f['variant'] == 'local_checkpoint_unverified'
        assert f['evidence']['producer_state'] == 'unobserved'
        assert f['evidence']['condition_satisfied'] is False and f['fix']['commands'] == []
