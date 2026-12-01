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
    def request(self, method, endpoint, **kw):
        self.calls.append((method, endpoint, deepcopy(kw)))
        p = kw.get('params', {})
        if endpoint.endswith('/batch-commit'):
            data = kw['payload']
            for r in data['records']:
                self.records[r['kind'], r['key']] = deepcopy(r['payload'])
            for r in data['cache']:
                self.cache[r['key']] = r['payload']
            return {'ok': True}
        if endpoint.endswith('/active'):
            return {'records': [v for (k, _), v in self.records.items() if k == p['kind']]}
        if endpoint.endswith('/get'):
            return {'payload': self.records.get((p['kind'], p['key']))}
        if endpoint.endswith('/put-times'):
            return {'times': {}}
        if endpoint.endswith('/batch-get'):
            return {'states': {}}
        if endpoint.endswith('/prune'):
            return {'removed': 0}
        if '/tombstones/' in endpoint or '/health/' in endpoint:
            return {'payload': None}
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

@pytest.mark.parametrize('operation', ['retire', 'prune'])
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


def test_collector_retains_missing_runner_without_stalling_observations(aurora):
    class Adapter:
        def enumerate(self, scope):
            return ProviderResult((), True, None, 10000, 1)
    cfg = normalize(dict(schema_version=1, owner_gateway_id=F['Owner']['gateway_id'], owner_profile='example', scopes=[F['Scope']]))
    c = Collector(aurora, cfg, Adapter(), clock=lambda: 10000)
    rid = F['Runner']['id']
    aurora.cp.records['Runner', rid] = deepcopy(F['Runner'])
    # Isolate the retirement decision: every tick has an eligible missing runner.
    c._retirable = lambda *args: True
    c._tick()
    c._tick()
    assert ('Runner', rid) in aurora.cp.records
    assert len(writes(aurora)) == 2
    assert all(call[1].endswith('/batch-commit') for call in writes(aurora))


def test_service_refresh_refuses_before_any_cp_call(tmp_path, monkeypatch):
    from plugins.runners import service
    monkeypatch.setattr(service, 'aurora_runners_config', lambda p: ('http://example.com', 'test', 'test'))
    monkeypatch.setattr(service, 'RunnersCPClient', lambda *a: pytest.fail('must refuse before contacting CP'))
    cfg = normalize(dict(schema_version=1, owner_gateway_id=F['Owner']['gateway_id'], owner_profile='example', scopes=[F['Scope']]))
    backend = service.Service(tmp_path / 'state.sqlite', cfg, clock=lambda: 1000)
    with pytest.raises(RuntimeError, match='aurora_transaction_refresh_unsupported'):
        backend.refresh(F['RefreshRequest'])
