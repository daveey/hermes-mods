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
def test_pr_terminal_is_not_a_custom_probe_result(kind):
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_pr_terminal_is_not_a_custom_probe_result', parameters=dict(kind=kind))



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
def test_ready_age_fenced_by_new_wake_even_when_ready_since_old(recent, wake):
    from sr_helpers import current_wire_scan
    from test_current_scan import NOW, detail, iso
    from test_canonical_sources import card
    from test_current_ready_chain import admission
    row = card(status='ready',updated_at=iso(NOW-7200),
               admission_hold=admission('t_owned',NOW))
    at = NOW-(10 if recent else 4000)
    data = detail(row,events=[{'id':20,'kind':wake,'payload':{},'created_at':iso(at)}])
    out = current_wire_scan([row],{row['id']:data},['BS-ready-worker-free'],now=NOW)
    assert out['coverage']['BS-ready-worker-free'] == 'partial' and not out['refusals']
    assert bool(out['findings']) != recent
    if not recent:
        finding, = out['findings']
        assert finding['variant']=='pending_claim_observation'
        assert finding['evidence']['claim_eligibility']=='unknown'
        assert finding['fix']['commands']==[]

@pytest.mark.parametrize('new_status', ['running','scheduled'])
def test_stale_ready_object_does_not_describe_current_executor(new_status):
    import copy
    from sr_helpers import current_wire_scan
    from test_current_scan import NOW, detail, iso
    from test_canonical_sources import card
    from test_current_ready_chain import admission
    row = card(status='ready',updated_at=iso(NOW-7200))
    if 'ready'=='ready': row['admission_hold']=admission('t_owned',NOW)
    data = detail(row,events=[{'id':20,'kind':'card.review_requested','payload':{},'created_at':iso(NOW-7200)}])
    baseline=current_wire_scan([row],{row['id']:data},['BS-ready-worker-free'],now=NOW)
    assert baseline['findings']
    changed=copy.deepcopy(data)
    changed['card']['status']=new_status
    out=current_wire_scan([row],{row['id']:changed},['BS-ready-worker-free'],now=NOW)
    assert out['findings']==[] and out['error_count']
    assert out['coverage']['BS-ready-worker-free']=='unavailable'
    assert out['_progress_snapshots']=={}

@pytest.mark.parametrize('new_status', ['scheduled','running'])
def test_stale_review_object_does_not_restart_parked_reviewer(new_status):
    import copy
    from sr_helpers import current_wire_scan
    from test_current_scan import NOW, detail, iso
    from test_canonical_sources import card
    from test_current_ready_chain import admission
    row = card(status='review',updated_at=iso(NOW-7200))
    if 'review'=='ready': row['admission_hold']=admission('t_owned',NOW)
    data = detail(row,events=[{'id':20,'kind':'card.review_requested','payload':{},'created_at':iso(NOW-7200)}])
    baseline=current_wire_scan([row],{row['id']:data},['BS-review-no-reviewer'],now=NOW)
    assert baseline['findings']
    changed=copy.deepcopy(data)
    changed['card']['status']=new_status
    out=current_wire_scan([row],{row['id']:changed},['BS-review-no-reviewer'],now=NOW)
    assert out['findings']==[] and out['error_count']
    assert out['coverage']['BS-review-no-reviewer']=='unavailable'
    assert out['_progress_snapshots']=={}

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
def test_running_successor_not_diagnosed_from_idle_task_pointer(rule, status):
    from sr_helpers import current_wire_scan
    from test_current_scan import NOW, running
    row, data = running()
    row.update(status=status,current_run_id=None,lease_owner=None,
               lease_expires_at=None,last_heartbeat_at=None)
    if status=='ready':
        from test_current_ready_chain import admission
        row['admission_hold']=admission(row['id'],NOW)
    selected={'rule_ready_worker_free':'BS-ready-worker-free',
              'rule_review_no_reviewer':'BS-review-no-reviewer'}[rule]
    out=current_wire_scan([row],{row['id']:data},[selected],now=NOW)
    assert out['findings']==[]
    assert out['refusals'][row['id']]=='history_execution_owned'
    assert out['_progress_snapshots']=={}
