"""Exact current CP card/card_state wait diagnosis; never inferred unblock authority.

Wire fields: CP aef6f070 state_projection waiting-wait projection plus
structural_state._project_wait_metadata/create_card_wait/predicate semantics.
"""
import copy
import pytest

pytest.importorskip('hermes_cli.control_plane')
from test_canonical_sources import C, card, wire, NOW
from test_current_scan import S, detail, iso

RULE = 'BS-parent-done'


def case(*, kind='card_state', status='done', done_s=1200, created_s=7200):
    w = {'id': 'wait-exact', 'card_id': 't_owned', 'state': 'waiting', 'kind': kind,
         'target': 't_target', 'target_card_id': 't_target',
         'wake_deadline_at': iso(NOW + 3600), 'created_at': iso(NOW-created_s),
         'repo': None, 'pr_number': None, 'git_sha': None, 'gh_run_id': None,
         'probe_name': None, 'predicate': {'card_id': 't_target'}, 'note': 'wait for target'}
    row = card(waits=[w], updated_at=w['created_at'], metadata={
        'aurora_native': True, 'scheduled_until': w['wake_deadline_at'],
        'schedule_reason': w['note'], 'wait': {'kind': kind, 'target': w['target']},
        'wake_on_card': copy.deepcopy(w['predicate'])})
    target = card(id='t_target', status=status, updated_at=iso(NOW-done_s),
                  completed_at=iso(NOW-done_s) if status in ('done', 'archived', 'cancelled') else None)
    event = {'id': 20, 'run_id': None, 'kind': 'card.wait_created', 'actor': 'agent',
             'created_at': w['created_at'], 'payload': {
                 'wait_id': w['id'], 'kind': kind, 'card_status': 'scheduled',
                 'wake_deadline_at': w['wake_deadline_at'], 'target_card_id': w['target_card_id'],
                 **{k: None for k in ('repo', 'pr_number', 'git_sha', 'gh_run_id', 'probe_name')}}}
    return [row, target], {'t_owned': detail(row, events=[event]), 't_target': detail(target)}


def run_case(rows, ds, *, owners=('owned',), detail_budget=20):
    with wire(copy.deepcopy(rows), details=ds) as (client, requests):
        with C.CanonicalSources(set(owners), client=client, clock=lambda: NOW,
                                detail_budget=detail_budget) as src:
            result = S.current_scan(rules=[RULE], source=src, now=NOW)
        assert all(r[0] == 'GET' and r[3] == 'Bearer fixture-token' for r in requests)
        return result


@pytest.mark.parametrize('kind', ['card_wait', 'clock', 'producer'])
@pytest.mark.parametrize('offset', [-0.25, 0.0, 0.25])
def test_episode_event_clock_need_not_follow_python_wait_timestamp(kind, offset):
    # CP event.created_at DEFAULT now() samples PostgreSQL transaction start;
    # create_card_wait samples Python datetime.now() after entering that txn.
    if kind == 'card_wait':
        rows, ds = case()
        ev = ds['t_owned']['events'][0]
        rule = 'BS-parent-done'
    else:
        from test_current_scan import clock
        from test_current_producer_wait import producer
        row, d = clock() if kind == 'clock' else producer()
        rows, ds, ev = [row], {'t_owned':d}, d['events'][0]
        rule = 'BS-overdue-wake' if kind == 'clock' else 'BS-long-wait'
    from datetime import datetime
    at = datetime.fromisoformat(rows[0]['waits'][0]['created_at']).timestamp()
    ev['created_at'] = iso(at+offset)
    with wire(copy.deepcopy(rows), details=ds) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda:NOW) as src:
            out = S.current_scan(source=src, now=NOW, rules=[rule])
        assert len(out['findings']) == 1 and not out['refusals']
        assert all(r[0] == 'GET' for r in requests)


@pytest.mark.parametrize('kind', ['card', 'card_state'])
@pytest.mark.parametrize('status', ['done', 'archived', 'cancelled'])
def test_terminal_target_missed_wake_is_manual_observation(kind, status):
    rows, ds = case(kind=kind, status=status)
    out = run_case(rows, ds)
    f, = out['findings']
    assert not out['errors'] and not out['refusals']
    assert f['variant'] == 'awaited_done'
    assert f['evidence']['awaited'] == 't_target' and f['evidence']['wait_id'] == 'wait-exact'
    assert f['evidence']['target_status'] == status
    assert f['evidence']['since_satisfied_s'] == 1200
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []


@pytest.mark.parametrize('done_s,created_s,expected', [(599,7200,False),(600,7200,True),
                                                     (1200,599,False),(1200,600,True)])
def test_grace_starts_after_both_wait_episode_and_target_completion(done_s, created_s, expected):
    rows, ds = case(done_s=done_s, created_s=created_s)
    out = run_case(rows, ds)
    assert bool(out['findings']) is expected
    assert not out['errors'] and not out['refusals']


def test_open_target_is_not_done_and_no_foreign_negative_is_inferred():
    rows, ds = case(status='running')
    assert not run_case(rows, ds)['findings']
    rows[1]['owning_session_id'] = 'foreign'
    out = run_case(rows, ds)
    assert not out['findings'] and out['error_count']


@pytest.mark.parametrize('side', ['waiter', 'target'])
@pytest.mark.parametrize('guard', ['hold','budget','breaker','dependency','decision','lease','admission','stop','spend'])
def test_every_guard_on_both_cards_prevents_diagnosis(side, guard):
    rows, ds = case()
    row = rows[side == 'target']
    if guard == 'hold': row['holds'] = [{'kind':'shared_wall','clear_authority':'owning_session'}]
    if guard == 'budget': row['budget']['exceeded'] = True
    if guard == 'breaker': row['circuit_breaker']['tripped'] = True
    if guard == 'dependency': row['unmet_dependencies'] = 1
    if guard == 'decision': row['blocking_question'] = 'approval needed'
    if guard == 'lease': row['lease_owner'] = 'worker'
    if guard == 'admission': row['admission_hold'] = {'reason':'quota'}
    if guard == 'stop': row['metadata']['no_followup'] = True
    if guard == 'spend': row['metadata']['spend'] = {'approved':False}
    out = run_case(rows, ds)
    assert not out['findings'] and (out['refusals'] or out['error_count'])


@pytest.mark.parametrize('change', ['multiple','satisfied','unknown_predicate','from_statuses','nonterminal_until',
    'foreign_predicate','missing_predicate','wrong_target','missing_event','event_target','event_kind',
    'event_deadline','future_event','new_run','new_lease','target_future','target_missing_completion',
    'target_history','metadata_predicate','metadata_target','metadata_deadline','metadata_extra','rich_target'])
def test_uncertain_episode_or_target_is_never_a_wake_permit(change):
    rows, ds = case()
    row, target = rows
    w, ev = row['waits'][0], ds['t_owned']['events'][0]
    if change == 'multiple': row['waits'].append(copy.deepcopy(w))
    if change == 'satisfied': w['satisfied_at'] = iso(NOW-100)
    if change == 'unknown_predicate': w['predicate']['wake_check'] = 'do-not-run'
    if change == 'from_statuses': w['predicate']['from_statuses'] = ['running']
    if change == 'nonterminal_until': w['predicate']['until_statuses'] = ['review']
    if change == 'foreign_predicate': w['predicate']['card_id'] = 't_other'
    if change == 'missing_predicate': w['predicate'].clear()
    if change == 'wrong_target': w['target'] = 't_other'
    if change == 'missing_event': ds['t_owned']['events'].clear()
    if change == 'event_target': ev['payload']['target_card_id'] = 't_other'
    if change == 'event_kind': ev['payload']['kind'] = 'ci'
    if change == 'event_deadline': ev['payload']['wake_deadline_at'] = iso(NOW+3601)
    if change == 'future_event': ev['created_at'] = iso(NOW+1)
    if change == 'new_run': ds['t_owned']['runs'].append({'id':'r','status':'done','started_at':iso(NOW-200),'ended_at':iso(NOW-100),
        'last_heartbeat_at':iso(NOW-150),'lease_expires_at':iso(NOW-60)})
    if change == 'new_lease': ds['t_owned']['events'].append({'id':21,'kind':'lease.claimed','payload':{},'created_at':iso(NOW-100)})
    if change == 'target_future': target['completed_at'] = iso(NOW+1)
    if change == 'target_missing_completion': del target['completed_at']
    if change == 'target_history': ds['t_target']['runs_complete'] = False
    if change == 'metadata_predicate': row['metadata']['wake_on_card'] = {'card_id':'t_other'}
    if change == 'metadata_target': row['metadata']['wait']['target'] = 't_other'
    if change == 'metadata_deadline': row['metadata']['scheduled_until'] = iso(NOW+3601)
    if change == 'metadata_extra': row['metadata']['wake_check'] = 'do-not-run'
    if change == 'rich_target': w['repo'] = 'example/repository'
    out = run_case(rows, ds)
    assert not out['findings'] and (out['error_count'] or out['refusals'])


@pytest.mark.parametrize('mode', ['card_wait', 'dependency'])
@pytest.mark.parametrize('activity_side', ['waiter', 'target'])
def test_recent_activity_never_inherits_an_old_terminal_completion(mode, activity_side):
    rows, ds = case()
    if mode == 'dependency':
        rows[0].update(status='todo', waits=[], metadata={'aurora_native':True})
        ds['t_owned'] = detail(rows[0], dependencies=['t_target'])
    row = rows[activity_side == 'target']
    row['updated_at'] = iso(NOW-10)
    out = run_case(rows, ds)
    assert not out['findings'] and not out['error_count']


def test_optional_deadline_is_not_invented_for_a_card_condition():
    rows, ds = case()
    rows[0]['waits'][0]['wake_deadline_at'] = None
    ds['t_owned']['events'][0]['payload']['wake_deadline_at'] = None
    del rows[0]['metadata']['scheduled_until']
    assert run_case(rows, ds)['findings']


def test_terminal_status_predicate_is_not_replaced_with_generic_done():
    rows, ds = case(status='archived')
    rows[0]['waits'][0]['predicate']['until_statuses'] = ['done']
    rows[0]['metadata']['wake_on_card'] = copy.deepcopy(rows[0]['waits'][0]['predicate'])
    out = run_case(rows, ds)
    assert not out['findings'] and not out['error_count']
    rows[0]['waits'][0]['predicate']['until_statuses'] = ['archived']
    rows[0]['metadata']['wake_on_card'] = copy.deepcopy(rows[0]['waits'][0]['predicate'])
    assert run_case(rows, ds)['findings']


@pytest.mark.parametrize('mode', ['card_wait', 'dependency'])
@pytest.mark.parametrize('elapsed,expected', [(1, True), (31, False), (-1, False)])
def test_target_observation_uses_post_read_clock_not_pre_read_scan_time(mode, elapsed, expected):
    from sr_helpers import load, PLUGIN
    rules = load('_sr_card_wait_advancing_clock', PLUGIN / 'current_scan.py')
    rows, ds = case()
    if mode == 'dependency':
        rows[0].update(status='todo', waits=[], metadata={'aurora_native':True})
        ds['t_owned'] = detail(rows[0], dependencies=['t_target'])
    wall = [NOW]
    with wire(copy.deepcopy(rows), details=ds) as (client, requests):
        request = client.request
        def advancing_request(method, path, **kw):
            result = request(method, path, **kw)
            if path == '/v1/cards/t_target':
                wall[0] += elapsed
            return result
        client.request = advancing_request
        with C.CanonicalSources({'owned'}, client=client, clock=lambda:wall[0]) as src:
            out = rules.scan(C, [RULE], {}, source=src, clock=lambda:wall[0])
        assert bool(out['findings']) is expected
        if expected:
            f, = out['findings']
            assert not out['refusals'] and not out['errors']
            key = 'since_satisfied_s' if mode == 'card_wait' else 'since_last_parent_s'
            assert f['evidence'][key] == 1201
        else:
            assert out['refusals'] or out['error_count']
        assert all(r[0] == 'GET' for r in requests)


def test_later_target_acquisition_failure_discards_an_earlier_qualified_finding():
    rows, ds = case()
    extra = card(id='t_other_waiter', status='todo', updated_at=iso(NOW-7200))
    rows.insert(0, extra)
    ds['t_other_waiter'] = detail(extra, dependencies=['t_target'])
    out = run_case(rows, ds, detail_budget=3)
    assert not out['findings'] and out['error_count']
    assert out['coverage'][RULE] == 'unavailable'
