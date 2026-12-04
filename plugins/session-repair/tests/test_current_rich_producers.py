"""Finite rich producer contract tests; parent owns scanner wiring.

Core cases cross the authenticated loopback GET boundary, not a legacy store.
Retirement/load tests also execute without core.
"""
import copy
import importlib.util
import sys
from pathlib import Path
import pytest

PLUGIN = Path(__file__).resolve().parents[1]


def rules():
    name = '_session_repair_producer_rules_test'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, PLUGIN / 'producer_rules.py')
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


@pytest.mark.parametrize('path', ['healthy_future_park', '_healthy_park_receipt',
    'healthy_widened_ci_wait', 'healthy_live_producer.external_watch', 'terminal_run_reservation'])
def test_each_retired_receipt_has_named_no_authority_contract(path):
    r = rules()
    capability = r.CAPABILITIES['BS-long-wait']['contracts'][path]
    assert capability['status'] == 'retired' and capability['reason']
    class NoIO:
        def __getattr__(self, name):
            raise AssertionError('retired selection must not acquire or mutate source: ' + name)
    assert r.diagnose(NoIO(), NoIO(), {'OTHER'}, 0) == ([], None)
    assert 'no authority' in capability['reason']


def test_lazy_import_does_not_import_core_or_legacy_scan():
    import subprocess
    result = subprocess.run([sys.executable, '-I', '-c',
        'import runpy,sys; runpy.run_path(sys.argv[1]); '
        'assert not any(n.startswith(("hermes_cli", "persistence")) for n in sys.modules)',
        str(PLUGIN / 'producer_rules.py')], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def api():
    pytest.importorskip('hermes_cli.control_plane')
    from test_canonical_sources import C, card, wire, NOW
    from test_current_scan import detail, iso
    def case(kind='github_run', *, due_s=3600):
        w = {'id':'rich-wait', 'card_id':'t_owned', 'state':'waiting', 'kind':kind,
             'target':'example/repository:42', 'target_card_id':None, 'repo':'example/repository',
             'pr_number':None, 'git_sha':None, 'gh_run_id':42, 'probe_name':None,
             'wake_deadline_at':iso(NOW-due_s), 'created_at':iso(NOW-7200),
             'predicate':{}, 'note':'bounded observation'}
        if kind == 'github_pr_checks': w.update(target='example/repository#42', pr_number=42, gh_run_id=None)
        if kind == 'merge_queue': w.update(target='example/repository#42', pr_number=42, gh_run_id=None)
        if kind in ('release_sha','git_ancestor'): w.update(target='example/repository@'+'a'*40, git_sha='a'*40, gh_run_id=None)
        if kind == 'named_probe': w.update(target='example-probe', probe_name='example-probe', repo=None, gh_run_id=None)
        if kind in ('ci','deploy'): w.update(target='example-job', repo=None, gh_run_id=None)
        row = card(waits=[w], updated_at=w['created_at'], metadata={'aurora_native':True,
            'scheduled_until':w['wake_deadline_at'], 'schedule_reason':w['note'],
            'wait':{'kind':kind, 'target':w['target']}})
        ev = {'id':20,'kind':'card.wait_created','created_at':w['created_at'],
              'payload':{'wait_id':w['id'], 'kind':kind, 'card_status':'scheduled',
              **{k:w[k] for k in ('wake_deadline_at','target_card_id','repo','pr_number','git_sha','gh_run_id','probe_name')}}}
        return [row], {'t_owned':detail(row, events=[ev])}
    def run(rows, ds, *, budget=20, clock=None):
        with wire(copy.deepcopy(rows), details=copy.deepcopy(ds)) as (client, requests):
            with C.CanonicalSources({'owned'},client=client,clock=lambda:NOW, detail_budget=budget) as source:
                source.load()
                e = source.detail('t_owned')
                out = rules().diagnose(e,source,{'BS-long-wait'},NOW,clock=clock) if e else ([], 'source_unavailable')
                assert all(q[0]=='GET' and q[3]=='Bearer fixture-token' for q in requests)
                return out
    return case, run, card, detail, iso, NOW


@pytest.mark.parametrize('kind',['ci','deploy','github_run','github_pr_checks','merge_queue','release_sha','git_ancestor','named_probe'])
def test_real_typed_kinds_are_partial_unobserved_backstops_not_completion(api, kind):
    case, run, *_ = api
    rows, ds = case(kind)
    found, why = run(rows,ds)
    assert why is None
    f, = found
    assert f['id']=='BS-long-wait' and f['evidence']['producer_state']=='unobserved'
    assert f['fix']['commands']==[] and f['variant']=='producer_backstop_overdue'


@pytest.mark.parametrize('kind',['ci','deploy','github_run','github_pr_checks','merge_queue','release_sha','git_ancestor','named_probe'])
def test_future_deadline_is_pacing_not_health_or_completion(api, kind):
    case, run, *_ = api
    rows, ds = case(kind,due_s=-3600)
    assert run(rows,ds)==([],None)


@pytest.mark.parametrize('guard',['hold','budget','breaker','dependency','admission','decision','lease','stop','spend'])
def test_rich_wait_preserves_every_authority_guard(api,guard):
    case, run, *_ = api
    rows,ds=case()
    row=rows[0]
    if guard=='hold': row['holds']=[{'kind':'shared_wall'}]
    if guard=='budget': row['budget']['exceeded']=True
    if guard=='breaker': row['circuit_breaker']['tripped']=True
    if guard=='dependency': row['unmet_dependencies']=1
    if guard=='admission': row['admission_hold']={'pending_worker_claim':True}
    if guard=='decision': row['blocking_question']='approval?'
    if guard=='lease': row['current_run_id']='new-run'
    if guard=='stop': row['metadata']['no_followup']=True
    if guard=='spend': row['metadata']['spend']={'approved':False}
    found,why=run(rows,ds)
    assert not found and why


@pytest.mark.parametrize('change',['predicate','shell','foreign_event','new_lease','new_admission','satisfied','missing_target','bad_id','extra_target','unknown_metadata','changed_deadline','retired_receipt','widened_receipt','reservation'])
def test_unsupported_rich_semantics_never_become_negative_observations(api,change):
    case,run,_,_,iso,now=api
    rows,ds=case()
    row=rows[0]; w=row['waits'][0]; ev=ds['t_owned']['events'][0]
    if change=='predicate': w['predicate']={'opaque':True}
    if change=='shell': w['predicate']={'wake_check':'touch forbidden'}
    if change=='foreign_event': ev['payload']['wait_id']='foreign'
    if change=='new_lease': ds['t_owned']['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(now-100)})
    if change=='new_admission': ds['t_owned']['runs'].append({'id':'r','status':'done','started_at':iso(now-200),'ended_at':iso(now-100),'last_heartbeat_at':iso(now-150),'lease_expires_at':iso(now-60)})
    if change=='satisfied': w['satisfied_at']=iso(now-100)
    if change=='missing_target': w['gh_run_id']=None
    if change=='bad_id': w['gh_run_id']=True
    if change=='extra_target': w['probe_name']='foreign'
    if change=='unknown_metadata': row['metadata']['unknown_authority']=True
    if change=='changed_deadline': row['metadata']['scheduled_until']=iso(now-9999)
    if change=='retired_receipt': ds['t_owned']['events'].append({'id':21,'kind':'external_watch','payload':{'health':'ok'},'created_at':iso(now-4000)})
    if change=='widened_receipt': ds['t_owned']['events'].append({'id':21,'kind':'ci_wait_widened','payload':{},'created_at':iso(now-4000)})
    if change=='reservation': row['metadata']['terminal_run_reserved']=True
    found,why=run(rows,ds)
    assert not found and why


@pytest.mark.parametrize('age,expected',[(1799,False),(1800,True),(1801,True)])
def test_backstop_grace_is_not_completion_grace(api,age,expected):
    case,run,*_=api
    rows,ds=case(due_s=age)
    found,why=run(rows,ds)
    assert why is None and bool(found)==expected


def test_recent_comment_resets_quiet_grace(api):
    case,run,_,_,iso,now=api
    rows,ds=case()
    ds['t_owned']['comments']=[{'id':1,'author':'agent','author_kind':'agent','body':'report','created_at':iso(now-1)}]
    assert run(rows,ds)==([],None)


@pytest.mark.parametrize('predicate,status,expected', [
    ({},'done',True), ({'until_statuses':['review']},'review',True),
    ({'until_statuses':['review']},'done',False),
    ({'from_statuses':['blocked']},'ready',True),
    ({'from_statuses':['blocked']},'blocked',False),
    ({'until_statuses':['review'],'from_statuses':['review']},'review',True),
    ({'until_statuses':[],'from_statuses':['blocked']},'ready',True),
    ({},'cancelled',True), ({},'ready',False)])
def test_current_card_level_predicate_not_generic_completion(api,predicate,status,expected):
    _,run,*_=api
    from test_current_card_wait import case
    rows,ds=case(status=status)
    if status=='blocked': rows[1]['block_kind']='dependency'
    w=rows[0]['waits'][0]
    w['predicate'].update(predicate)
    rows[0]['metadata']['wake_on_card']=copy.deepcopy(w['predicate'])
    found,why=run(rows,ds)
    assert why is None and bool(found)==expected
    if found:
        assert found[0]['variant']=='card_condition_observed'
        assert found[0]['evidence']['producer_state']=='condition_observed'
        assert found[0]['fix']['commands']==[]


@pytest.mark.parametrize('age,expected',[(599,False),(600,True),(601,True)])
@pytest.mark.parametrize('anchor',['completion','wait','target_activity','waiter_activity'])
def test_card_condition_grace_uses_all_current_activity(api,age,expected,anchor):
    _,run,_,_,iso,now=api
    from test_current_card_wait import case
    rows,ds=case(done_s=1200)
    if anchor=='completion': rows[1]['completed_at']=iso(now-age)
    if anchor=='target_activity': rows[1]['updated_at']=iso(now-age)
    if anchor=='waiter_activity': rows[0]['updated_at']=iso(now-age)
    if anchor=='wait':
        rows[0]['waits'][0]['created_at']=iso(now-age)
        ds['t_owned']['events'][0]['created_at']=iso(now-age)
    found,why=run(rows,ds)
    assert why is None and bool(found)==expected


@pytest.mark.parametrize('guard',['hold','budget','breaker','dependency','admission','decision','lease','stop','spend'])
def test_independent_target_keeps_all_custody_fences(api,guard):
    _,run,*_=api
    from test_current_card_wait import case
    rows,ds=case()
    row=rows[1]
    if guard=='hold': row['holds']=[{'kind':'shared_wall'}]
    if guard=='budget': row['budget']['exceeded']=True
    if guard=='breaker': row['circuit_breaker']['tripped']=True
    if guard=='dependency': row['unmet_dependencies']=1
    if guard=='admission': row['admission_hold']={'pending_worker_claim':True}
    if guard=='decision': row['blocking_question']='approval?'
    if guard=='lease': row['current_run_id']='new-run'
    if guard=='stop': row['metadata']['no_followup']=True
    if guard=='spend': row['metadata']['spend']={'approved':False}
    found,why=run(rows,ds)
    assert not found and why


@pytest.mark.parametrize('change',['valid','expired','heartbeat','worker','run_id','held','matches'])
def test_actual_target_running_custody_is_not_status_alone(api,change):
    _,run,_,_,iso,now=api
    from test_current_card_wait import case
    rows,ds=case(status='running')
    t=rows[1]
    t.update(current_run_id='r1',lease_owner='worker',lease_expires_at=iso(now+60),last_heartbeat_at=iso(now-5))
    r={'id':'r1','worker_id':'worker','status':'running','started_at':iso(now-7200),
       'ended_at':None,'last_heartbeat_at':t['last_heartbeat_at'],'lease_expires_at':t['lease_expires_at']}
    ds['t_target']['runs']=[r]
    if change=='expired': t['lease_expires_at']=r['lease_expires_at']=iso(now-1)
    if change=='heartbeat': t['last_heartbeat_at']=r['last_heartbeat_at']=iso(now-301)
    if change=='worker': r['worker_id']='foreign'
    if change=='run_id': t['current_run_id']='other'
    if change=='held': t['holds']=[{'kind':'shared_wall'}]
    if change=='matches':
        rows[0]['waits'][0]['predicate']['until_statuses']=['running']
        rows[0]['metadata']['wake_on_card']=copy.deepcopy(rows[0]['waits'][0]['predicate'])
    found,why=run(rows,ds)
    assert not found
    assert (why is None)==(change=='valid')


@pytest.mark.parametrize('change',['future','overdue','held','new_lease'])
def test_producer_future_clock_park_is_pacing_only(api,change):
    _,run,_,_,iso,now=api
    from test_current_card_wait import case
    from test_current_scan import clock
    rows,ds=case(status='scheduled')
    row,d=clock()
    row['id']='t_target'; w=row['waits'][0]; w['card_id']='t_target'
    w['wake_deadline_at']=iso(now+3600 if change!='overdue' else now-1)
    row['metadata']['scheduled_until']=w['wake_deadline_at']
    d['events'][0]['payload']['wake_deadline_at']=w['wake_deadline_at']
    rows[1]=row; ds['t_target']=d
    if change=='held': row['holds']=[{'kind':'shared_wall'}]
    if change=='new_lease': d['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(now-100)})
    found,why=run(rows,ds)
    assert not found and (why is None)==(change=='future')


@pytest.mark.parametrize('mode',['budget','foreign','incomplete','stale','rollback'])
def test_source_qualification_and_post_target_clock_cannot_be_waived(api,mode):
    _,run,_,_,_,now=api
    from test_current_card_wait import case
    rows,ds=case()
    if mode=='foreign': rows[1]['owning_session_id']='foreign'
    if mode=='incomplete': ds['t_target']['runs_complete']=False
    found,why=run(rows,ds,budget=1 if mode=='budget' else 20,
        clock=(lambda:now+31) if mode=='stale' else (lambda:now-1) if mode=='rollback' else None)
    assert not found and why

@pytest.mark.parametrize('event_kind',['external_watch','wake_check_alive','wake_check_broken',
    'wake_check_lost','wake_check_stale','condition_met','ci_wait_widened'])
def test_each_absent_receipt_writer_has_no_current_health_or_completion_authority(api,event_kind):
    case,run,_,_,iso,now=api
    rows,ds=case(due_s=-3600)
    ds['t_owned']['events'].append({'id':21,'kind':event_kind,'created_at':iso(now-4000),
        'payload':{'health':'ok','state':'external_running','observed_at':now-4000,'consecutive_failures':0}})
    found,why=run(rows,ds)
    assert not found and 'retired receipt' in why


@pytest.mark.parametrize('field',['wait','event'])
def test_actual_postgresql_timestamp_precision_is_not_an_episode_change(api,field):
    case,run,*_=api
    rows,ds=case()
    # PostgreSQL JSON elides trailing fractional zeroes; event JSON uses Python.
    if field=='wait': rows[0]['waits'][0]['wake_deadline_at']=rows[0]['waits'][0]['wake_deadline_at'].replace('+00:00','.000000+00:00')
    else: ds['t_owned']['events'][0]['payload']['wake_deadline_at']=ds['t_owned']['events'][0]['payload']['wake_deadline_at'].replace('+00:00','.000000+00:00')
    found,why=run(rows,ds)
    assert found and why is None and found[0]['fix']['commands']==[]


@pytest.mark.parametrize('branch',['main','release/example'])
def test_current_git_ancestor_branch_is_targeting_not_probe_execution(api,branch):
    case,run,*_=api
    rows,ds=case('git_ancestor')
    rows[0]['waits'][0]['predicate']={'branch':branch}
    found,why=run(rows,ds)
    assert why is None and found[0]['evidence']['predicate']=={'branch':branch}
    assert found[0]['evidence']['producer_state']=='unobserved'


def test_projected_human_target_is_not_unowned_predicate_authority(api):
    _,run,*_=api
    from test_current_card_wait import case
    rows,ds=case(status='blocked')
    rows[1]['block_kind']='human'
    rows[0]['waits'][0]['predicate']['until_statuses']=['blocked']
    rows[0]['metadata']['wake_on_card']=copy.deepcopy(rows[0]['waits'][0]['predicate'])
    found,why=run(rows,ds)
    assert not found and why=='producer_block_owned_or_uninterpreted'

@pytest.mark.parametrize('kind',['github_run','github_pr_checks','merge_queue','release_sha','git_ancestor','named_probe'])
def test_typed_identity_does_not_require_optional_opaque_target_label(api,kind):
    case,run,*_=api
    rows,ds=case(kind)
    rows[0]['waits'][0]['target']=None
    rows[0]['metadata']['wait']={'kind':kind}
    found,why=run(rows,ds)
    assert found and why is None
    assert found[0]['evidence']['typed_target']


@pytest.mark.parametrize('label',[None,'opaque display label'])
def test_card_identity_comes_from_typed_target_not_display_label(api,label):
    _,run,*_=api
    from test_current_card_wait import case
    rows,ds=case()
    rows[0]['waits'][0]['target']=label
    rows[0]['metadata']['wait']={'kind':'card_state'}
    if label: rows[0]['metadata']['wait']['target']=label
    found,why=run(rows,ds)
    assert why is None and found[0]['evidence']['target']=='t_target'
