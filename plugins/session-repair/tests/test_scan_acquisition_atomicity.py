"""An incomplete canonical scan cannot publish earlier partial diagnoses.

Real current-core HTTP client on authenticated loopback; no SQL fallback and
no synthetic core modules. Source and rule clocks are independently controlled.
"""
import copy
import pytest
from sr_helpers import load, PLUGIN

pytest.importorskip('hermes_cli.control_plane')
from test_canonical_sources import C, card, wire, NOW, Elapsed
from test_current_scan import S, clock, detail, iso


def two_clocks():
    first, fd = clock()
    second, sd = copy.deepcopy((first, fd))
    second['id'] = 't_second'
    second['waits'][0]['card_id'] = second['id']
    return [first, second], copy.deepcopy({'t_owned': fd, 't_second': sd})


def two_orphans():
    from test_current_unexplained_wait import case
    first, fd = case()
    second, sd = copy.deepcopy((first, fd))
    second['id'] = 't_second'
    return [first, second], copy.deepcopy({'t_owned': fd, 't_second': sd})


def two_live_runs():
    from test_current_progress import live
    first, fd = live()
    second, sd = copy.deepcopy((first, fd))
    second['id'] = 't_second'
    return [first, second], copy.deepcopy({'t_owned': fd, 't_second': sd})


@pytest.mark.parametrize('rule,factory', [('BS-overdue-wake',two_clocks), ('BS-unexplained-wait',two_orphans), ('BS-no-progress',two_live_runs)], ids=['clock','orphan','visibility'])
@pytest.mark.parametrize('failure', ['detail_budget', 'owner_budget', 'elapsed', 'changed', 'history', 'transport', 'comments'])
def test_later_source_failure_discards_earlier_diagnosis(failure, rule, factory):
    rows, histories = factory()
    elapsed = Elapsed()
    checks = []
    def owner(sid):
        checks.append(sid)
        return sid == 'owned'
    options = {'owner_verifier': owner, 'monotonic': elapsed}
    if failure == 'detail_budget': options['detail_budget'] = 1
    if failure == 'owner_budget': options['owner_check_budget'] = 5
    if failure == 'changed': histories['t_second']['card']['version'] += 1
    if failure == 'history': histories['t_second']['runs_complete'] = False
    if failure == 'comments': histories['t_second'].pop('comments')
    with wire(rows, details=histories) as (client, requests):
        original = client.request
        def request(method, path, **kwargs):
            if path.endswith('/t_second'):
                if failure == 'transport': raise OSError('fixture unavailable')
                if failure == 'elapsed': elapsed.value += 16
            return original(method, path, **kwargs)
        client.request = request
        with C.CanonicalSources(client=client, clock=lambda: NOW, **options) as src:
            result = S.current_scan(rules=[rule], source=src, now=NOW)
        assert not result['findings'], 'a later unavailable source must invalidate a partial scan'
        assert result['error_count']
        assert result['coverage'][rule] == 'unavailable'
        assert all(r[0] == 'GET' for r in requests)


@pytest.mark.parametrize('broken', [
    'event_id', 'event_duplicate', 'event_order', 'event_kind', 'event_payload',
    'event_time', 'event_future', 'run_id', 'run_duplicate', 'run_status',
    'run_start', 'run_future', 'run_end_before_start', 'run_missing_end',
    'run_heartbeat_before_start', 'run_heartbeat_future', 'run_heartbeat_missing',
    'run_heartbeat_null', 'run_lease_missing', 'run_lease_null', 'run_lease_malformed',
    'run_lease_before_start', 'dependency_duplicate',
])
@pytest.mark.parametrize('guarded', [False, True], ids=['eligible', 'held'])
def test_later_malformed_history_invalidates_the_entire_acquisition(broken, guarded):
    # Source history qualification cannot depend on which rule runs, nor on an
    # early authority refusal. A valid earlier card is not partial scan success.
    rows, histories = two_clocks()
    bad = histories['t_second']
    if guarded:
        rows[1]['holds'] = [{'kind': 'human_decision'}]
        bad['card']['holds'] = copy.deepcopy(rows[1]['holds'])
    event = bad['events'][0]
    if broken == 'event_id': event['id'] = True
    if broken == 'event_duplicate': bad['events'].append(copy.deepcopy(event))
    if broken == 'event_order':
        older = copy.deepcopy(event)
        older['id'] -= 1
        bad['events'].append(older)
    if broken == 'event_kind': event['kind'] = None
    if broken == 'event_payload': event['payload'] = []
    if broken == 'event_time': event['created_at'] = 'not-a-timestamp'
    if broken == 'event_future': event['created_at'] = iso(NOW+1)
    if broken.startswith('run_'):
        run: dict[str, object] = {'id': 'run-old', 'status': 'done', 'started_at': iso(NOW-20000),
               'ended_at': iso(NOW-19000), 'last_heartbeat_at': iso(NOW-19500),
               'lease_expires_at': iso(NOW-19400)}
        bad['runs'] = [run]
        if broken == 'run_id': run['id'] = ''
        if broken == 'run_duplicate': bad['runs'].append(copy.deepcopy(run))
        if broken == 'run_status': run['status'] = None
        if broken == 'run_start': run['started_at'] = 'not-a-timestamp'
        if broken == 'run_future': run['started_at'] = iso(NOW+1)
        if broken == 'run_end_before_start': run['ended_at'] = iso(NOW-20001)
        if broken == 'run_missing_end': run['ended_at'] = None
        if broken == 'run_heartbeat_before_start': run['last_heartbeat_at'] = iso(NOW-20001)
        if broken == 'run_heartbeat_future': run['last_heartbeat_at'] = iso(NOW+1)
        if broken == 'run_heartbeat_missing': del run['last_heartbeat_at']
        if broken == 'run_heartbeat_null': run['last_heartbeat_at'] = None
        if broken == 'run_lease_missing': del run['lease_expires_at']
        if broken == 'run_lease_null': run['lease_expires_at'] = None
        if broken == 'run_lease_malformed': run['lease_expires_at'] = 'not-a-timestamp'
        if broken == 'run_lease_before_start': run['lease_expires_at'] = iso(NOW-20001)
    if broken == 'dependency_duplicate': bad['dependencies'] = ['t_dep', 't_dep']
    with wire(rows, details=histories) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
            result = S.current_scan(rules=['BS-overdue-wake'], source=src, now=NOW)
        assert not result['findings'], 'malformed later history must discard the earlier clock diagnosis'
        assert result['error_count']
        assert result['coverage']['BS-overdue-wake'] == 'unavailable'
        assert all(r[0] == 'GET' for r in requests)
        assert [r[1] for r in requests][-2:] == ['/v1/cards/t_owned', '/v1/cards/t_second']


@pytest.mark.parametrize('failure', ['auth', 'missing_completeness', 'empty_incomplete'])
def test_inventory_failure_reports_unavailable_not_supported(failure):
    pages = None
    if failure == 'missing_completeness': pages = {0: {'cards': [card()]}}
    if failure == 'empty_incomplete': pages = {0: {'cards': [], 'has_more': True}}
    with wire(authorized=failure != 'auth', pages=pages) as (client, requests):
        with C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
            result = S.current_scan(rules=['BS-overdue-wake', 'BS-quiet-chat'], source=src, now=NOW)
        assert not result['findings'] and result['error_count']
        assert result['coverage'] == {'BS-overdue-wake': 'unavailable', 'BS-quiet-chat': 'retired'}
        assert all(r[0] == 'GET' for r in requests)


def test_complete_empty_local_inventory_is_qualified_not_unavailable():
    with wire([]) as (client, requests), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        result = S.current_scan(rules=['BS-overdue-wake'], source=src, now=NOW)
        assert not result['findings'] and not result['error_count']
        assert result['coverage']['BS-overdue-wake'] == 'supported'
        assert len(requests) == 1


@pytest.mark.parametrize('rule,factory', [('BS-overdue-wake',two_clocks), ('BS-unexplained-wait',two_orphans), ('BS-no-progress',two_live_runs)], ids=['clock','orphan','visibility'])
def test_no_failure_keeps_both_qualified_diagnoses(rule, factory):
    rows, histories = factory()
    with wire(rows, details=histories) as (client, requests), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        result = S.current_scan(rules=[rule], source=src, now=NOW)
        assert {f['card'] for f in result['findings']} == {'t_owned', 't_second'}
        assert result['coverage'][rule] == ('supported' if rule == 'BS-overdue-wake' else 'partial')
        assert bool(result['error_count']) is (rule != 'BS-overdue-wake')
        assert len(requests) == 3
