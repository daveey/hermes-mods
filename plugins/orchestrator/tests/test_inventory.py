"""Cross-gateway inventory exercises plugins/hub-sync and the public status validator."""
import hashlib
import asyncio
import importlib.util
import json
import sqlite3
from types import SimpleNamespace

import pytest
from test_snapshot_and_stream import api, fixture_adapter, run


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def outcome(gateway, profile, sid, kind='running'):
    return {'status': {'status_version': 1, 'revision': 4, 'generation': 1,
        'identity': {'gateway': gateway, 'profile': profile, 'session_id': sid, 'owner_epoch': 'e'},
        'kind': kind, 'coverage': {'state': 'complete', 'reasons': []},
        'presentation': {'stripe': 'none', 'reason_codes': []}}}


@pytest.fixture
def real_producers(tmp_path, monkeypatch):
    root = api.ROOT
    support = load(root / 'hub-sync/tests/conftest.py', 'inventory_support')
    fake = load(root / 'hub-sync/tests/fake_hermes_hub.py', 'inventory_client')
    state = tmp_path / 'state'
    state.mkdir()
    support.build_db(state / 'hub.db', fake.SCHEMA)
    monkeypatch.setenv('HERMES_HUB_STATE', str(state))
    hv = load(root / 'hub-sync/hubview.py', 'inventory_hubview')
    monkeypatch.setattr(hv, 'load_client', lambda: fake)
    monkeypatch.setattr(hv, '_now', lambda: support.NOW)
    model = load(root / 'session-panel/model.py', 'inventory_model')
    sync = load(root / 'hub-sync/dashboard/plugin_api.py', 'inventory_sync_api')
    monkeypatch.setattr(sync, '_read', lambda kind, *args: hv.sessions(*args))
    monkeypatch.setattr(api, 'producer', lambda name: sync if name == 'hub-sync' else
                        SimpleNamespace(_load_feed=lambda: SimpleNamespace(_model=lambda: model)))
    return hv, state


def test_actual_hub_sync_inventory_and_owner_routes(real_producers):
    hv, state = real_producers
    db = sqlite3.connect(state / 'hub.db')
    for gateway, profile in [('mini', 'default'), ('cloud', 'alpha')]:
        raw = {'id': 'chat', 'profile': profile, 'title': gateway + ' title', 'activity': 1700000000,
               'outcome': outcome(gateway, profile, 'chat'), 'status': 'done'}
        db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                   (gateway, 'sessions', profile + '/chat', 1, 1, json.dumps(raw), 1700000000000))
    db.commit()
    db.close()
    adapter = fixture_adapter()
    adapter.inventory = api.read_inventory
    panel = adapter.sessions()
    panel['bundles']['chat']['bundle'].update(gateway='mini', profile='default')
    adapter.requests = lambda _: {'chat': [{'requestId': 'ask', 'revision': 1, 'state': 'open',
        'owner': {'gatewayId': 'cloud', 'profile': 'alpha', 'storedSessionId': 'chat'}}]}
    result = run(adapter)
    rows = [r for r in result['sessions'] if r['session_id'] == 'chat']
    assert {r['key'] for r in rows} == {'mini/default/chat', 'cloud/alpha/chat'}
    assert {r['title'] for r in rows} == {'mini title', 'cloud title'}
    assert all(r['state'] == 'running' and 'mode' not in r['route'] for r in rows)
    request = next(r for r in result['human'] if r.get('request'))
    assert request['route']['gatewayId'] == 'cloud'
    assert request['route']['targetProfile'] == 'alpha'
    assert sum(r['key'] == 'cloud/alpha/chat' for r in result['sessions']) == 1
    # Historical booleans never manufacture a current running state.
    assert next(r for r in result['sessions'] if r['session_id'] == 's_mini')['state'] == 'unknown'
    assert result['totals']['running'] is None


@pytest.mark.parametrize('failure', [None, {'available': False}, {'warming': True},
    {'available': True, 'sessions': [], 'stale': True},
    {'available': True, 'sessions': [], 'partial': True}])
def test_global_unknown_local_fallback_and_recovery(real_producers, failure):
    adapter = fixture_adapter()
    adapter.inventory = lambda: {'available': True, 'sessions': []}
    healthy = run(adapter)
    adapter.inventory = lambda: failure
    missing = run(adapter)
    assert missing['sessions']  # local panel remains useful
    source = next(s for s in missing['sources'] if s['name'] == 'session-inventory')
    assert source['state'] == 'unknown' and 'global' in source['reason']
    assert missing['totals']['sessions'] is None
    assert missing['totals']['filtered']['running'] is None
    adapter.inventory = lambda: {'available': True, 'sessions': []}
    assert run(adapter)['cursor'] == healthy['cursor']


@pytest.mark.parametrize('local_bundle', [False, True])
def test_remote_decision_display_and_local_merge(real_producers, local_bundle):
    adapter = fixture_adapter()
    bundle = {'session': 'ask', 'gateway': 'remote', 'profile': 'work',
              'wait': {'wait_state': 'human'}, 'tasks': []}
    adapter.sessions = lambda: {'bundles': {'ask': {'bundle': bundle}} if local_bundle else {}}
    adapter.requests = lambda _: {}
    adapter.inventory = lambda: {'available': True, 'sessions': [
        {'id': 'ask', 'gateway': 'remote', 'profile': 'work',
         'outcome': outcome('remote', 'work', 'ask', 'decision')}]}
    result = run(adapter)
    assert len(result['human']) == 1
    row = result['human'][0]
    assert row['key'] == 'remote/work/ask' and row['state'] == 'human'
    assert row['canonical_status']['kind'] == 'decision'
    assert row['route']['gatewayId'] == 'remote'
    assert row['route']['targetProfile'] == 'work'
    assert 'request' not in row  # display classification is not action authority
    assert result['totals']['human'] == 1
    assert not result['sessions']


@pytest.mark.parametrize('failure', ['missing', 'foreign', 'stale', 'coverage'])
def test_unknown_status_counts_named_coverage_and_recovery(real_producers, failure):
    adapter = fixture_adapter()
    adapter.sessions = lambda: {'bundles': {}}
    adapter.requests = lambda _: {}
    raw = {'id': 'ask', 'gateway': 'remote', 'profile': 'work',
           'outcome': outcome('remote', 'work', 'ask')}
    adapter.inventory = lambda: {'available': True, 'sessions': [raw]}
    healthy = run(adapter)
    if failure == 'missing':
        raw.pop('outcome')
    elif failure == 'foreign':
        raw['outcome']['status']['identity']['gateway'] = 'foreign'
    elif failure == 'stale':
        raw['stale'] = True
    else:
        raw['outcome']['status']['coverage']['state'] = 'unknown'
    missing = run(adapter)
    for totals in [missing['totals'], missing['totals']['filtered']]:
        assert totals['human'] is None and totals['machinery'] is None
        assert totals['running'] is None
        assert totals['sessions'] == 1  # structural coverage is independent
    source = next(s for s in missing['sources'] if s['name'] == 'session-inventory-status')
    assert source['state'] == 'unknown' and 'canonical status' in source['reason']
    assert source['missing_sessions'] == ['remote/work/ask']
    assert missing['sessions'][0]['state'] == 'unknown'
    raw.pop('stale', None)
    raw['outcome'] = outcome('remote', 'work', 'ask')
    recovered = run(adapter)
    assert recovered['cursor'] == healthy['cursor']
    assert api.delta(missing, recovered)['changes']['sources'] == recovered['sources']


def test_inventory_read_is_bounded_and_uses_full_projection(monkeypatch):
    calls = []
    async def get_sessions(**kwargs):
        calls.append(kwargs)
        return {'available': True, 'sessions': []}
    monkeypatch.setattr(api, 'producer', lambda _: SimpleNamespace(get_sessions=get_sessions))
    assert asyncio.run(api.read_inventory())['available']
    assert calls == [dict(gateway=None, exclude=None, archived=0, limit=5000, projection='orchestrator')]
    async def slow(**kwargs):
        await asyncio.sleep(10)
    monkeypatch.setattr(api, 'INVENTORY_TIMEOUT', .001)
    monkeypatch.setattr(api, 'producer', lambda _: SimpleNamespace(get_sessions=slow))
    with pytest.raises(TimeoutError):
        asyncio.run(api.read_inventory())


def test_canonical_owner_coverage_and_staleness_fail_closed(real_producers):
    raw = {'id': 'same', 'gateway': 'mini', 'profile': 'default', 'running': True,
           'status': 'running', 'outcome': outcome('mini', 'default', 'same')}
    value = {'available': True, 'sessions': [raw]}
    assert api.canonical_inventory_rows(value)[0]['state'] == 'running'
    raw['outcome']['status']['identity']['gateway'] = 'foreign'
    assert api.canonical_inventory_rows(value)[0]['state'] == 'unknown'
    raw['outcome'] = outcome('mini', 'default', 'same')
    raw['outcome']['status']['coverage']['state'] = 'unknown'
    assert api.canonical_inventory_rows(value)[0]['state'] == 'unknown'
    raw['outcome'] = outcome('mini', 'default', 'same')
    raw['stale'] = True
    assert api.canonical_inventory_rows(value)[0]['state'] == 'unknown'
    assert not api.inventory_complete({'available': True, 'sessions': [{'id': 'ownerless'}]})
    assert not api.inventory_complete({'available': True, 'sessions': [raw] * api.INVENTORY_LIMIT})


@pytest.mark.parametrize('count', [5000, 5001])
def test_cap_never_manufactures_zero(real_producers, count):
    adapter = fixture_adapter()
    raw = {'id': 'chat', 'gateway': 'mini', 'profile': 'default',
           'outcome': outcome('mini', 'default', 'chat')}
    adapter.inventory = lambda: {'available': True, 'sessions': [raw] * count}
    result = run(adapter)
    assert all(result['totals'][k] is None for k in ('human', 'machinery', 'sessions', 'running'))


@pytest.mark.parametrize('split_profiles', [False, True])
@pytest.mark.parametrize('certified', [False, True])
def test_worker_exclusion_happens_before_producer_cap(real_producers, split_profiles, certified):
    hv, state = real_producers
    with sqlite3.connect(state / 'hub.db') as db:
        db.execute("DELETE FROM published WHERE coll='sessions'")
        db.execute("DELETE FROM replica WHERE coll='sessions'")
        for i in range(5100):
            profile = 'p' + str(i % 4) if split_profiles else 'default'
            raw = {'id': str(i), 'profile': profile, 'source': 'kanban', 'activity': 1800000000}
            db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                       ('mini', 'sessions', profile + '/' + str(i), 1, i + 1, json.dumps(raw), 1700000000000))
        raw = {'id': 'user', 'profile': 'default', 'source': 'desktop',
               'outcome': outcome('mini', 'default', 'user')}
        db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                   ('mini', 'sessions', 'default/user', 1, 6000, json.dumps(raw), 1700000000000))
        if certified:
            # Every known gateway/profile, including zero-row scopes, needs
            # owner authority; filtering a short legacy array is never enough.
            gateways = hv._with_view(lambda view: {'names': {r['gateway'] for r in view.gateways()}})['names']
            gateways.add('mini')
            db.execute("DELETE FROM published WHERE coll='gateway'")
            db.execute("DELETE FROM replica WHERE coll='gateway'")
            for gw in gateways:
                profiles = ['default'] + (['p0', 'p1', 'p2', 'p3'] if gw == 'mini' and split_profiles else [])
                scopes = []
                for profile in profiles:
                    records = [{**raw, 'gateway': 'mini'}] if gw == 'mini' and profile == 'default' else []
                    scopes.append({'profile': profile, 'state': 'complete', 'observed_at': hv._now(),
                        'total': len(records), 'emitted': len(records), 'limit': 2000,
                        'digest': hashlib.sha256(json.dumps(records, sort_keys=True, separators=(',', ':')).encode()).hexdigest()})
                info = {'profiles': profiles, 'session_inventory': {'version': 1, 'scope': 'user-facing', 'scopes': scopes}}
                if gw == 'laptop':
                    db.execute('INSERT INTO published(coll,key,data) VALUES (?,?,?)', ('gateway', 'info', json.dumps(info)))
                else:
                    db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                        (gw, 'gateway', 'info', 1, 7000, json.dumps(info), 1700000000000))
            row = {**raw, 'session_inventory_record': {**raw, 'gateway': 'mini'}}
            db.execute("UPDATE replica SET data=? WHERE gw='mini' AND coll='sessions' AND key='default/user'", (json.dumps(row),))
    assert len(hv.sessions(limit=5000)['sessions']) == 5000
    if certified:
        inventory = hv.sessions(limit=5000, projection='orchestrator')
        assert not inventory['partial'], inventory['session_inventory']['scopes']
    adapter = fixture_adapter()
    adapter.inventory = api.read_inventory
    result = run(adapter)
    expected = 'healthy' if certified else 'unknown'
    assert next(s for s in result['sources'] if s['name'] == 'session-inventory')['state'] == expected
    assert all((result['totals'][k] is not None) is certified for k in ('human', 'machinery', 'sessions'))
    assert any(r['key'] == 'mini/default/user' for r in result['sessions'])
    assert result['inventory_scope'] == 'user-facing'
    # A projection can still be partial: do not trust a missing/lying has_more.
    assert not api.inventory_complete({'available': True, 'sessions': [raw], 'total': 2})


@pytest.mark.parametrize('status,stale,expected', [('blocked', False, True), ('done', False, False),
                                                ('blocked', True, False)])
def test_lane_human_request_without_panel_bundle(real_producers, status, stale, expected):
    adapter = fixture_adapter()
    lanes = adapter.lanes()
    lanes['cards'] = [{'id': 'orphan', 'board': 'default', 'title': 'Need owner',
        'attention': {'id': 'orphan', 'status': status, 'stale': stale,
            'human_request': {'action': 'Choose A or B', 'why_human': 'Owner choice',
                             'interaction': 'reply', 'scope': 'Fixture', 'evidence': 'Fixture'}}}]
    result = run(adapter)
    assert ('orphan' in {r['key'] for r in result['human']}) is expected
    if expected:
        row = next(r for r in result['human'] if r['key'] == 'orphan')
        assert row['state'] == 'human' and row['card']['board'] == 'default'
        assert result['totals']['human'] == 3


def test_status_and_attention_do_not_bootstrap_legacy_feed(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('legacy feed/import must not be used for pure presentation')
    monkeypatch.setattr(api, 'producer', forbidden)
    raw = {'id': 'chat', 'gateway': 'mini', 'profile': 'default',
           'outcome': outcome('mini', 'default', 'chat')}
    assert api.canonical_inventory_rows({'sessions': [raw]})[0]['state'] == 'running'
    adapter = fixture_adapter()
    lanes = adapter.lanes()
    lanes['cards'] = [{'id': 'orphan', 'attention': {'id': 'orphan', 'status': 'blocked',
        'human_request': {'action': 'Choose A', 'why_human': 'Owner choice', 'interaction': 'reply',
                         'scope': 'Fixture', 'evidence': 'Fixture'}}}]
    assert any(r['key'] == 'orphan' for r in run(adapter)['human'])
