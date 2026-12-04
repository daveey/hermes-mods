"""Fake-only Aurora transaction/collector coverage: never contacts a CP."""
from copy import deepcopy
import json
from pathlib import Path
import pytest
from plugins.runners import store as sm
from plugins.runners.health import State
from plugins.runners.collector import Collector
from plugins.runners.config import normalize
from plugins.runners.providers.base import ProviderResult

F = json.loads((Path(__file__).parents[1] / 'contracts/fixtures.json').read_text())

class FakeCP:
    namespace = 'test'
    def __init__(self, *args):
        self.calls = []
        self.records = {}
        self.cache = {}
        self.claims = []
        self.times = {}
        self.health = {}
        self.tombstones = {}
        self.protected = []
    def request(self, method, endpoint, **kw):
        self.calls.append((method, endpoint, deepcopy(kw)))
        p = kw.get('params', {})
        if endpoint.endswith('/retirement-protected'):
            return {'runner_ids': self.protected}
        if endpoint.endswith(('/batch-commit', '/batch-commit-retire')):
            data = kw['payload']
            for r in data['records']:
                self.records[r['kind'], r['key']] = deepcopy(r['payload'])
            for r in data.get('retirements', []):
                rid = r['runner_id']
                row = self.records.pop(('Runner', rid))
                self.tombstones[rid] = dict(row, retired_at=r['at'])
            for r in data['health']:
                self.health[r['runner_id']] = deepcopy(r['payload'])
            for r in data['cache']:
                self.cache[r['key']] = r['payload']
            return {'ok': True}
        if endpoint.endswith('/active'):
            return {'records': [v for (k, _), v in self.records.items() if k == p['kind'] and sm._active(k, v)]}
        if endpoint.endswith('/get'):
            return {'payload': self.records.get((p['kind'], p['key']))}
        if endpoint.endswith('/put-times'):
            return {'times': self.times}
        if endpoint.endswith('/batch-get'):
            return {'states': deepcopy(self.health)}
        if endpoint.endswith('/prune'):
            return {'removed': 0}
        if '/tombstones/' in endpoint:
            return {'payload': deepcopy(self.tombstones.get(endpoint.rsplit('/', 1)[1]))}
        if '/health/' in endpoint:
            return {'payload': deepcopy(self.health.get(endpoint.rsplit('/', 1)[1]))}
        raise AssertionError((method, endpoint, kw))
    def get_cache(self, key):
        return {'payload': self.cache.get(key)}
    def refresh_claim(self):
        return deepcopy(self.claims)
    def refresh_finish(self, *args):
        raise AssertionError('must not issue a second commit')

@pytest.fixture
def aurora(tmp_path, monkeypatch):
    monkeypatch.setattr(sm, 'aurora_runners_config', lambda p: ('http://example.com', 'test', 'test'))
    monkeypatch.setattr(sm, 'RunnersCPClient', FakeCP)
    with sm.Store(tmp_path / 'state.sqlite') as s:
        yield s

def writes(s):
    return [c for c in s.cp.calls if c[0] != 'GET' and not c[1].endswith('/batch-get')]

@pytest.mark.parametrize('operation', ['prune'])
def test_unsupported_transaction_operation_has_no_partial_write(aurora, operation):
    s = aurora
    with pytest.raises(sm.StoreError, match='unsupported'):
        with s.transaction():
            s.put('Runner', F['Runner'])
            if operation == 'retire':
                s.retire_runner(F['Runner']['id'])
            else:
                s.prune()
    assert writes(s) == []
    assert not s._tx_records

def test_staged_reads_nested_rollback_and_single_commit(aurora):
    s = aurora
    rid = F['Runner']['id']
    s.cp.records['Runner', rid] = dict(F['Runner'], display_name='old')
    s._health_prefetch = {rid: None}
    with s.transaction():
        s.put('Runner', F['Runner'], at=5)
        s.save_health(rid, State())
        with pytest.raises(ValueError):
            with s.transaction():
                s.put('Runner', dict(F['Runner'], display_name='rolled back'))
                s.save_health(rid, State(registration='missing'))
                raise ValueError('rollback')
        assert s.load_health(rid).registration != 'missing'
        assert s.get('Runner', rid) == F['Runner']
        assert s.active('Runner') == [F['Runner']]
        doc = s.get('Runner', rid)
        doc['display_name'] = 'mutated'
        assert s.get('Runner', rid) == F['Runner']
        assert not writes(s)
    assert len(writes(s)) == 1
    assert s.cp.records['Runner', rid] == F['Runner']

def test_outer_rollback_discards_records_health_and_cache(aurora):
    s = aurora
    with pytest.raises(ValueError):
        with s.transaction():
            s.put('Runner', F['Runner'])
            s.save_health(F['Runner']['id'], State())
            s._tx_cache['snapshot'] = '{}'
            raise ValueError()
    assert writes(s) == []
    assert not (s._tx_records or s._tx_health or s._tx_cache)

def test_collector_commits_snapshot_with_records(aurora):
    class Adapter:
        def enumerate(self, scope):
            return ProviderResult((F['Runner'],), True, None, 1000, 1)
    cfg = normalize(dict(schema_version=1, owner_gateway_id=F['Owner']['gateway_id'], owner_profile='example', scopes=[F['Scope']]))
    c = Collector(aurora, cfg, Adapter(), clock=lambda: 1000)
    snapshot = c._tick()
    calls = writes(aurora)
    assert len(calls) == 1
    batch = calls[0][2]['payload']
    assert batch['records'] and batch['health']
    assert json.loads(aurora.cp.cache['snapshot']) == snapshot

def test_collector_leaves_unsupported_refresh_unclaimed(aurora):
    class Adapter:
        def enumerate(self, scope):
            return ProviderResult((F['Runner'],), True, None, 1000, 1)
    cfg = normalize(dict(schema_version=1, owner_gateway_id=F['Owner']['gateway_id'], owner_profile='example', scopes=[F['Scope']]))
    c = Collector(aurora, cfg, Adapter(), clock=lambda: 1000)
    aurora.cp.claims = [dict(id='refresh', targets='[]', created=1000, state='pending')]
    def refuse_claim():
        raise AssertionError('unsupported refresh must not be claimed')
    aurora.cp.refresh_claim = refuse_claim
    c._tick()
    c._tick()
    assert len(writes(aurora)) == 2
    assert aurora.cp.claims[0]['state'] == 'pending'


def test_collector_retires_missing_runner_atomically(aurora):
    class Adapter:
        def enumerate(self, scope):
            return ProviderResult((), True, None, 10000, 1)
    cfg = normalize(dict(schema_version=1, owner_gateway_id=F['Owner']['gateway_id'], owner_profile='example', scopes=[F['Scope']]))
    c = Collector(aurora, cfg, Adapter(), clock=lambda: 10000)
    rid = F['Runner']['id']
    aurora.cp.records['Runner', rid] = deepcopy(F['Runner'])
    aurora.cp.times[rid] = 1
    # Isolate the retirement decision: every tick has an eligible missing runner.
    c._retirable = lambda *args: True
    c._tick()
    c._tick()
    assert ('Runner', rid) not in aurora.cp.records
    assert rid in aurora.cp.tombstones
    assert len(writes(aurora)) == 2
    assert writes(aurora)[0][1].endswith('/batch-commit-retire')
    assert writes(aurora)[1][1].endswith('/batch-commit')


def test_service_refresh_refuses_before_any_cp_call(tmp_path, monkeypatch):
    from plugins.runners import service
    monkeypatch.setattr(service, 'aurora_runners_config', lambda p: ('http://example.com', 'test', 'test'))
    monkeypatch.setattr(service, 'RunnersCPClient', lambda *a: pytest.fail('must refuse before contacting CP'))
    cfg = normalize(dict(schema_version=1, owner_gateway_id=F['Owner']['gateway_id'], owner_profile='example', scopes=[F['Scope']]))
    backend = service.Service(tmp_path / 'state.sqlite', cfg, clock=lambda: 1000)
    with pytest.raises(RuntimeError, match='aurora_transaction_refresh_unsupported'):
        backend.refresh(F['RefreshRequest'])

def test_bounded_absence_retirement_preserves_live_and_uncertain(aurora):
    from test_runner_retention import runner, Adapter, config, HOST
    clock = [10000.0]
    gone = [runner(n, lifecycle='unknown') for n in range(140)]
    live = [runner(n + 1000) for n in range(1002)]
    bound, fresh, busy, repairing, reserved, unobserved = [runner(n + 3000) for n in range(6)]
    bound['host_id'] = HOST
    unobserved['scope_id'] = 'scope_unconfigured'
    rows = gone + live + [bound, fresh, busy, repairing, reserved, unobserved]
    for row in rows:
        aurora.cp.records['Runner', row['id']] = deepcopy(row)
        aurora.cp.times[row['id']] = 1
    aurora.cp.times[fresh['id']] = 9999
    aurora.cp.records['Job', F['Job']['id']] = dict(F['Job'], assigned_runner_id=busy['id'], status='running')
    aurora.cp.records['Repair', F['Repair']['id']] = dict(F['Repair'], entity_id=repairing['id'], state='creating')
    aurora.cp.protected = [reserved['id']]
    adapter = Adapter(clock, live)
    c = Collector(aurora, config(), adapter, clock=lambda: clock[0])
    totals = []
    for _ in range(4):
        clock[0] += 30
        snapshot = c._tick()
        totals.append(len(aurora.cp.tombstones))
        assert json.loads(aurora.cp.cache['snapshot']) == snapshot
        assert len(snapshot['runners']) == len(rows) - totals[-1]
        assert {r['id'] for r in live}.issubset({r['id'] for r in snapshot['runners']})
    assert totals == [0, 64, 128, 140]
    assert all(aurora.cp.tombstones[r['id']]['lifecycle'] == 'unknown' for r in gone)
    assert all(aurora.cp.health[r['id']]['registration'] == 'missing' for r in gone)
    assert not ({r['id'] for r in gone} & set(snapshot['states']))
    assert not any(i['entity_id'] in aurora.cp.tombstones for i in aurora.active('Incident'))
    for call in writes(aurora):
        assert len(call[2]['payload'].get('retirements', [])) <= 64
    # Partial observations never turn prior absence into retirement authority.
    adapter.complete = False
    clock[0] += 7200
    c._tick()
    assert len(aurora.cp.tombstones) == 140


def test_staged_retirement_nested_and_outer_rollback(aurora):
    rid = F['Runner']['id']
    aurora.cp.records['Runner', rid] = deepcopy(F['Runner'])
    aurora.cp.times[rid] = 1
    with pytest.raises(ValueError):
        with aurora.transaction():
            with pytest.raises(ValueError):
                with aurora.transaction():
                    marker = aurora.retire_runner(rid, at=10000)
                    assert aurora.get('Runner', rid) is None
                    assert aurora.active('Runner') == []
                    assert aurora.tombstone(rid) == marker
                    with pytest.raises(sm.StoreError, match='retired_identity'):
                        aurora.put('Runner', F['Runner'])
                    raise ValueError()
            assert aurora.get('Runner', rid) == F['Runner']
            assert aurora.tombstone(rid) is None
            aurora.retire_runner(rid, at=10000)
            raise ValueError()
    assert not writes(aurora)
    assert not aurora._tx_retirements
    assert aurora.get('Runner', rid) == F['Runner']


def test_unsupported_retirement_server_never_commits_partial_state(aurora, monkeypatch):
    rid = F['Runner']['id']
    aurora.cp.records['Runner', rid] = deepcopy(F['Runner'])
    aurora.cp.times[rid] = 1
    original = aurora.cp.request
    def request(method, endpoint, **kw):
        if endpoint.endswith('/batch-commit-retire'):
            raise sm.CPHTTPError(404, 'unsupported')
        return original(method, endpoint, **kw)
    monkeypatch.setattr(aurora.cp, 'request', request)
    with pytest.raises(sm.CPHTTPError):
        with aurora.transaction():
            aurora.retire_runner(rid, at=10000)
            aurora.save_health(rid, State(registration='missing'))
            aurora._tx_cache['snapshot'] = '{}'
    assert aurora.get('Runner', rid) == F['Runner']
    assert not aurora.cp.cache
    assert not aurora.cp.tombstones
    assert not aurora.cp.health
    assert not aurora._tx_retirements


def test_config_binding_and_incident_history_preserved(aurora):
    from test_runner_retention import runner, Adapter, config, HOST
    clock = [10000.0]
    bound, gone = runner(4000), runner(4001)
    cfg = config()
    cfg['bindings'] = [dict(runner_id=bound['id'], host_id=HOST)]
    for row in (bound, gone):
        aurora.cp.records['Runner', row['id']] = row
        aurora.cp.times[row['id']] = 1
    # Neither a real transition-bearing investigation nor another dimension resolves.
    for n, dimension, transitions in [(1, 'investigation', [deepcopy(F['Transition'])]), (2, 'example', [])]:
        key = 'incident_' + format(n, '016x')
        aurora.cp.records['Incident', key] = dict(F['Incident'], id=key, entity_id=gone['id'], dimension=dimension, transitions=transitions)
    c = Collector(aurora, cfg, Adapter(clock), clock=lambda: clock[0])
    for _ in range(3):
        clock[0] += 30
        c._tick()
    assert aurora.get('Runner', bound['id']) is not None
    assert gone['id'] in aurora.cp.tombstones
    retained = [i for i in aurora.active('Incident') if i['entity_id'] == gone['id']]
    assert len(retained) == 2


def test_direct_retirement_batch_limit_rolls_back(aurora):
    from test_runner_retention import runner
    for n in range(65):
        row = runner(n)
        aurora.cp.records['Runner', row['id']] = row
        aurora.cp.times[row['id']] = 1
    with pytest.raises(sm.StoreError, match='retirement_batch_limit'):
        with aurora.transaction():
            for n in range(65):
                aurora.retire_runner(runner(n)['id'], at=10000, expected_updated_at=1)
    assert len(aurora.active('Runner')) == 65
    assert not writes(aurora)
    assert not aurora._tx_retirements


