"""Offline API boundary tests; core auth functions loaded without server startup."""
import ast
import hmac
import importlib.util
import json
import os
from pathlib import Path
import sys
import types

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from plugins.runners.config import normalize
from plugins.runners.service import Service
from plugins.runners.store import Store

ROOT = Path(__file__).parents[1]
F = json.loads((ROOT / 'contracts/fixtures.json').read_text())
PREFIX = '/api/plugins/runners/v1'


def resolve_core_auth_source() -> Path:
    """Exact core auth source, never a mock.

    CI sets RUNNERS_CORE_WEB_SERVER to a pinned NousResearch/hermes-agent
    web_server.py. A developer machine falls back to the installed checkout.
    A missing file fails closed so the suite cannot pass by skipping auth.
    """
    override = os.environ.get('RUNNERS_CORE_WEB_SERVER')
    if override:
        path = Path(override)
    else:
        root = os.environ.get('RUNNERS_CORE_ROOT')
        path = (Path(root) / 'hermes_cli/web_server.py') if root else (
            Path.home() / '.hermes/hermes-agent/hermes_cli/web_server.py')
    if not path.is_file():
        raise FileNotFoundError(
            f'core auth source missing at {path}; set RUNNERS_CORE_WEB_SERVER '
            'to hermes_cli/web_server.py (CI pins NousResearch/hermes-agent)')
    return path


def test_missing_core_auth_source_names_the_provision_contract(tmp_path, monkeypatch):
    missing = tmp_path / 'absent.py'
    monkeypatch.setenv('RUNNERS_CORE_WEB_SERVER', str(missing))
    with pytest.raises(FileNotFoundError, match='RUNNERS_CORE_WEB_SERVER'):
        resolve_core_auth_source()


def test_core_auth_source_prefers_the_explicit_override(tmp_path, monkeypatch):
    source = tmp_path / 'web_server.py'
    source.write_text('def _require_token(request):\n    return None\n')
    monkeypatch.setenv('RUNNERS_CORE_WEB_SERVER', str(source))
    assert resolve_core_auth_source() == source


@pytest.fixture
def api(monkeypatch, tmp_path):
    # Execute the exact core auth implementation, not a permissive mock.
    core = resolve_core_auth_source()
    # Auth now lazily imports dashboard_auth during requests. Keep the selected
    # core importable for the fixture lifetime, after mods' plugins package so
    # core's own plugins package cannot shadow the implementation under test.
    if (core.parent / '__init__.py').is_file():
        monkeypatch.setattr(sys, 'path', [*sys.path, str(core.resolve().parents[1])])
    tree = ast.parse(core.read_text())
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in
             ('_require_token', '_has_valid_session_token')]
    module = types.ModuleType('hermes_cli.web_server')
    module.__dict__.update(hmac=hmac, Request=Request, HTTPException=HTTPException,
                           _SESSION_TOKEN='fictional-test-token', _SESSION_HEADER_NAME='x-hermes-session-token')
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(core), 'exec'), module.__dict__)
    monkeypatch.setitem(sys.modules, 'hermes_cli.web_server', module)
    spec = importlib.util.spec_from_file_location('runners_test_api', ROOT / 'dashboard/plugin_api.py')
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    cfg = normalize(dict(schema_version=1, owner_gateway_id=F['Owner']['gateway_id'], owner_profile='example'))
    path = tmp_path / 'state.sqlite'
    from plugins.runners.collector import initialize
    with Store(path) as store:
        initialize(store)
    service = Service(path, cfg)
    api._real_service = api.service
    monkeypatch.setattr(api, 'service', lambda: service)
    monkeypatch.setattr(api, 'active_profile', lambda: 'example', raising=False)
    app = FastAPI()
    @app.middleware('http')
    async def verified_state(request, call_next):
        if request.headers.get('test-session') == 'verified':
            request.state.session = object()
            request.app.state.auth_required = True
        else:
            request.app.state.auth_required = False
        return await call_next(request)
    app.include_router(api.router, prefix='/api/plugins/runners')
    return api, TestClient(app), service


TOKEN = {'x-hermes-session-token': 'fictional-test-token'}


def test_enrollment_discovery_missing_config_is_not_an_outage(disk_api):
    _, client, path, _, _, _ = disk_api
    path.unlink()
    assert client.get(PREFIX + '/enrollment').status_code == 401
    response = client.get(PREFIX + '/enrollment', headers=TOKEN)
    assert response.status_code == 200
    assert response.json() == {'contract_version': 1, 'profile': 'example', 'enrolled': False, 'capabilities': []}


def test_enrollment_discovery_reports_owner_without_store(disk_api):
    _, client, path, _, config, _ = disk_api
    (path.parent / 'runners/state.sqlite').unlink()
    response = client.get(PREFIX + '/enrollment', headers=TOKEN)
    assert response.status_code == 200
    assert response.json() == {'contract_version': 1, 'profile': 'example', 'enrolled': True,
                               'capabilities': ['inventory', 'inspect', 'refresh'], 'features': {'repair_sessions': False}}
    assert not (path.parent / 'runners/state.sqlite').exists()


def test_enrollment_discovery_does_not_hide_invalid_config(disk_api):
    _, client, path, _, _, _ = disk_api
    path.write_text('schema_version: invalid\n')
    assert client.get(PREFIX + '/enrollment', headers=TOKEN).status_code == 503


def test_enrollment_discovery_fences_wrong_profile(disk_api, monkeypatch):
    module, client, _, _, _, _ = disk_api
    monkeypatch.setattr(module, 'active_profile', lambda: 'other')
    assert client.get(PREFIX + '/enrollment', headers=TOKEN).status_code == 403


def test_auth_and_cached_inventory(api):
    _, client, _ = api
    assert client.get(PREFIX + '/inventory').status_code == 401
    assert client.get(PREFIX + '/inventory?token=fictional-test-token', headers={'connection-id': 'local'}).status_code == 401
    r = client.get(PREFIX + '/inventory', headers=TOKEN)
    assert r.status_code == 200
    assert r.json()['data']['state'] == 'not_configured'


@pytest.mark.parametrize('origin', ['https://testserver', 'http://evil.example', 'null', 'http://testserver?x=y', 'http://testserver#x', 'http://['])
def test_bad_origin(api, origin):
    _, client, _ = api
    assert client.get(PREFIX + '/inventory', headers={**TOKEN, 'origin': origin}).status_code == 403


def test_cookie_csrf_cannot_be_bypassed_by_fake_header(api):
    _, client, _ = api
    for extra in ({}, {'authorization': 'garbage'}, {'x-hermes-session-token': 'wrong'}):
        r = client.post(PREFIX + '/refresh', json=F['RefreshRequest'], headers={'test-session': 'verified', **extra})
        assert r.status_code == 403


def test_profile_owner_fenced(api, monkeypatch):
    module, client, service = api
    monkeypatch.setattr(module, 'active_profile', lambda: 'other')
    for method, route in [('get', '/inventory'), ('get', '/runners/' + F['Runner']['id']), ('post', '/refresh')]:
        kwargs = {'json': F['RefreshRequest']} if method == 'post' else {}
        assert getattr(client, method)(PREFIX + route, headers=TOKEN, **kwargs).status_code == 403


def test_validation_and_safe_errors(api):
    _, client, _ = api
    assert client.get(PREFIX + '/runners/not-an-id', headers=TOKEN).status_code == 400
    assert client.get(PREFIX + '/runners/' + F['Runner']['id'], headers=TOKEN).status_code == 404
    assert client.post(PREFIX + '/refresh', headers=TOKEN, json={'target_ids': [], 'idempotency_key': 'bad'}).status_code == 400


def test_missing_store_is_unavailable(api):
    _, client, service = api
    service.path = Path(service.path).parent / 'absent.sqlite'
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 503
    assert not service.path.exists()


def test_cached_inspect_and_refresh_round_trip(api):
    from plugins.runners.collector import Collector
    from plugins.runners.providers.base import ProviderResult
    from plugins.runners.models import validate
    _, client, service = api
    service.config['scopes'] = [F['Scope']]
    class FixtureAdapter:
        calls = 0
        def enumerate(self, scope):
            self.calls += 1
            return ProviderResult((F['Runner'],), True, None, 1000, 1)
    adapter = FixtureAdapter()
    with Store(service.path) as store:
        Collector(store, service.config, adapter, clock=lambda: 1000).tick()
    service.clock = lambda: 1001
    response = client.get(PREFIX + '/runners/' + F['Runner']['id'], headers=TOKEN)
    assert response.status_code == 200
    validate('InspectResponse', response.json())
    payload = dict(target_ids=[F['Scope']['id']], idempotency_key='request_' + 'a' * 16)
    cookie = {'test-session': 'verified', 'origin': 'http://testserver'}
    first = client.post(PREFIX + '/refresh', headers=cookie, json=payload)
    assert first.status_code == 200
    validate('RefreshResponse', first.json())
    second = client.post(PREFIX + '/refresh', headers=TOKEN, json=payload)
    assert second.status_code == 200
    assert first.json()['data']['id'] == second.json()['data']['id']
    assert second.json()['data']['state'] == 'pending'
    with Store(service.path) as store:
        assert store.connection.execute('SELECT count(*) FROM collector_refresh').fetchone()[0] == 1
    assert adapter.calls == 1  # HTTP never calls the provider or runs the collector.


@pytest.fixture
def disk_api(api, monkeypatch, tmp_path):
    import yaml
    from plugins.runners.config import ConfigFile
    module, client, backend = api
    home = tmp_path / 'home'
    (home / 'runners').mkdir(parents=True)
    backend.path.replace(home / 'runners/state.sqlite')
    path = home / 'runners.yaml'
    path.write_text(yaml.safe_dump(backend.config))
    constants = types.ModuleType('hermes_constants')
    constants.get_hermes_home = lambda: home
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    monkeypatch.setattr(module, 'service', module._real_service)
    monkeypatch.setattr(module, '_backend', lambda: (ConfigFile, Service))
    calls = []
    load = ConfigFile.load
    def counted(self):
        calls.append(self.path)
        return load(self)
    monkeypatch.setattr(ConfigFile, 'load', counted)
    return module, client, path, calls, backend.config, constants


def test_disk_config_is_cached_and_detached(disk_api):
    module, client, path, calls, cfg, _ = disk_api
    for _ in range(3):
        assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 200
    assert len(calls) == 1
    module.service().config['features']['observe'] = False
    assert module.service().config['features']['observe'] is True
    assert len(calls) == 1


def test_detached_mutated_config_does_not_contaminate_the_inventory_memo(disk_api, monkeypatch):
    """Real service() factory: a detached caller that mutates its own config copy (a 1 s inventory TTL) must
    not be keyed by the cached fingerprint of the original config, or its stale result is memoized and served
    to the next service() on the unmutated config."""
    from datetime import datetime
    from plugins.runners.config import ConfigFile
    module, _, path, _, _, _ = disk_api
    from copy import deepcopy
    from plugins.runners.collector import Collector
    from test_collector import Adapter
    seed = ConfigFile(path).load()
    seed['hosts'] = [deepcopy(F['Host'])]
    with Store(path.parent / 'runners/state.sqlite') as store:
        Collector(store, seed, Adapter(), clock=lambda: 1000, host_probe=lambda host: {}).tick()
    now = [1000]
    class Clocked(Service):
        def __init__(self, *a, **kw):
            super().__init__(*a, clock=lambda: now[0], **kw)
    monkeypatch.setattr(module, '_backend', lambda: (ConfigFile, Clocked))
    observed = datetime.fromisoformat(module.service().inventory()['meta']['observed_at'].replace('Z', '+00:00')).timestamp()
    ttl = module.service().config['thresholds']['inventory_stale_seconds']
    assert ttl > 5
    now[0] = observed + 2  # inside the real TTL, outside the mutated one
    a = module.service()
    a.config['thresholds']['inventory_stale_seconds'] = 1
    assert a.inventory()['meta']['freshness'] == 'stale'
    b = module.service()
    assert b.config['thresholds']['inventory_stale_seconds'] == ttl
    assert b.inventory()['meta']['freshness'] == 'fresh'
    assert b.inventory()['meta']['freshness'] == b._inventory(b._owned(b._read().snapshot))['meta']['freshness']
    # the cached fingerprint is still used when the caller promises not to mutate
    cached = module._config_cache[next(iter(module._config_cache))]
    assert module.service(detached=False)._fingerprint is cached[2]


def test_other_profile_config_failure_does_not_evict_the_owner_config(disk_api, tmp_path):
    """Every profile's fleet poll calls service(); profiles without runners.yaml raise. That used to
    clear the one shared cache entry, so the owner re-parsed its config on each poll."""
    module, client, path, calls, cfg, constants = disk_api
    owner_home = constants.get_hermes_home()
    other = tmp_path / 'other-home'
    other.mkdir()
    for _ in range(3):
        constants.get_hermes_home = lambda: other
        with pytest.raises(OSError):
            module.service()
        constants.get_hermes_home = lambda: owner_home
        module.service()
    assert len(calls) == 1


def test_profiles_without_config_never_wait_for_the_owner_parse(disk_api, tmp_path, monkeypatch):
    """Desktop polls fleet for every profile at once. Right after a backend restart the owner's
    runners.yaml parse is slow; the other profiles (no runners.yaml) must answer at once instead of
    queueing behind it on a module-wide lock and hitting Desktop's 5 s request timeout together."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from plugins.runners.config import ConfigFile
    module, client, path, calls, cfg, constants = disk_api
    owner_home = constants.get_hermes_home()
    local = threading.local()
    constants.get_hermes_home = lambda: getattr(local, 'home', owner_home)
    parsing = threading.Event()
    load = ConfigFile.load
    def slow(self):
        parsing.set()
        time.sleep(2.0)
        return load(self)
    monkeypatch.setattr(ConfigFile, 'load', slow)
    others = []
    for i in range(9):
        (tmp_path / f'profile-{i}').mkdir()
        others.append(tmp_path / f'profile-{i}')
    def poll(home):
        local.home = home
        started = time.monotonic()
        try:
            module.service()
            outcome = 'ok'
        except FileNotFoundError:
            outcome = 'missing'
        return outcome, time.monotonic() - started
    with ThreadPoolExecutor(max_workers=10) as pool:
        owner = pool.submit(poll, owner_home)
        assert parsing.wait(5)
        results = list(pool.map(poll, others))
        assert owner.result()[0] == 'ok'
    assert all(outcome == 'missing' for outcome, _ in results)
    assert max(elapsed for _, elapsed in results) < 0.5, results


def test_atomic_replace_same_size_mtime_invalidates(disk_api):
    import os
    module, client, path, calls, cfg, _ = disk_api
    assert module.service().config['config_revision'] == 1
    before = path.stat()
    replacement = path.with_suffix('.next')
    replacement.write_text(path.read_text().replace('config_revision: 1', 'config_revision: 2'))
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    replacement.replace(path)
    assert module.service().config['config_revision'] == 2
    assert len(calls) == 2


@pytest.mark.parametrize('failure', ['malformed', 'missing', 'schema'])
def test_config_failure_never_serves_stale(disk_api, failure):
    module, client, path, calls, cfg, _ = disk_api
    original = path.read_text()
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 200
    if failure == 'missing':
        path.unlink()
    else:
        path.write_text('[: invalid' if failure == 'malformed' else 'schema_version: 999')
    for _ in range(2):
        assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code in (400, 503)
    path.write_text(original)
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 200


def test_config_replacement_during_load_is_rejected(disk_api, monkeypatch):
    from plugins.runners.config import ConfigFile
    module, client, path, calls, cfg, _ = disk_api
    load = ConfigFile.load
    def racing(self):
        result = load(self)
        path.write_text(path.read_text().replace('config_revision: 1', 'config_revision: 2'))
        return result
    monkeypatch.setattr(ConfigFile, 'load', racing)
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 503
    monkeypatch.setattr(ConfigFile, 'load', load)
    assert module.service().config['config_revision'] == 2


def test_cache_profile_and_home_are_fenced(disk_api, monkeypatch):
    module, client, path, calls, cfg, constants = disk_api
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 200
    monkeypatch.setattr(module, 'active_profile', lambda: 'other')
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 403
    assert len(calls) == 2
    monkeypatch.setattr(module, 'active_profile', lambda: 'example')
    constants.get_hermes_home = lambda: path.parent / 'absent'
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 503


@pytest.mark.parametrize('field,value', [('owner_epoch', 2), ('config_revision', 2),
                                        ('owner_gateway_id', '00000000-0000-4000-8000-000000000002')])
def test_cached_config_preserves_snapshot_owner_fence(disk_api, field, value):
    import yaml
    module, client, path, calls, cfg, _ = disk_api
    snapshot = {'owner': {k: cfg[k] for k in
                ('owner_gateway_id', 'owner_profile', 'owner_epoch', 'config_revision')}}
    with Store(path.parent / 'runners/state.sqlite') as store:
        store.connection.execute("INSERT OR REPLACE INTO collector_cache(key,payload) VALUES ('snapshot',?)",
                                 (json.dumps(snapshot),))
        store.connection.commit()
    module.service()  # warm old config without reading the deliberately minimal snapshot
    cfg[field] = value
    path.write_text(yaml.safe_dump(cfg))
    assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 503


def test_in_place_same_size_mtime_invalidates(disk_api):
    import os
    module, _, path, calls, _, _ = disk_api
    module.service()
    before = path.stat()
    path.write_text(path.read_text().replace('config_revision: 1', 'config_revision: 2'))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert module.service().config['config_revision'] == 2
    assert len(calls) == 2


def test_concurrent_requests_parse_once(disk_api):
    from concurrent.futures import ThreadPoolExecutor
    module, _, _, calls, _, _ = disk_api
    with ThreadPoolExecutor(max_workers=8) as pool:
        configs = list(pool.map(lambda _: module.service().config, range(16)))
    assert len(calls) == 1
    assert all(c == configs[0] for c in configs)
    assert len({id(c) for c in configs}) == 16


def test_fake100_555_scope_offline_route_benchmark(disk_api, monkeypatch):
    """Opt-in measurement of real FastAPI/auth, NOT live gateway latency."""
    import os
    import math
    import statistics
    import time
    from copy import deepcopy
    import yaml
    from plugins.runners.collector import Collector
    from plugins.runners.config import ConfigFile
    from plugins.runners.providers.base import ProviderResult
    evidence = os.environ.get('RUNNERS_API_BENCHMARK')
    if not evidence:
        pytest.skip('set RUNNERS_API_BENCHMARK to an evidence JSON path')
    module, client, path, calls, cfg, _ = disk_api
    cfg['scopes'] = [dict(F['Scope'], id=f'scope_{i + 1:016x}',
                          name=f'fictional/project-{i}') for i in range(555)]
    cfg = normalize(cfg)
    path.write_text(yaml.safe_dump(cfg))
    rows = [dict(deepcopy(F['Runner']), id=f'runner_{i + 1:016x}',
                 provider_runner_id=str(i + 1), scope_id=cfg['scopes'][0]['id'])
            for i in range(100)]
    class FakeProvider:
        calls = 0
        def enumerate(self, scope):
            self.calls += 1
            return ProviderResult(tuple(rows), True, None, time.time(), 1)
    provider = FakeProvider()
    seed = deepcopy(cfg)
    seed['scopes'] = seed['scopes'][:1]
    with Store(path.parent / 'runners/state.sqlite') as store:
        Collector(store, seed, provider).tick()
    def forbidden(*args, **kwargs):
        raise AssertionError('offline cached route must not collect or access network')
    monkeypatch.setattr(provider, 'enumerate', forbidden)
    import socket
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    assert client.get(PREFIX + '/inventory').status_code == 401
    cached_service = module.service
    def uncached_service():
        return Service(path.parent / 'runners/state.sqlite', ConfigFile(path).load())
    report = dict(environment='offline FastAPI TestClient with core auth harness; NOT live gateway',
                  scopes=555, runners=100, provider_calls_during_gets=0)
    for label, factory, count in [('uncached', uncached_service, 20),
                                   ('cached', cached_service, 100)]:
        monkeypatch.setattr(module, 'service', factory)
        for _ in range(3):
            assert client.get(PREFIX + '/inventory', headers=TOKEN).status_code == 200
        loads_before = len(calls)
        durations = []
        for _ in range(count):
            start = time.perf_counter()
            response = client.get(PREFIX + '/inventory', headers=TOKEN)
            durations.append((time.perf_counter() - start) * 1000)
            assert response.status_code == 200
            data = response.json()['data']
            assert len(data['runners']) == 100 and len(data['scopes']) == 555
        report[label] = dict(samples=count, median_ms=statistics.median(durations),
                             p95_ms=sorted(durations)[math.ceil(count * .95) - 1],
                             config_parses=len(calls) - loads_before)
    assert report['cached']['config_parses'] == 0
    assert report['uncached']['config_parses'] == 20
    assert provider.calls == 1
    Path(evidence).write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


def test_manifest_and_import_inert(monkeypatch):
    import threading
    import subprocess
    def forbidden(*a, **kw):
        raise AssertionError('import must not start work')
    monkeypatch.setattr(threading.Thread, 'start', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    spec = importlib.util.spec_from_file_location('runners_inert_api', ROOT / 'dashboard/plugin_api.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    manifest = json.loads((ROOT / 'dashboard/manifest.json').read_text())
    assert manifest['name'] == 'runners'
    assert manifest['api'] == 'plugin_api.py'
    assert manifest['tab']['hidden'] is True


def test_fleet_route_reports_each_section_and_isolates_failures(disk_api, monkeypatch):
    module, client, _, _, _, _ = disk_api
    assert client.get(PREFIX + '/fleet').status_code == 401
    module.FLEET_CACHE_S = 0
    module.FLEET_STALE_MAX_S = 0  # every request builds inline: this test is about the sections, not caching
    monkeypatch.setattr(module, '_gateway_section', lambda: dict(state='ready', machines=[dict(name='hub', slots=16, running=[])]))
    body = client.get(PREFIX + '/fleet', headers=TOKEN).json()
    assert body['contract_version'] == 1 and body['profile'] == 'example'
    assert body['gateways']['machines'][0]['name'] == 'hub'
    assert body['ci']['state'] in ('ready', 'stale') and body['ci']['machines'] == []
    def down():
        raise ImportError('no core')
    monkeypatch.setattr(module, '_gateway_section', down)
    body = client.get(PREFIX + '/fleet', headers=TOKEN).json()
    assert body['gateways'] == {'state': 'unavailable', 'reason': 'ImportError', 'machines': []}
    assert 'machines' in body['ci']


def test_fleet_route_gateway_section_carries_worker_events_from_the_scaler_ledger(disk_api, monkeypatch, tmp_path):
    """REST path: the real ``_gateway_section`` reads the autoscaler ledger named by the environment."""
    import sqlite3, time
    module, client, _, _, _, _ = disk_api
    module.FLEET_CACHE_S = 0
    module.FLEET_STALE_MAX_S = 0
    ksc = types.ModuleType('hermes_cli.kanban_sync_client')
    ksc.shadow_path = lambda board: tmp_path / 'replicas' / f'{board}.db'
    node = types.ModuleType('hermes_cli.kanban_worker_node')
    node.registry = lambda: dict(me='hub', machines=dict(hub=dict(name='hub', state='active', last_seen=time.time() * 1000)))
    node._REGISTRY = dict(at=time.monotonic())
    node.eligible = lambda *args: None
    monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_sync_client', ksc)
    monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_worker_node', node)
    try:
        import hermes_cli as core
    except ImportError:  # no core checkout: a bare package so the two fakes above resolve
        core = types.ModuleType('hermes_cli')
        core.__path__ = []
        monkeypatch.setitem(sys.modules, 'hermes_cli', core)
    monkeypatch.setattr(core, 'kanban_sync_client', ksc, raising=False)
    monkeypatch.setattr(core, 'kanban_worker_node', node, raising=False)
    monkeypatch.setattr(module, '_local_cap', lambda: 4)
    monkeypatch.setattr(module, '_waiting_cards', lambda fleet, shadow_dir, boards=None: None)
    ledger = tmp_path / 'worker-scaler.db'
    monkeypatch.setenv('HERMES_WORKER_SCALER_LEDGER', str(ledger))
    now = time.time()
    gateways = client.get(PREFIX + '/fleet', headers=TOKEN).json()['gateways']
    assert gateways['state'] == 'ready' and gateways['events'] == []  # no ledger on this host
    assert now - 24 * 3600 - 5 <= gateways['events_since'] <= time.time() - 24 * 3600
    assert not ledger.exists()
    db = sqlite3.connect(ledger)
    db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, slot TEXT NOT NULL, '
               'iid TEXT, kind TEXT NOT NULL, reason TEXT NOT NULL)')
    db.executemany('INSERT INTO events (at, slot, iid, kind, reason) VALUES (?,?,?,?,?)', [
        (now - 120, 'worker-2', 'i-0b', 'launched', '6 cards waiting'), (now - 60, 'worker-2', 'i-0b', 'ready', 'bootstrapped'),
        (now - 30 * 3600, 'worker-1', None, 'removed', 'older than a day')])
    db.commit()
    db.close()
    gateways = client.get(PREFIX + '/fleet', headers=TOKEN).json()['gateways']
    assert [(e['worker'], e['kind'], e['reason'], e['instance']) for e in gateways['events']] == [
        ('worker-2', 'launched', '6 cards waiting', 'i-0b'), ('worker-2', 'ready', 'bootstrapped', 'i-0b')]
    assert gateways['machines'][0]['name'] == 'hub'
    assert gateways['launch_ready_s'] == 60
    db = sqlite3.connect(ledger)
    db.execute('INSERT INTO events (at, slot, iid, kind, reason) VALUES (?,?,?,?,?)',
               (now - 10, 'worker-3', 'i-0c', 'launched', 'more cards waiting'))
    db.commit()
    db.close()
    gateways = client.get(PREFIX + '/fleet', headers=TOKEN).json()['gateways']
    assert gateways['machines'][-1] == dict(name='worker-3', state='launching',
                                          launched_at=now - 10, slots=6, running=[])


def test_fleet_route_gateway_section_ignores_unsynced_board_replicas(disk_api, monkeypatch, tmp_path):
    """REST path: the real ``_gateway_section`` passes core ``board_paths()`` to both replica scans, so a frozen
    replica of a board dropped from kanban.sync.boards adds neither waiting cards nor running leases."""
    import sqlite3, time
    module, client, _, _, _, _ = disk_api
    module.FLEET_CACHE_S = 0
    module.FLEET_STALE_MAX_S = 0
    replicas = tmp_path / 'replicas'
    replicas.mkdir()
    lease_until = int(time.time() * 1000) + 600_000
    for board in ('default', 'dropped'):
        db = sqlite3.connect(replicas / f'{board}.db')
        db.execute('CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, started_at INTEGER, '
                   'lease_holder TEXT, lease_expires INTEGER)')
        db.executemany('INSERT INTO tasks VALUES (?,?,?,?,?,?,?)', [
            (f'{board}_ready', 'Ready', 'ready', 'default', None, None, None),
            (f'{board}_run', 'Running', 'running', 'default', 1, 'hub', lease_until)])
        db.commit()
        db.close()
    ksc = types.ModuleType('hermes_cli.kanban_sync_client')
    ksc.shadow_path = lambda board: replicas / f'{board}.db'
    ksc.board_paths = lambda: [('default', tmp_path / 'kanban.db')]
    node = types.ModuleType('hermes_cli.kanban_worker_node')
    node.registry = lambda: dict(me='hub', machines=dict(hub=dict(name='hub', state='active', last_seen=time.time() * 1000)))
    node._REGISTRY = dict(at=time.monotonic())
    node.eligible = lambda *args: None
    kdb = types.ModuleType('hermes_cli.kanban_db')
    kdb.kanban_home = lambda: tmp_path
    consts = types.ModuleType('hermes_constants')
    consts.set_hermes_home_override = lambda home: home
    consts.reset_hermes_home_override = lambda token: None
    core = types.ModuleType('hermes_cli')  # fakes only: no core checkout needed, none imported
    core.__path__ = []
    for name, fake in (('hermes_cli', core), ('hermes_constants', consts), ('hermes_cli.kanban_db', kdb),
                       ('hermes_cli.kanban_sync_client', ksc), ('hermes_cli.kanban_worker_node', node)):
        monkeypatch.setitem(sys.modules, name, fake)
    core.kanban_sync_client, core.kanban_worker_node, core.kanban_db = ksc, node, kdb
    monkeypatch.setattr(module, '_local_cap', lambda: 4)
    seen = []
    monkeypatch.setattr(module, '_waiting_cards', lambda fleet, shadow_dir, boards=None: seen.append(boards) or
                        fleet.waiting_cards(shadow_dir, lambda p: True, boards=boards))
    gateways = client.get(PREFIX + '/fleet', headers=TOKEN).json()['gateways']
    hub = next(m for m in gateways['machines'] if m['name'] == 'hub')
    assert gateways['waiting'] == 1 and hub['waiting'] == 1
    assert [(r['board'], r['task']) for r in hub['running']] == [('default', 'default_run')]
    assert seen == [{'default'}]


def test_fleet_route_without_runner_config_still_serves_gateways(disk_api, monkeypatch):
    module, client, path, _, _, _ = disk_api
    path.unlink()
    module.FLEET_CACHE_S = 0
    monkeypatch.setattr(module, '_gateway_section', lambda: dict(state='ready', machines=[]))
    body = client.get(PREFIX + '/fleet', headers=TOKEN).json()
    assert body['ci'] == {'state': 'not_configured', 'machines': []}
    assert body['gateways']['state'] == 'ready'


def test_fleet_route_builds_once_per_cache_window(disk_api, monkeypatch):
    module, client, _, _, _, _ = disk_api
    calls = []
    monkeypatch.setattr(module, '_gateway_section', lambda: calls.append(1) or dict(state='ready', machines=[]))
    module._fleet_invalidate()
    for _ in range(5):
        assert client.get(PREFIX + '/fleet', headers=TOKEN).status_code == 200
    assert len(calls) == 1
    # The window passing ages every cache entry (the profile's and the shared gateway section's).
    module._fleet_cache[module.active_profile()]['at'] -= module.FLEET_CACHE_S + 1
    module._gateway_cache['at'] -= module.FLEET_CACHE_S + 1
    client.get(PREFIX + '/fleet', headers=TOKEN)
    assert len(calls) == 2


PROFILES = 'default alpha alpha-askeve alpha-follow askeve-builder bb-tuner ci-sweeper coach goal-disposition-check mac-ops'.split()


def test_fleet_profiles_do_not_evict_each_other_or_serialize(api, monkeypatch):
    """The Desktop polls every profile at once. A scalar cache keyed by the last profile rebuilt on
    every request, and a global lock held through the build made ten polls wait for ten builds."""
    import threading, time
    module, client, _ = api
    module._fleet_cache.clear()
    current = threading.local()
    monkeypatch.setattr(module, 'active_profile', lambda: current.name)
    builds, running, peak, guard = [], [0], [0], threading.Lock()
    def slow_build(profile):
        with guard:
            builds.append(profile)
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.3)
        with guard:
            running[0] -= 1
        return dict(contract_version=1, profile=profile, gateways={}, ci={})
    monkeypatch.setattr(module, '_build_fleet', slow_build)
    results = {}
    def poll(name):
        current.name = name
        results[name] = module.fleet_view()['profile']  # the route's sync body; threads stand in for the threadpool
    def burst():
        threads = [threading.Thread(target=poll, args=(n,)) for n in PROFILES]
        start = time.monotonic()
        [t.start() for t in threads]
        [t.join() for t in threads]
        return time.monotonic() - start
    first = burst()
    assert results == {n: n for n in PROFILES}
    assert sorted(builds) == sorted(PROFILES)
    assert first < 0.3 * len(PROFILES) / 2, first  # parallel, not ten builds back to back
    assert peak[0] > 1
    assert burst() < 0.3  # every profile served from its own entry; none was evicted by the others
    assert len(builds) == len(PROFILES)


def test_fleet_same_profile_polls_share_one_build(api, monkeypatch):
    import threading, time
    module, client, _ = api
    module._fleet_cache.clear()
    monkeypatch.setattr(module, 'active_profile', lambda: 'default')
    builds = []
    def slow_build(profile):
        builds.append(profile)
        time.sleep(0.2)
        return dict(contract_version=1, profile=profile, gateways={}, ci={})
    monkeypatch.setattr(module, '_build_fleet', slow_build)
    threads = [threading.Thread(target=module.fleet_view) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(builds) == 1


def test_fleet_profile_burst_builds_the_machine_wide_gateway_section_once(api, monkeypatch):
    """The gateway section (board replicas, registry, kanban-home cap) has no profile input, but each
    profile's entry rebuilt it: a 15 s poll never hits a 5 s cache, so every Desktop burst ran ten
    identical builds at once (65 ms alone, 1.3-2.4 s wall together on the hub) and all ten answered
    together, past the 5 s client timeout under contention (hub, 2026-10-29 13:26 PDT)."""
    import contextvars, threading, time
    module, _, _ = api
    module._fleet_invalidate()
    # The profile is a context-local home override in production (hermes_constants), not a thread-local:
    # a background rebuild must run as the profile whose poll started it.
    current = contextvars.ContextVar('profile')
    monkeypatch.setattr(module, 'active_profile', lambda: current.get())
    gateway_builds, ci_builds, guard = [], [], threading.Lock()
    def gateway():
        with guard:
            gateway_builds.append(current.get())
        time.sleep(0.2)
        return dict(state='ready', machines=[dict(name='hub', slots=16, running=[])])
    def ci():
        with guard:
            ci_builds.append(current.get())
        return dict(state='ready', machines=[], owner=current.get())
    monkeypatch.setattr(module, '_gateway_section', gateway)
    monkeypatch.setattr(module, '_ci_section', ci)
    results = {}
    def poll(name):
        current.set(name)
        results[name] = module.fleet_view()
    def burst():
        threads = [threading.Thread(target=poll, args=(n,)) for n in PROFILES]
        [t.start() for t in threads]
        [t.join() for t in threads]
    burst()
    assert len(gateway_builds) == 1, gateway_builds
    # The CI section stays per profile: its owner_profile check must run as each profile.
    assert sorted(ci_builds) == sorted(PROFILES)
    assert {n: r['profile'] for n, r in results.items()} == {n: n for n in PROFILES}
    assert {n: r['ci']['owner'] for n, r in results.items()} == {n: n for n in PROFILES}
    assert all(r['gateways']['machines'][0]['name'] == 'hub' for r in results.values())
    # Same expiry as before: past FLEET_CACHE_S the next burst rebuilds it, once (in the background).
    for entry in list(module._fleet_cache.values()) + [module._gateway_cache]:
        entry['at'] -= module.FLEET_CACHE_S + 1
    burst()
    module._join_rebuilds(5)
    assert len(gateway_builds) == 2 and len(ci_builds) == 2 * len(PROFILES)
    assert sorted(ci_builds[len(PROFILES):]) == sorted(PROFILES)  # each rebuild ran as its own profile
    burst()
    assert {n: r['ci']['owner'] for n, r in results.items()} == {n: n for n in PROFILES}
    # An investigation create invalidates it for every profile.
    module._fleet_invalidate()
    burst()
    assert len(gateway_builds) == 3


def test_fleet_poll_during_a_rebuild_gets_the_previous_value_without_waiting(api, monkeypatch):
    """A Desktop reconnect burst after a gap longer than FLEET_CACHE_S found every entry stale: one poll
    rebuilt and the other nine parked AnyIO workers on the lock behind it, slowed by the burst's own GIL
    contention, while the session reads queued (hub, t_01a18b4b710b722e). A poll that finds a rebuild
    running now gets the previous value at once; a cold entry still waits for the build."""
    import threading, time
    module, _, _ = api
    module._fleet_invalidate()
    monkeypatch.setattr(module, 'active_profile', lambda: 'default')
    monkeypatch.setattr(module, '_ci_section', lambda: dict(state='ready', machines=[]))
    release, started, builds = threading.Event(), threading.Event(), []
    def gateway():
        builds.append(1)
        if len(builds) > 1:  # the rebuild blocks until the test lets it finish
            started.set()
            release.wait(5)
        return dict(state='ready', machines=[], build=len(builds))
    monkeypatch.setattr(module, '_gateway_section', gateway)
    assert module.fleet_view()['gateways']['build'] == 1  # cold: waited for the first build
    for entry in list(module._fleet_cache.values()) + [module._gateway_cache]:
        entry['at'] -= module.FLEET_CACHE_S + 1
    rebuilder = threading.Thread(target=module.fleet_view)
    rebuilder.start()
    assert started.wait(5)
    t0 = time.monotonic()
    stale = [module._shared_gateway_section() for _ in range(5)]
    assert time.monotonic() - t0 < 0.5
    assert [s['build'] for s in stale] == [1] * 5
    release.set()
    rebuilder.join(5)
    module._join_rebuilds(5)  # the rebuild the poll started runs off the request thread
    assert module._shared_gateway_section()['build'] == 2 and len(builds) == 2
    # An invalidation (investigation create) is read back: no stale value is served after it.
    module._fleet_invalidate()
    release.set()
    assert module.fleet_view()['gateways']['build'] == 3


def test_fleet_poll_that_finds_the_entry_expired_does_not_wait_for_the_rebuild(api, monkeypatch):
    """The Desktop polls fleet every ~15 s with a 5 s budget, so (cache 5 s) nearly every poll is the one that
    finds the entry expired, alone. That poll built inline: at 2026-11-03 00:01:42Z an AnyIO worker sat ~10 s
    in kanban_worker_node registry -> Board GET /v2/machines (loop-watch, 11.2 s) and the Desktop timed out at
    5 s; 00:32:58Z and 02:56:23Z (7.3 s) timed out during /api/sessions bursts. An expired entry with a
    value now answers with that value at once and rebuilds in the background (single-flight); the next poll
    gets the fresh value. Cold entries and invalidations still wait (a create is read back)."""
    import threading, time
    module, _, _ = api
    module._fleet_invalidate()
    monkeypatch.setattr(module, 'active_profile', lambda: 'default')
    monkeypatch.setattr(module, '_ci_section', lambda: dict(state='ready', machines=[]))
    release, started, builds = threading.Event(), threading.Event(), []
    def gateway():
        builds.append(1)
        if len(builds) == 2:  # the registry fetch that hangs
            started.set()
            release.wait(10)
        return dict(state='ready', machines=[], build=len(builds))
    monkeypatch.setattr(module, '_gateway_section', gateway)
    try:
        assert module.fleet_view()['gateways']['build'] == 1  # cold: waited for the first build
        for entry in list(module._fleet_cache.values()) + [module._gateway_cache]:
            entry['at'] -= module.FLEET_CACHE_S + 1
        t0 = time.monotonic()
        body = module.fleet_view()  # one poll, nobody else rebuilding
        assert time.monotonic() - t0 < 0.5
        assert body['gateways']['build'] == 1
        assert started.wait(5)  # the rebuild runs, off the request
        assert module.fleet_view()['gateways']['build'] == 1 and len(builds) == 2  # still single-flight
    finally:
        release.set()
    module._join_rebuilds(5)
    assert module.fleet_view()['gateways']['build'] == 2  # the background build landed in both entries
    assert len(builds) == 2


def test_fleet_background_rebuild_failure_keeps_the_previous_value_and_retries(api, monkeypatch):
    import threading
    module, _, _ = api
    module._fleet_invalidate()
    monkeypatch.setattr(module, 'active_profile', lambda: 'default')
    calls = []
    def build(profile):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError('boom')
        return dict(contract_version=1, profile=profile, gateways={}, ci={}, build=len(calls))
    monkeypatch.setattr(module, '_build_fleet', build)
    assert module.fleet_view()['build'] == 1
    module._fleet_cache['default']['at'] -= module.FLEET_CACHE_S + 1
    assert module.fleet_view()['build'] == 1
    module._join_rebuilds(5)
    assert len(calls) == 2 and not module._fleet_cache['default']['lock'].locked()
    assert module.fleet_view()['build'] == 1  # failure kept the old value; still expired, so retried
    module._join_rebuilds(5)
    assert module.fleet_view()['build'] == 3


def test_fleet_value_past_the_stale_cap_or_invalidated_mid_rebuild_is_not_served(api, monkeypatch):
    import threading
    module, _, _ = api
    module._fleet_invalidate()
    monkeypatch.setattr(module, 'active_profile', lambda: 'default')
    release, started, calls = threading.Event(), threading.Event(), []
    def build(profile):
        calls.append(1)
        if len(calls) == 2:
            started.set()
            release.wait(10)
        return dict(contract_version=1, profile=profile, gateways={}, ci={}, build=len(calls))
    monkeypatch.setattr(module, '_build_fleet', build)
    assert module.fleet_view()['build'] == 1
    # Too old to serve: the poll waits for a build instead of showing a minutes-old fleet.
    module._fleet_cache['default']['at'] -= module.FLEET_STALE_MAX_S + 1
    release.set()
    assert module.fleet_view()['build'] == 2
    # An invalidation while a background rebuild runs: that rebuild's (pre-create) value is dropped.
    release.clear(); started.clear(); calls[:] = [1]
    module._fleet_cache['default']['at'] -= module.FLEET_CACHE_S + 1
    assert module.fleet_view()['build'] == 2
    assert started.wait(5)
    module._fleet_invalidate()
    release.set()
    module._join_rebuilds(5)
    assert module._fleet_cache['default']['value'] is None
    assert module.fleet_view()['build'] == 3


def test_fleet_gateway_section_failure_is_shared_for_the_window_not_retried_per_profile(api, monkeypatch):
    import threading
    module, _, _ = api
    module._fleet_invalidate()
    current = threading.local()
    monkeypatch.setattr(module, 'active_profile', lambda: current.name)
    calls = []
    def down():
        calls.append(1)
        raise ImportError('no core')
    monkeypatch.setattr(module, '_gateway_section', down)
    monkeypatch.setattr(module, '_ci_section', lambda: dict(state='ready', machines=[]))
    out = {}
    def poll(name):
        current.name = name
        out[name] = module.fleet_view()['gateways']
    threads = [threading.Thread(target=poll, args=(n,)) for n in PROFILES]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1
    assert all(v == {'state': 'unavailable', 'reason': 'ImportError', 'machines': []} for v in out.values())


def test_waiting_policy_uses_kanban_home_and_restores_context(api, monkeypatch, tmp_path):
    module, _, _ = api
    hc = pytest.importorskip('hermes_constants')
    dispatch = pytest.importorskip('hermes_cli.kanban_db_dispatch')
    kdb = pytest.importorskip('hermes_cli.kanban_db')
    monkeypatch.setattr(kdb, 'kanban_home', lambda: tmp_path)
    def predicate():
        assert hc.get_hermes_home() == tmp_path
        return lambda name: hc.get_hermes_home() == tmp_path and name == 'default'
    monkeypatch.setattr(dispatch, '_profile_exists_fn', predicate)
    def collect(path, allowed, boards=None):
        assert path == tmp_path / 'replicas' and boards == {'default'}
        assert allowed('default') and not allowed('queue')
        return ['fixture']
    token = hc.set_hermes_home_override(tmp_path / 'profiles' / 'other')
    try:
        assert module._waiting_cards(types.SimpleNamespace(waiting_cards=collect), tmp_path / 'replicas', {'default'}) == ['fixture']
        assert hc.get_hermes_home() == tmp_path / 'profiles' / 'other'
        def broken(*args, **kwargs):
            raise RuntimeError('probe')
        with pytest.raises(RuntimeError, match='probe'):
            module._waiting_cards(types.SimpleNamespace(waiting_cards=broken), tmp_path / 'replicas')
        assert hc.get_hermes_home() == tmp_path / 'profiles' / 'other'
    finally:
        hc.reset_hermes_home_override(token)


def test_local_cap_parses_config_once_until_it_changes(api, monkeypatch, tmp_path):
    module, _, _ = api
    kdb = types.ModuleType('hermes_cli.kanban_db')
    kdb.kanban_home = lambda: tmp_path
    dispatch = types.ModuleType('hermes_cli.kanban_db_dispatch')
    dispatch.resolve_max_in_progress = lambda configured: configured if configured is not None else 8
    monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_db', kdb)
    monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_db_dispatch', dispatch)
    import yaml
    parsed = []
    real = yaml.safe_load
    monkeypatch.setattr(yaml, 'safe_load', lambda text: parsed.append(1) or real(text))
    module._cap_cache = None
    (tmp_path / 'config.yaml').write_text('kanban:\n  max_in_progress: 16\n')
    assert [module._local_cap() for _ in range(10)] == [16] * 10
    assert len(parsed) == 1
    (tmp_path / 'config.yaml').write_text('kanban:\n  max_in_progress: 24\n')
    assert module._local_cap() == 24
    assert len(parsed) == 2


def test_local_cap_reads_the_kanban_home_config_for_every_profile(api, monkeypatch, tmp_path):
    module, _, _ = api
    kdb = types.ModuleType('hermes_cli.kanban_db')
    kdb.kanban_home = lambda: tmp_path
    dispatch = types.ModuleType('hermes_cli.kanban_db_dispatch')
    dispatch.resolve_max_in_progress = lambda configured: configured if configured is not None else 8
    monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_db', kdb)
    monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_db_dispatch', dispatch)
    (tmp_path / 'config.yaml').write_text('kanban:\n  max_in_progress: 16\n')
    # A profile's own config (no kanban section) must not matter.
    (tmp_path / 'profiles' / 'other').mkdir(parents=True)
    (tmp_path / 'profiles' / 'other' / 'config.yaml').write_text('model: x\n')
    assert module._local_cap() == 16
    (tmp_path / 'config.yaml').write_text('kanban:\n  max_in_progress: lots\n')
    assert module._local_cap() == 8
    (tmp_path / 'config.yaml').unlink()
    assert module._local_cap() == 8


def test_fleet_route_carries_feed_and_the_push_hash(disk_api, monkeypatch):
    """REST path: GET /v1/fleet names this process's feed and the same hash its pushes give the same fleet."""
    module, client, _, _, _, _ = disk_api
    module.FLEET_CACHE_S = 60
    monkeypatch.setattr(module, '_gateway_section', lambda: dict(state='ready', machines=[dict(name='hub', slots=4, running=[])],
                                                                  events_since=1.5))
    body = client.get(PREFIX + '/fleet', headers=TOKEN).json()
    assert body['feed'] == module.FEED_ID
    sent = []
    pusher = module.FleetPusher(sent.append, lambda: (body['profile'], module._fleet_cache[body['profile']]['value']))
    pusher.note()
    pushed = pusher.step()
    assert pushed['hash'] == body['hash'] and pushed['fleet']['gateways']['machines'] == body['gateways']['machines']
    assert 'feed' not in module._fleet_cache[body['profile']]['value'], 'the cached build is never mutated'


def test_synced_boards_reads_core_board_paths_under_kanban_home(api, monkeypatch, tmp_path):
    module, _, _ = api
    hc = pytest.importorskip('hermes_constants')
    ksc = pytest.importorskip('hermes_cli.kanban_sync_client')
    kdb = pytest.importorskip('hermes_cli.kanban_db')
    monkeypatch.setattr(kdb, 'kanban_home', lambda: tmp_path)
    def board_paths():
        assert hc.get_hermes_home() == tmp_path
        return [('default', tmp_path / 'kanban.db'), ('bb', tmp_path / 'kanban/boards/bb/kanban.db')]
    monkeypatch.setattr(ksc, 'board_paths', board_paths)
    token = hc.set_hermes_home_override(tmp_path / 'profiles' / 'other')
    try:
        assert module._synced_boards() == {'default', 'bb'}
        assert hc.get_hermes_home() == tmp_path / 'profiles' / 'other'
        def broken():
            raise RuntimeError('config')
        monkeypatch.setattr(ksc, 'board_paths', broken)
        assert module._synced_boards() is None  # unknown: fall back to every replica, never zero
        assert hc.get_hermes_home() == tmp_path / 'profiles' / 'other'
    finally:
        hc.reset_hermes_home_override(token)


def test_t01a22a04cf933352_fleet_route_reconciles_scheduled_paced_paused_and_hub_note(disk_api, monkeypatch, tmp_path):
    """t_01a22a04cf933352 end-to-end through GET /v1/fleet: scheduled -> parked, paced -> held with reason,
    paused lane -> held, leased/running -> not waiting, and hub explains pool:worker placement."""
    import sqlite3, time
    module, client, _, _, _, _ = disk_api
    module.FLEET_CACHE_S = 0
    module.FLEET_STALE_MAX_S = 0
    replicas = tmp_path / 'replicas'
    replicas.mkdir()
    lease_until = int(time.time() * 1000) + 600_000
    db = sqlite3.connect(replicas / 'default.db')
    db.execute(
        'CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, assignee TEXT, started_at INTEGER, '
        'lease_holder TEXT, lease_expires INTEGER, runs_on TEXT, created_on TEXT, workspace_kind TEXT, tenant TEXT)'
    )
    db.executemany('INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?)', [
        ('t_claimable', 'Ready pool card', 'ready', 'default', None, None, None, '["pool:worker"]', 'hub', 'scratch', 'default'),
        ('t_sched', 'Scheduled card', 'scheduled', 'default', None, None, None, '["pool:worker"]', 'hub', 'scratch', 'default'),
        ('t_paced', 'Paced card', 'ready', 'default', None, None, None, '["pool:worker"]', 'hub', 'scratch', 'default'),
        ('t_paused', 'Paused lane card', 'ready', 'default', None, None, None, '["pool:worker"]', 'hub', 'scratch', 'hermes'),
        ('t_running', 'Running on a2', 'running', 'default', 100, 'worker-a2', lease_until, '["pool:worker"]', 'hub', 'scratch', 'default'),
    ])
    db.commit()
    db.close()

    gov_path = tmp_path / 'kanban.db.governors.json'
    gov_path.write_text(json.dumps({
        'version': 1,
        'cards': {
            't_paced': {'governor': 'llm_pool', 'status': 'ready', 'detail': {'reason': 'reserve'}},
        },
    }))

    ksc = types.ModuleType('hermes_cli.kanban_sync_client')
    ksc.shadow_path = lambda board: replicas / f'{board}.db'
    ksc.board_paths = lambda: [('default', tmp_path / 'kanban.db')]

    node = types.ModuleType('hermes_cli.kanban_worker_node')
    now_ms = time.time() * 1000
    node.registry = lambda: dict(
        me='hub',
        machines=dict(
            hub=dict(name='hub', state='active', last_seen=now_ms, labels=['linux', 'machine:hub'], max_card_runs=7),
            **{'worker-a2': dict(name='worker-a2', state='active', last_seen=now_ms, labels=['linux', 'pool:worker'], max_card_runs=16)},
        ),
    )
    node._REGISTRY = dict(at=time.monotonic())
    fleet_mod = module._fleet()
    node.eligible = lambda card, name, pool: (
        None if set(fleet_mod._parse_runs_on(card.get('runs_on')) or []) <= set(pool[name]['labels']) else 'labels_mismatch'
    )

    kdb = types.ModuleType('hermes_cli.kanban_db')
    kdb.kanban_home = lambda: tmp_path
    dispatch = types.ModuleType('hermes_cli.kanban_db_dispatch')
    dispatch._profile_exists_fn = lambda: (lambda p: p == 'default')
    lanes = types.ModuleType('hermes_cli.kanban_lanes')
    lanes.policy = lambda: types.SimpleNamespace(
        lanes={'default': types.SimpleNamespace(paused=False), 'hermes': types.SimpleNamespace(paused=True)},
        lane_of=lambda tenant: tenant if tenant in ('default', 'hermes') else 'default',
    )
    govs = types.ModuleType('hermes_cli.kanban_governors')
    govs.SUFFIX = '.governors.json'
    govs._read = lambda p: json.loads(p.read_text()) if p.is_file() else None

    consts = types.ModuleType('hermes_constants')
    consts.set_hermes_home_override = lambda home: home
    consts.reset_hermes_home_override = lambda token: None
    core = types.ModuleType('hermes_cli')
    core.__path__ = []
    for name, fake in (
        ('hermes_cli', core),
        ('hermes_constants', consts),
        ('hermes_cli.kanban_db', kdb),
        ('hermes_cli.kanban_db_dispatch', dispatch),
        ('hermes_cli.kanban_sync_client', ksc),
        ('hermes_cli.kanban_worker_node', node),
        ('hermes_cli.kanban_lanes', lanes),
        ('hermes_cli.kanban_governors', govs),
    ):
        monkeypatch.setitem(sys.modules, name, fake)
    core.kanban_sync_client = ksc
    core.kanban_worker_node = node
    core.kanban_db = kdb
    core.kanban_db_dispatch = dispatch
    core.kanban_lanes = lanes
    core.kanban_governors = govs
    monkeypatch.setattr(module, '_local_cap', lambda: 7)

    resp = client.get(PREFIX + '/fleet', headers=TOKEN)
    assert resp.status_code == 200
    gw = resp.json()['gateways']
    assert gw['waiting'] == 1
    assert gw['parked'] == 1
    assert gw['parked_cards'][0]['task'] == 't_sched'
    assert gw['parked_cards'][0]['label'] == 'parked'
    assert gw['held'] == 2
    held_reasons = {h['task']: h['hold_reason'] for h in gw['held_cards']}
    assert held_reasons == {'t_paced': 'llm_paced', 't_paused': 'lane_paused'}

    by_name = {m['name']: m for m in gw['machines']}
    assert by_name['worker-a2']['waiting'] == 1
    assert by_name['worker-a2']['ineligible'] == 0
    assert [r['task'] for r in by_name['worker-a2']['running']] == ['t_running']
    assert by_name['hub']['waiting'] == 0
    assert by_name['hub']['ineligible'] == 1
    assert by_name['hub']['ineligible_note'] == 'pool:worker cards run on workers, not the hub'


def test_fleet_route_aurora_kanban_mode_delegates_to_aurora_adapter(disk_api, monkeypatch, tmp_path):
    """Stage B toggle: HERMES_AURORA_KANBAN=1 serves gateways from hermes_cli.aurora_kanban."""
    module, client, _, _, _, _ = disk_api
    module.FLEET_CACHE_S = 0
    module.FLEET_STALE_MAX_S = 0
    monkeypatch.setenv('HERMES_AURORA_KANBAN', '1')
    monkeypatch.setenv('HERMES_WORKER_SCALER_LEDGER', str(tmp_path / 'absent.db'))

    ak = types.ModuleType('hermes_cli.aurora_kanban')
    ak.build_fleet_gateway_section = lambda: {
        'state': 'ready',
        'source': 'aurora',
        'machines': [
            {
                'name': 'worker-a1',
                'me': False,
                'state': 'active',
                'reason': None,
                'slots': 16,
                'slots_source': 'aurora',
                'waiting': 2,
                'ineligible': 0,
                'running': [{'board': 'default', 'task': 't_1', 'title': 'Aurora card', 'started_at': 100}],
            }
        ],
        'waiting': 2,
        'parked': 1,
        'parked_cards': [{'board': 'default', 'task': 't_p', 'label': 'parked', 'wait': 'scheduled'}],
        'held': 0,
        'held_cards': [],
    }
    core = types.ModuleType('hermes_cli')
    core.__path__ = []
    core.aurora_kanban = ak
    monkeypatch.setitem(sys.modules, 'hermes_cli', core)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_kanban', ak)

    resp = client.get(PREFIX + '/fleet', headers=TOKEN)
    assert resp.status_code == 200
    gw = resp.json()['gateways']
    assert gw['source'] == 'aurora'
    assert gw['waiting'] == 2
    assert gw['parked'] == 1
    assert gw['machines'][0]['name'] == 'worker-a1'
    assert gw['machines'][0]['slots'] == 16
