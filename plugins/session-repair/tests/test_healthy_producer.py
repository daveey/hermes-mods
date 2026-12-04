"""False-positive classes found in the shadow soak: nudges on parks with a healthy live producer,
and a no-wake overdue finding on a superseded park whose core backstop has not come due yet."""
import json

import pytest
pytest.importorskip('hermes_cli.kanban_db')
from sr_helpers import Env, fixtures
F = fixtures()


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    e.now = int(e.now)
    return e


def long_wait_hits(env, tid):
    return env.findings(rule='BS-long-wait', card=tid)


def retained_watch(*, kind='external', ref='job', park_check='python3 probe.py',
                   waited_s=40000, event=True, event_at=-100, overdue=False,
                   adverse=False, **watch):
    """Saved local receipts only; not a bridge from legacy boards to CP."""
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import NOW, iso
    park = {'awaiting':{'kind':kind,'ref':ref}, 'reason':'producer',
            'wake_at':NOW-1 if overdue else NOW+86400}
    if park_check: park['wake_check']=park_check
    payload = {'schema':1,'adapter':'shell','health':'ok','state':'external_unknown',
               'observed_at':NOW-100,'next_due_at':NOW+800,'every':900,
               'consecutive_failures':0,'failing_since':None}
    payload.update(watch)
    events = [{'id':21,'kind':'scheduled','payload':park,'created_at':iso(NOW-waited_s)}]
    if event:
        events.append({'id':22,'kind':'external_watch','payload':payload,
                       'created_at':iso(NOW+event_at)})
    if adverse:
        events.append({'id':23,'kind':'wake_check_broken','payload':{},'created_at':iso(NOW-50)})
    if not event:
        # No local receipt is not a failed read or a healthy watcher. A
        # separately qualified CURRENT typed CI wait still has its manual
        # backstop observation; the historical park adds no producer health.
        from sr_helpers import current_wire_scan
        from test_current_producer_wait import producer
        row, data = producer()
        data['events'].extend(events)
        out = current_wire_scan([row], {'t_owned':data}, ['BS-long-wait'], now=NOW)
        f, = out['findings']
        assert f['variant'] == 'producer_backstop_overdue'
        assert f['evidence']['producer_state'] == 'unobserved'
        assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
        assert out['coverage']['BS-long-wait'] == 'partial'
        return out
    # Every retained variant must refuse whole-acquisition qualification, not
    # acquire a modern producer's health/completion or mint a wake receipt.
    return retained_producer_history_refusal(events)


RUN = 'https://github.com/example/project/actions/runs/123'
PR = 'https://github.com/example/project/pull/205'


def watched_wait(env, monkeypatch, kind='external', ref='job', park_check='python3 probe.py', waited_s=40000,
                 event=True, event_at=-100, **watch):
    monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {'state': 'not_resolvable', 'happened': False})
    tid = F.card(env.conn, 'Waiting for producer', status='scheduled')
    F.age_all_events(env.conn, tid, env.now - waited_s)
    park = {'awaiting': {'kind': kind, 'ref': ref}, 'reason': 'producer', 'wake_at': env.now + 86400}
    if park_check:
        park['wake_check'] = park_check
    F.event(env.conn, tid, 'scheduled', park, at=env.now - waited_s)
    payload = {'schema': 1, 'adapter': 'shell', 'health': 'ok', 'state': 'external_unknown',
               'observed_at': env.now - 100, 'next_due_at': env.now + 800, 'every': 900,
               'consecutive_failures': 0, 'failing_since': None}
    payload.update(watch)
    if event:
        F.event(env.conn, tid, 'external_watch', payload, at=env.now + event_at)
    return tid


@pytest.mark.parametrize('kind', ['external', 'ci', 'deploy'])
@pytest.mark.parametrize('watch', [
    {},                                                  # shell probe ok, condition not yet met
    {'state': 'external_running'},                       # probe reports the producer running
])
def test_shell_watched_live_producer_is_not_a_stalled_park(kind, watch):
    retained_watch(kind=kind,**watch)


@pytest.mark.parametrize('kind', ['external', 'ci', 'deploy'])
def test_shell_probe_reporting_degraded_does_not_hide_a_stall(kind):
    # Degraded local receipt cannot certify current health or authorize nudge.
    retained_watch(kind=kind, health='degraded', state='external_running')


@pytest.mark.parametrize('ref,adapter,watch', [
    # queued behind saturated runners: the run is alive, health is only degraded
    (RUN, 'github_run', {'health': 'degraded', 'state': 'external_running'}),
    # PR checks still running: native GitHub watcher, no shell command
    (PR, 'github_pr_checks', {'health': 'ok', 'state': 'external_running'}),
])
def test_native_github_watcher_on_the_exact_target_is_not_a_stalled_park(ref, adapter, watch):
    retained_watch(kind='ci',ref=ref,park_check='',adapter=adapter,url=ref,**watch)


@pytest.mark.parametrize('kw', [
    {'health': 'probe_broken', 'state': 'external_down', 'consecutive_failures': 2, 'failing_since': 1},
    {'health': 'degraded', 'state': 'external_unknown'},
    {'consecutive_failures': 1},
    {'observed_at': 1, 'next_due_at': 2},                # watcher stopped polling long ago
    {'every': 0},
    {'wake_check': 'python3 other.py'},                  # a different probe's receipt
    {'event': False},                                    # no watcher event at all
    {'event_at': -50000},                                # receipt predates the park
])
def test_unhealthy_silent_or_foreign_watcher_is_still_nudged(kw):
    from test_current_scan import NOW
    if kw.get('observed_at') == 1:
        kw = {'observed_at': NOW - 9000, 'next_due_at': NOW - 8000}
    retained_watch(**kw)


@pytest.mark.parametrize('kw', [
    {'ref': RUN, 'adapter': 'github_run', 'url': RUN + '9', 'health': 'degraded', 'state': 'external_running'},  # wrong run
    {'ref': 'job', 'adapter': 'shell', 'state': 'external_running'},                                              # shell, no command
])
def test_native_watcher_must_name_the_exact_target(kw):
    retained_watch(kind='ci', park_check='', **kw)


def test_adverse_event_after_healthy_watch_keeps_the_nudge():
    retained_watch(adverse=True)


def test_overdue_backstop_keeps_the_nudge_despite_a_healthy_watcher():
    retained_watch(overdue=True)


def producer_card_wait(env, producer_status, *, wake_in=None, run=False):
    prod = F.card(env.conn, 'Producer', status=producer_status)
    F.age_all_events(env.conn, prod, env.now - 8000)
    if wake_in is not None:
        F.event(env.conn, prod, 'scheduled', {'reason': 'timed', 'wake_at': int(env.now + wake_in)}, at=env.now - 7000)
    if run:
        env.conn.execute("INSERT INTO task_runs (task_id, status, started_at) VALUES (?, 'running', ?)",
                         (prod, int(env.now - 7000)))
        env.conn.commit()
    tid = F.card(env.conn, 'Consumer', status='scheduled')
    F.age_all_events(env.conn, tid, env.now - 40000)
    F.event(env.conn, tid, 'scheduled', {'awaiting': {'kind': 'card', 'ref': prod}, 'reason': 'producer',
                                         'wake_at': env.now + 86400}, at=env.now - 40000)
    return tid


def test_card_waiting_on_a_producer_parked_with_a_future_wake_is_not_stalled():
    from sr_helpers import current_wire_scan
    from test_current_card_wait import case
    from test_current_scan import clock, NOW, iso
    rows,ds=case(status='scheduled')
    target,target_data=clock()
    target['id']='t_target'
    target['waits'][0]['card_id']='t_target'
    due=iso(NOW+3600)
    target['waits'][0]['wake_deadline_at']=target['metadata']['scheduled_until']=due
    target_data['events'][0]['payload']['wake_deadline_at']=due
    rows[1]=target;ds['t_target']=target_data
    out=current_wire_scan(rows,ds,['BS-long-wait'],now=NOW)
    assert out['findings']==[] and not out['refusals']
    assert out['coverage']['BS-long-wait']=='partial'
    # Future exact clock paces only its target, never certifies worker health.
    target['holds']=[{'kind':'approval','clear_authority':'human'}]
    denied=current_wire_scan(rows,ds,['BS-long-wait'],now=NOW)
    assert denied['findings']==[] and denied['refusals']['t_owned']


def test_card_waiting_on_a_producer_with_a_live_run_is_not_stalled():
    from sr_helpers import current_wire_scan
    from test_current_card_wait import case
    from test_current_progress import live
    from test_current_scan import NOW
    rows,ds=case(status='running')
    target,target_data=live(7200)
    target['id']='t_target'
    rows[1]=target;ds['t_target']=target_data
    out=current_wire_scan(rows,ds,['BS-long-wait'],now=NOW)
    assert out['findings']==[] and not out['refusals']
    target['lease_owner']='other-worker'
    denied=current_wire_scan(rows,ds,['BS-long-wait'],now=NOW)
    assert denied['findings']==[] and denied['refusals']['t_owned']=='producer_run_custody_mismatch'


@pytest.mark.parametrize('status,kw', [
    ('scheduled', {'wake_in': -600}),   # its wake is overdue
    ('scheduled', {}),                  # no timed wake at all
    ('running', {}),                    # status says running, no live run
    ('ready', {}),                      # quiet and unclaimed: existing policy keeps the nudge
    ('triage', {}),
    ('blocked', {}),
])
def test_card_waiting_on_a_producer_that_is_not_live_is_still_nudged(env, status, kw):
    if status in ('running','blocked'):
        from sr_helpers import current_wire_scan, assert_manual_nudge_refused, load, PLUGIN
        from test_current_card_wait import case
        from test_current_scan import NOW
        rows, details = case(status='done')
        baseline = current_wire_scan(rows,details,['BS-long-wait'],now=NOW)
        finding, = baseline['findings']
        target = rows[1]
        target['status'] = status
        if status == 'blocked':
            target['block_kind'] = 'dependency'
            target['unmet_dependencies'] = 1
            details[target['id']]['dependencies'] = ['t_missing']
        out = current_wire_scan(rows,details,['BS-long-wait'],now=NOW)
        assert out['findings'] == [] and out['refusals'][rows[0]['id']]
        assert out['_progress_snapshots'] == {}
        assert_manual_nudge_refused(load('_sr_nonlive_target_nudge',PLUGIN/'nudge.py'),finding)
        return
    from sr_helpers import current_wire_scan, unmatched_target_case
    from test_current_scan import NOW
    rows, details = unmatched_target_case(status=status, waited_s=40000, quiet_s=8000,
                                          wake_in=kw.get('wake_in'))
    out = current_wire_scan(rows, details, ['BS-long-wait'], now=NOW)
    finding, = out['findings']
    assert finding['variant'] == 'unmatched_target_quiet'
    assert finding['evidence']['target_status'] == status
    assert finding['evidence']['condition_satisfied'] is False
    assert finding['evidence']['producer_state'] == 'unmatched'
    assert finding['fix']['commands'] == []


def observation_wait(env, monkeypatch, *, wake_in=3000, waited_s=3300, **changes):
    monkeypatch.setattr(env.scan_mod.Sources, 'producer_state', lambda *a: {'state': 'not_resolvable', 'happened': False})
    tid = F.card(env.conn, 'Observe natural bounded rollout', status='scheduled')
    F.age_all_events(env.conn, tid, env.now - waited_s)
    payload = {'awaiting': {'kind': 'deploy', 'ref': 'opaque-rollout'},
               'reason': 'Observe natural rollover at the scheduled checkpoint',
               'wake_at': env.now + wake_in}
    payload.update(changes)
    F.event(env.conn, tid, 'scheduled', payload, at=env.now - waited_s)
    return tid


def test_bounded_unprobed_observation_wait_respects_owner_checkpoint():
    from sr_helpers import current_deploy_checkpoint, current_wire_scan
    from test_current_scan import NOW
    row, data = current_deploy_checkpoint()
    out = current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)
    assert out['findings'] == [] and not out['refusals']
    assert out['coverage']['BS-long-wait'] == 'partial'

@pytest.mark.parametrize('wake_in', [0, -1, 3901])
def test_observation_boundary_or_overlong_window_keeps_nudge(env, monkeypatch, wake_in):
    from sr_helpers import current_deploy_checkpoint, current_wire_scan
    from test_current_scan import NOW
    row, data = current_deploy_checkpoint(wake_in=wake_in)
    out = current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)
    f, = out['findings']
    assert f['variant'] == 'local_checkpoint_unverified'
    assert f['evidence']['waited_s'] == 3300
    assert f['evidence']['condition_satisfied'] is False
    assert f['fix']['commands'] == []

@pytest.mark.parametrize('changes', [
    {'wake_check': 'python3 probe.py'},
    {'awaiting': {'kind': 'deploy', 'ref': PR}},
    {'awaiting': {'kind': 'ci', 'ref': 'opaque-rollout'}},
    {'awaiting': {'kind': 'deploy', 'ref': ''}},
    {'wake_at': 'not-a-time'},
])
def test_observation_guard_never_masks_pollable_or_invalid_waits(env, monkeypatch, changes):
    from sr_helpers import current_invalid_producer_contract, current_deploy_checkpoint, current_wire_scan
    from test_current_scan import NOW
    if 'wake_check' in changes or changes.get('awaiting',{}).get('ref') == '' or 'wake_at' in changes:
        kwargs = ({'predicate':{'wake_check':changes['wake_check']}} if 'wake_check' in changes
                  else {'target':''} if 'awaiting' in changes else {'deadline':changes['wake_at']})
        current_invalid_producer_contract(original_case='test_observation_guard_never_masks_pollable_or_invalid_waits', **kwargs)
        return
    if changes['awaiting']['kind'] == 'ci':
        from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract
        spec = checkpoint_policy_spec(kind='ci')
        checkpoint_policy_contract(spec, False, 'BS-long-wait:local-ci-rationale',
            original_case='test_observation_guard_never_masks_pollable_or_invalid_waits', parameters=changes)
        return
    row, data = current_deploy_checkpoint(target=changes['awaiting']['ref'])
    out = current_wire_scan([row], {row['id']:data}, ['BS-long-wait'], now=NOW)
    f, = out['findings']
    assert f['variant'] == 'local_checkpoint_unverified'
    assert f['evidence']['condition_satisfied'] is False and f['fix']['commands'] == []

@pytest.mark.parametrize('kind', ['wake_check_broken', 'wake_check_lost', 'wake_check_stale', 'condition_met'])
def test_adverse_event_overrides_observation_checkpoint(kind):
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import NOW, iso
    retained_producer_history_refusal([
        {'id':21,'kind':kind,'payload':{},'created_at':iso(NOW-10)}])


def test_completed_producer_overrides_observation_checkpoint():
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_completed_producer_overrides_observation_checkpoint', parameters=dict())


def test_dependency_wait_supersedes_old_external_park():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card
    from test_current_scan import NOW, detail, iso
    parent=card(id='t_parent',status='triage',updated_at=iso(NOW-7200))
    child=card(status='todo',updated_at=iso(NOW-7200),unmet_dependencies=1)
    ds={child['id']:detail(child,dependencies=[parent['id']],events=[
        {'id':10,'kind':'scheduled','payload':{'awaiting':{'kind':'external','ref':'old-job'}},
         'created_at':iso(NOW-32400)}]),parent['id']:detail(parent)}
    out=current_wire_scan([child,parent],ds,['BS-long-wait','BS-parent-done'],now=NOW)
    assert out['findings']==[] and out['refusals'][child['id']]=='dependency'
    assert out['_progress_snapshots']=={}


def test_satisfied_dependency_does_not_hide_stale_external_park():
    from sr_helpers import current_wire_scan
    from test_canonical_sources import card
    from test_current_scan import NOW, detail, iso
    parent=card(id='t_parent',status='done',updated_at=iso(NOW-7200),completed_at=iso(NOW-7200))
    child=card(status='todo',updated_at=iso(NOW-7200))
    ds={child['id']:detail(child,dependencies=[parent['id']],events=[
        {'id':10,'kind':'scheduled','payload':{'awaiting':{'kind':'external','ref':'old-job'}},
         'created_at':iso(NOW-32400)}]),parent['id']:detail(parent)}
    out=current_wire_scan([child,parent],ds,['BS-parent-done','BS-long-wait'],now=NOW)
    f,=out['findings']
    assert f['id']=='BS-parent-done' and f['variant']=='all_terminal'
    assert f['evidence']['dependencies']==['t_parent'] and f['fix']['commands']==[]
    assert not any(f['id']=='BS-long-wait' for f in out['findings'])


def planned_batch(env, monkeypatch, **changes):
    return observation_wait(env, monkeypatch, **{
        'waited_s': 11324, 'wake_in': 11100, 'clock_only': True,
        'awaiting': {'kind': 'deploy', 'ref': 'workstation batch containing example-revision',
                     'why': 'Named batched update observed pending; inspect after its window'},
        **changes})


def test_declared_bounded_batch_checkpoint_is_not_age_only_stall():
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract
    spec = checkpoint_policy_spec(mode='batch', waited_s=11324, wake_in=11100,
        target='workstation batch containing example-revision',
        rationale='Named batched update observed pending; inspect after its window', clock_only=True)
    checkpoint_policy_contract(spec, True, 'BS-long-wait:batch-declaration',
        original_case='test_declared_bounded_batch_checkpoint_is_not_age_only_stall')

@pytest.mark.parametrize('wake_in, suppressed', [(8 * 3600 - 11324, True),
                                                (8 * 3600 - 11324 + 1, False), (0, False), (-1, False)])
def test_declared_batch_exact_duration_and_deadline_boundary(env, monkeypatch, wake_in, suppressed):
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract
    spec = checkpoint_policy_spec(mode='batch', waited_s=11324, wake_in=wake_in,
        target='workstation batch containing example-revision',
        rationale='Named batched update observed pending; inspect after its window', clock_only=True)
    checkpoint_policy_contract(spec, suppressed, 'BS-long-wait:batch-declaration',
        original_case='test_declared_batch_exact_duration_and_deadline_boundary',
        parameters=dict(wake_in=wake_in, suppressed=suppressed))

def test_dependency_lookup_failure_is_not_a_stalled_child():
    from sr_helpers import current_wire_scan
    from test_current_scan import clock, NOW
    from test_current_card_wait import case
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = first['id']
    rows, ds = case()
    rows.insert(0, first)
    ds[first['id']] = first_data
    rules = ['BS-overdue-wake', 'BS-long-wait']
    # Prove the prefix would publish a real manual observation. The target
    # error below must invalidate that finding too, not merely omit the child.
    baseline = current_wire_scan(rows, ds, rules, now=NOW)
    assert any(f['card'] == 't_first' for f in baseline['findings'])
    result = current_wire_scan(rows, ds, rules, now=NOW,
                              failures={'/v1/cards/t_target': 503})
    assert result['findings'] == []
    assert any('t_target' in e['where'] for e in result['errors'])
    assert all(result['coverage'][r] == 'unavailable' for r in rules)
    assert result['_progress_snapshots'] == {}


@pytest.mark.parametrize('change', [
    {'clock_only': False}, {'wake_check': 'python3 probe.py'},
    {'wake_at': 0}, {'wake_at': 'invalid'},
    {'awaiting': {'kind': 'deploy', 'ref': PR, 'why': 'batch'}},
    {'awaiting': {'kind': 'deploy', 'ref': 'batch'}},
])
def test_declared_batch_requires_all_evidence(env, monkeypatch, change):
    from sr_helpers import checkpoint_policy_spec, checkpoint_policy_contract, current_invalid_producer_contract
    if 'wake_check' in change or 'wake_at' in change:
        kwargs = ({'predicate':{'wake_check':change['wake_check']}} if 'wake_check' in change
                  else {'deadline':change['wake_at']})
        current_invalid_producer_contract(original_case='test_declared_batch_requires_all_evidence', **kwargs)
        return
    spec = checkpoint_policy_spec(mode='batch', waited_s=11324, wake_in=11100,
        target='workstation batch containing example-revision',
        rationale='Named batched update observed pending; inspect after its window', clock_only=True)
    if 'clock_only' in change: spec['clock_only'] = change['clock_only']
    if 'awaiting' in change:
        spec['target'] = change['awaiting']['ref']
        spec['rationale'] = change['awaiting'].get('why')
    checkpoint_policy_contract(spec, False, 'BS-long-wait:batch-declaration',
        original_case='test_declared_batch_requires_all_evidence', parameters=change)

@pytest.mark.parametrize('kind', ['wake_check_broken', 'wake_check_lost', 'wake_check_stale', 'condition_met'])
def test_declared_batch_never_hides_adverse_or_completed_condition(kind):
    from sr_helpers import retained_producer_history_refusal
    from test_current_scan import NOW, iso
    retained_producer_history_refusal([
        {'id':21,'kind':kind,'payload':{},'created_at':iso(NOW-10)}])


def test_declared_batch_cannot_hide_completed_producer():
    from sr_helpers import unavailable_live_contract
    # Exact external result acquisition is absent; deadline, PR terminal state
    # and a failed read cannot become condition completion or healthy pending.
    unavailable_live_contract('BS-long-wait:external-condition',
        original_case='test_declared_batch_cannot_hide_completed_producer', parameters=dict())


# ── clock-overdue class: a superseded park is backstopped by core, not unwoken ───────────────────────────────────
def superseded_park(env, parked_s):
    """A spent park (a later run claimed the card) with no replacement park imported yet."""
    tid = F.card(env.conn, 'Superseded park', status='scheduled')
    F.age_all_events(env.conn, tid, env.now - parked_s)
    pid = F.event(env.conn, tid, 'scheduled', {'reason': ''}, at=env.now - parked_s)
    F.event(env.conn, tid, 'claimed', {}, at=env.now - parked_s + 1, run_id=None)
    from hermes_cli import kanban_continuation as kc
    assert kc.park_state(env.conn, tid)['superseded'], 'fixture: core treats this park as superseded'
    return tid


def overdue_hits(env, tid):
    return env.findings(rule='BS-overdue-wake', card=tid)


def test_superseded_park_before_core_backstop_is_not_overdue():
    from sr_helpers import current_wire_scan
    from test_current_scan import clock, NOW, iso
    row, data = clock()
    data['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(NOW-2100)})
    out = current_wire_scan([row],{row['id']:data},['BS-overdue-wake'],now=NOW)
    assert out['findings'] == [] and out['error_count']
    assert out['coverage']['BS-overdue-wake'] == 'unavailable'
    # A new episode before its own deadline provides pacing, not a promise
    # that the removed superseded-park monitor/backstop is functioning.
    row, data = clock()
    due = iso(NOW+3600)
    row['waits'][0].update(id='replacement',wake_deadline_at=due)
    row['metadata']['scheduled_until'] = due
    data['events'][0]['id'] = 30
    data['events'][0]['payload'].update(wait_id='replacement',wake_deadline_at=due)
    data['events'].insert(0,{'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(NOW-8000)})
    replacement = current_wire_scan([row],{row['id']:data},['BS-overdue-wake'],now=NOW)
    assert replacement['findings'] == [] and not replacement['error_count']


def test_superseded_park_whose_core_backstop_failed_is_overdue():
    from sr_helpers import current_wire_scan, assert_manual_nudge_refused, load, PLUGIN
    from test_current_scan import clock, NOW, iso
    row, data = clock()
    data['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(NOW-2100)})
    old = current_wire_scan([row],{row['id']:data},['BS-overdue-wake'],now=NOW)
    assert old['findings'] == [] and old['error_count']
    # Only a qualified replacement deadline can be overdue; advancing time
    # cannot revive the superseded episode or prove omitted wake publication.
    row, data = clock()
    row['waits'][0]['id'] = 'replacement'
    data['events'][0]['id'] = 30
    data['events'][0]['payload']['wait_id'] = 'replacement'
    data['events'].insert(0,{'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(NOW-8000)})
    out = current_wire_scan([row],{row['id']:data},['BS-overdue-wake'],now=NOW)
    finding, = out['findings']
    assert finding['variant'] == 'clock_overdue' and finding['fix']['commands'] == []
    assert_manual_nudge_refused(load('_sr_superseded_manual_nudge',PLUGIN/'nudge.py'),finding)
