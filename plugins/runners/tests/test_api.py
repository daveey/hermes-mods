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

pytestmark = pytest.mark.usefixtures("runners_cp")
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

    CI can provision a file-only upstream auth source. A core-backed run uses
    its explicitly selected checkout, never a developer's installed core.
    An explicitly configured missing file (or absent provisioning) fails closed;
    optional non-auth core integration tests retain their own missing-core skips.
    """
    override = os.environ.get('RUNNERS_CORE_WEB_SERVER')
    if override:
        path = Path(override)
    else:
        root = (os.environ.get('RUNNERS_CORE_ROOT') or
                os.environ.get('HERMES_CORE_SOURCE') or
                os.environ.get('HERMES_CORE_CHECKOUT'))
        if not root:
            raise FileNotFoundError('core auth source unprovisioned; set RUNNERS_CORE_WEB_SERVER '
                                    'or HERMES_CORE_SOURCE')
        path = Path(root) / 'hermes_cli/web_server.py'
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
    source.write_text('# resolver sentinel only; not executed as auth\n')
    monkeypatch.setenv('RUNNERS_CORE_WEB_SERVER', str(source))
    assert resolve_core_auth_source() == source


CORE_AUTH_ENV = ('RUNNERS_CORE_WEB_SERVER', 'RUNNERS_CORE_ROOT',
                 'HERMES_CORE_SOURCE', 'HERMES_CORE_CHECKOUT')


def test_unprovisioned_auth_never_discovers_an_installed_core(tmp_path, monkeypatch):
    for key in CORE_AUTH_ENV:
        monkeypatch.delenv(key, raising=False)
    installed = tmp_path / '.hermes/hermes-agent/hermes_cli/web_server.py'
    installed.parent.mkdir(parents=True)
    installed.write_text('# must not select installed core\n')
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    with pytest.raises(FileNotFoundError, match='unprovisioned'):
        resolve_core_auth_source()


@pytest.mark.parametrize('key', CORE_AUTH_ENV[1:])
def test_core_auth_source_uses_selected_checkout(tmp_path, monkeypatch, key):
    for name in CORE_AUTH_ENV:
        monkeypatch.delenv(name, raising=False)
    source = tmp_path / 'selected/hermes_cli/web_server.py'
    source.parent.mkdir(parents=True)
    source.write_text('# resolver sentinel only\n')
    monkeypatch.setenv(key, str(source.parents[1]))
    assert resolve_core_auth_source() == source


def test_canonical_core_source_beats_inherited_checkout(tmp_path, monkeypatch):
    for key in CORE_AUTH_ENV:
        monkeypatch.delenv(key, raising=False)
    source = tmp_path / 'selected/hermes_cli/web_server.py'
    source.parent.mkdir(parents=True)
    source.write_text('# resolver sentinel only\n')
    monkeypatch.setenv('HERMES_CORE_SOURCE', str(source.parents[1]))
    monkeypatch.setenv('HERMES_CORE_CHECKOUT', str(tmp_path / 'foreign'))
    assert resolve_core_auth_source() == source


@pytest.fixture
def api(monkeypatch, tmp_path, runners_cp):
    # Execute the exact core auth implementation, not a permissive mock.
    core = resolve_core_auth_source()
    # Keep the selected core ahead of any installed checkout, but behind mods'
    # plugins package. Refuse an already-imported foreign core instead of silently
    # testing one source file against another checkout's lazy auth dependencies.
    if (core.parent / '__init__.py').is_file():
        core_root = core.resolve().parents[1]
        for name in ('hermes_cli', 'hermes_constants', 'agent'):
            loaded = sys.modules.get(name)
            origin = getattr(loaded, '__file__', None)
            if origin and not Path(origin).resolve().is_relative_to(core_root):
                pytest.fail(f'{name} already imported from foreign core: {origin}')
        monkeypatch.setattr(sys, 'path', [str(ROOT.parents[1]), str(core_root), *sys.path])
    tree = ast.parse(core.read_text())
    names = ('_require_token', '_has_valid_session_token')
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == set(names), f'core auth source lacks required guards: {core}'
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


def test_enrollment_omits_unsupported_aurora_refresh_and_verify(disk_api, monkeypatch):
    api, client, _, _, _, _ = disk_api
    backend = api.service()
    monkeypatch.setattr(backend, 'supports_refresh', lambda: False)
    monkeypatch.setattr(api, 'service', lambda: backend)
    response = client.get(PREFIX + '/enrollment', headers=TOKEN)
    assert response.status_code == 200
    assert 'refresh' not in response.json()['capabilities']
    assert 'verify' not in response.json()['capabilities']


@pytest.mark.parametrize('error', ['cp', 'storage', 'os'])
def test_enrollment_capability_outage_is_503(api, monkeypatch, error):
    from plugins.runners.pg_client import CPHTTPError
    import sqlite3
    module, client, backend = api
    errors = {'cp': CPHTTPError(503, 'private backend detail'),
              'storage': RuntimeError('private backend detail'),
              'os': OSError('private backend detail')}
    def unavailable():
        raise errors[error]
    monkeypatch.setattr(backend, 'supports_refresh', unavailable)
    response = client.get(PREFIX + '/enrollment', headers=TOKEN)
    assert response.status_code == 503
    assert response.json() == {'detail': 'configuration_unavailable'}


def test_enrollment_discovery_reports_owner_without_store(disk_api):
    _, client, path, _, config, _ = disk_api
    assert not (path.parent / 'runners/state.sqlite').exists()
    response = client.get(PREFIX + '/enrollment', headers=TOKEN)
    assert response.status_code == 200
    assert response.json() == {'contract_version': 1, 'profile': 'example', 'enrolled': True,
                               'capabilities': ['inventory', 'inspect'], 'features': {'repair_sessions': False},
                               'repair_session_policy': 'retired'}
    assert not (path.parent / 'runners/state.sqlite').exists()


def test_enrollment_discovery_does_not_hide_invalid_config(disk_api):
    _, client, path, _, _, _ = disk_api
    path.write_text('schema_version: invalid\n')
    assert client.get(PREFIX + '/enrollment', headers=TOKEN).status_code == 503


def test_enrollment_discovery_fences_wrong_profile(disk_api, monkeypatch):
    module, client, _, _, _, _ = disk_api
    monkeypatch.setattr(module, 'active_profile', lambda: 'other')
    assert client.get(PREFIX + '/enrollment', headers=TOKEN).status_code == 403


def test_fleet_sections_overlap_and_preserve_profile_context(api, monkeypatch):
    import contextvars
    import threading
    module, client, _ = api
    profile = contextvars.ContextVar('fleet_contract_profile', default='missing')
    barrier = threading.Barrier(2, timeout=2)
    def section():
        barrier.wait()
        return dict(state='ready', machines=[], context=profile.get())
    monkeypatch.setattr(module, '_shared_gateway_section', section)
    monkeypatch.setattr(module, '_ci_section', section)
    token = profile.set('contract-profile')
    try:
        body = module._build_fleet('contract-profile')
    finally:
        profile.reset(token)
    assert body['gateways']['context'] == 'contract-profile'
    assert body['ci']['context'] == 'contract-profile'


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


def test_empty_cp_namespace_is_loading_without_a_local_store(api):
    _, client, service = api
    service.path = Path(service.path).parent / 'absent.sqlite'
    service.config['scopes'] = [F['Scope']]  # configured, but no CP snapshot yet
    response = client.get(PREFIX + '/inventory', headers=TOKEN)
    assert response.status_code == 200
    assert response.json()['data']['state'] == 'loading'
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
    assert first.status_code == 503
    second = client.post(PREFIX + '/refresh', headers=TOKEN, json=payload)
    assert second.status_code == 503
    # The CP batch cannot atomically finish refreshes; refuse both auth paths
    # before reserving any refresh or invoking provider IO.
    with Store(service.path) as store:
        assert store.cp.adapter.calls
        assert not any('/refresh/' in call[2] for call in store.cp.adapter.calls)
    assert adapter.calls == 1  # HTTP never calls the provider or runs the collector.


@pytest.fixture
def disk_api(api, monkeypatch, tmp_path):
    import yaml
    from plugins.runners.config import ConfigFile
    module, client, backend = api
    home = tmp_path / 'home'
    (home / 'runners').mkdir(parents=True)
    with Store(home / 'runners/state.sqlite'):
        pass
    path = home / 'runners.yaml'
    path.write_text(yaml.safe_dump(backend.config))
    core = resolve_core_auth_source()
    if (core.parent / '__init__.py').is_file():
        # Real current auth lazily imports the provider registry, which shares
        # hermes_constants. Replace only the home lookup, not the entire module.
        import hermes_constants as constants
        monkeypatch.setattr(constants, 'get_hermes_home', lambda: home)
    else:
        # File-only upstream auth has no core package; this is solely the
        # runners service's home lookup seam, never an auth implementation.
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


def test_current_core_auth_keeps_real_constants_and_registry(disk_api):
    _, client, _, _, _, constants = disk_api
    core = resolve_core_auth_source()
    if not (core.parent / '__init__.py').is_file():
        pytest.skip('file-only auth source has no core provider registry')
    root = core.resolve().parents[1]
    from hermes_cli.dashboard_auth import registry
    from agent import provider_registry
    for module in (constants, registry, provider_registry):
        assert Path(module.__file__).resolve().is_relative_to(root)
    assert callable(constants.hermes_home_key) and callable(constants.normalize_scope)
    # The same real guards still reject anonymous callers and accept only the
    # test credential; the constants repair is not an auth-success substitute.
    assert client.get(PREFIX + '/enrollment').status_code == 401
    assert client.get(PREFIX + '/enrollment', headers={'x-hermes-session-token': 'wrong'}).status_code == 401
    assert client.get(PREFIX + '/enrollment', headers=TOKEN).status_code == 200
    guard = sys.modules['hermes_cli.web_server']._require_token
    assert Path(guard.__code__.co_filename).resolve() == core.resolve()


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
        store.cp.put_cache('snapshot', json.dumps(snapshot))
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


def test_fleet_thousand_finished_blacksmith_registrations_fit_push_budget(api, monkeypatch):
    module, client, backend = api
    rows = [dict(id=f'runner_{i}', display_name=f'blacksmith-4vcpu-{i:08x}',
                 registration='offline' if i % 2 else 'online', activity='idle',
                 freshness='fresh', labels=['self-hosted', 'Linux', 'X64']) for i in range(1000)]
    inventory = dict(meta=dict(freshness='fresh', observed_at='2026-11-20T04:09:25Z'),
                     data=dict(runners=rows))
    monkeypatch.setattr(module, 'service', lambda **kw: backend)
    monkeypatch.setattr(backend, 'inventory', lambda **kw: inventory)
    monkeypatch.setattr(backend, '_snapshot', lambda: {})
    monkeypatch.setattr(module, '_gateway_section', lambda: dict(state='ready', machines=[]))
    module._fleet_invalidate()
    response = client.get(PREFIX + '/fleet', headers=TOKEN)
    assert response.status_code == 200
    body = response.json()
    assert body['ci']['hidden_finished'] == 1000
    assert body['ci']['machines'] == []
    assert len(response.content) < module.FLEET_PUSH_MAX_BYTES // 4
    sent = []
    pusher = module.FleetPusher(sent.append, lambda: ('example', body))
    pusher.note()
    pushed = pusher.step()
    assert pushed['fleet']['ci']['hidden_finished'] == 1000
    assert len(json.dumps(pushed).encode()) < module.FLEET_PUSH_MAX_BYTES // 4


def _cp_fleet_fixture(module, monkeypatch, *, running=(), ready=()):
    import time
    from datetime import datetime, timezone
    cp = dict(module._aurora_cp())
    cp['config'] = lambda *a, **kw: ('http://cp.invalid', 'fixture')
    def get(_url, _token, path, **kw):
        if path == '/v1/workers':
            return {'workers': [dict(worker_id='hub', max_slots=4,
                last_seen_at=time.time(), capabilities=['profile:default'])]}
        assert path == '/v1/views/fleet'
        return dict(schema_version='fleet-capacity/v1', complete=True,
                    snapshot_at=datetime.now(timezone.utc).isoformat(), snapshot_age_seconds=0,
                    unmatched_ready_cards=0, unmatched_ready_by_reason={},
                    online_worker_slots=4, total_busy_slots=len(running),
                    total_schedulable_slots=4, total_free_schedulable_slots=4-len(running),
                    workers=[dict(worker_id='hub', status='online', max_slots=4, waiting_ready_cards=len(ready),
                                  schedulable_slots=4, busy_slots=len(running),
                                  free_schedulable_slots=4-len(running), trouble_reason=None)])
    cp['get'] = get
    def cards(*a, status, **kw):
        assert status == 'running', 'canonical placement must not scan ready cards'
        return list(running)
    cp['list_cards'] = cards
    monkeypatch.setattr(module, '_aurora_cp', lambda: cp)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')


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
    monkeypatch.setattr(module, '_classify_queue', lambda fleet, shadow_dir, boards=None, **kw: None)
    ledger = tmp_path / 'worker-scaler.db'
    monkeypatch.setenv('HERMES_WORKER_SCALER_LEDGER', str(ledger))
    now = time.time()
    _cp_fleet_fixture(module, monkeypatch)
    # Inject only the remote ledger boundary; local client fallback remains absent.
    def ledger_service(path):
        if not Path(path).is_file():
            raise ConnectionError('fixture ledger not published')
        return sqlite3.connect(path)
    monkeypatch.setattr(module._fleet(), '_scaler_pg', ledger_service)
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
    # Canonical registry membership wins over scaler launch history.
    assert 'worker-3' not in {m['name'] for m in gateways['machines']}
    assert gateways['events'][-1]['worker'] == 'worker-3'


def test_production_fleet_loader_reads_remote_without_sqlite(disk_api, monkeypatch, tmp_path):
    """Use the dashboard's standalone loader, not the package import that hid F1."""
    import io
    import urllib.request
    module, _, _, _, _, _ = disk_api
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'offline-fixture')
    calls = []
    def post(req, timeout=None):
        assert req.full_url.startswith('http://127.0.0.1:1/v1/stores/pg-schema/worker_scaler/')
        calls.append((req.full_url, json.loads(req.data)))
        assert req.full_url.endswith('/exec')
        result = dict(results=[dict(columns=['at', 'slot', 'iid', 'kind', 'reason'],
                                    rows=[[10., 'fixture', 'i-fixture', 'ready', 'fixture']], rowcount=1)])
        return io.BytesIO(json.dumps(result).encode())
    monkeypatch.setattr(urllib.request, 'urlopen', post)
    fleet = module._fleet()
    import sqlite3
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: pytest.fail('SQLite opened'))
    path = tmp_path / 'state/worker-scaler.db'
    assert fleet.worker_events(path, 0, 20) == [
        dict(at=10., worker='fixture', instance='i-fixture', kind='ready', reason='fixture')]
    assert len(calls) == 1
    assert calls[0][1]['read_only'] is True
    assert not path.exists()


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
    monkeypatch.setattr(module, '_classify_queue', lambda fleet, shadow_dir, boards=None, **kw: seen.append(boards) or
                        fleet.classify_queue(shadow_dir, lambda p: True, boards=boards, **kw))
    _cp_fleet_fixture(module, monkeypatch,
        running=[dict(id='cp_run', lane='default', lease_owner='hub', started_at=time.time())],
        ready=[dict(id='cp_ready', lane='default', assignee='hub')])
    gateways = client.get(PREFIX + '/fleet', headers=TOKEN).json()['gateways']
    hub = next(m for m in gateways['machines'] if m['name'] == 'hub')
    assert gateways['waiting'] is None and hub['waiting'] == 1
    assert gateways['unmatched_ready_cards'] == 0
    assert [(r['board'], r['task']) for r in hub['running']] == [('default', 'cp_run')]
    assert seen == []  # no local replica classifier is reached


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


@pytest.mark.parametrize('expired', ['gateway', 'profile', 'both'])
def test_fleet_expired_gateway_failure_refreshes_inline_at_both_cache_layers(api, monkeypatch, expired):
    """A recovered CP must not keep looking unavailable through healthy-data SWR."""
    module, _, _ = api
    module._fleet_invalidate()
    monkeypatch.setattr(module, 'active_profile', lambda: 'default')
    monkeypatch.setattr(module, '_ci_section', lambda: dict(state='not_configured', machines=[]))
    unavailable = [True]
    calls = []
    def gateway():
        calls.append(1)
        if unavailable[0]:
            raise RuntimeError('temporary upstream outage')
        return dict(state='ready', machines=[dict(name='example-worker', slots=4)])
    monkeypatch.setattr(module, '_gateway_section', gateway)
    assert module.fleet_view()['gateways']['state'] == 'unavailable'
    assert len(calls) == 1
    unavailable[0] = False
    # Fresh negatives retain the existing bounded five-second cache, not a hot retry loop.
    assert module.fleet_view()['gateways']['state'] == 'unavailable'
    assert len(calls) == 1
    def no_background(*args):
        raise AssertionError('expired negative must refresh inline, not serve stale failure')
    monkeypatch.setattr(module, '_rebuild_in_background', no_background)
    profile = module._fleet_cache['default']
    shared = module._gateway_cache
    if expired in ('gateway', 'both'):
        shared['at'] -= module.FLEET_CACHE_S + 1
    if expired in ('profile', 'both'):
        profile['at'] -= module.FLEET_CACHE_S + 1
    if expired == 'gateway':
        assert module._shared_gateway_section()['state'] == 'ready'
        profile['at'] -= module.FLEET_CACHE_S + 1
    elif expired == 'profile':
        # The inner negative is still within its own TTL: do not fabricate readiness.
        assert module.fleet_view()['gateways']['state'] == 'unavailable'
        shared['at'] -= module.FLEET_CACHE_S + 1
        profile['at'] -= module.FLEET_CACHE_S + 1
    result = module.fleet_view()
    assert result['gateways']['state'] == 'ready'
    assert result['gateways']['machines'] == [dict(name='example-worker', slots=4)]
    assert result['ci']['state'] == 'not_configured'
    assert len(calls) == 2


def test_fleet_expired_negative_continued_outage_stays_unavailable(api, monkeypatch):
    module, _, _ = api
    module._fleet_invalidate()
    monkeypatch.setattr(module, 'active_profile', lambda: 'default')
    monkeypatch.setattr(module, '_ci_section', lambda: dict(state='not_configured', machines=[]))
    calls = []
    def gateway():
        calls.append(1)
        raise RuntimeError('upstream still down')
    monkeypatch.setattr(module, '_gateway_section', gateway)
    assert module.fleet_view()['gateways']['state'] == 'unavailable'
    for entry in [module._fleet_cache['default'], module._gateway_cache]:
        entry['at'] -= module.FLEET_CACHE_S + 1
    assert module.fleet_view()['gateways']['state'] == 'unavailable'
    module._join_rebuilds(5)
    assert len(calls) == 2
    assert module._gateway_cache['value']['machines'] == []


@pytest.mark.parametrize('envelope', [False, True])
def test_fleet_negative_refresh_is_single_flight_and_generation_fenced(api, monkeypatch, envelope):
    import threading
    module, _, _ = api
    entry = dict(at=0, value=None, lock=threading.Lock(), gen=0)
    def value(state):
        section = dict(state=state, machines=[])
        return dict(gateways=section) if envelope else section
    calls, results = [], []
    entered, release = threading.Event(), threading.Event()
    def build():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return value('ready')
    module._store(entry, 0, value('unavailable'))
    entry['at'] -= module.FLEET_CACHE_S + 1
    def poll():
        results.append(module._cached(entry, build))
    threads = [threading.Thread(target=poll) for _ in range(4)]
    try:
        for thread in threads:
            thread.start()
        assert entered.wait(5)
        assert not results  # never return an expired failure while refresh is running
    finally:
        release.set()
        for thread in threads:
            thread.join(5)
    assert results == [value('ready')] * 4
    assert len(calls) == 1
    # A rebuild begun before invalidation must not repopulate the cache.
    entered.clear(); release.clear(); results.clear()
    module._store(entry, 0, value('unavailable'))
    entry['at'] -= module.FLEET_CACHE_S + 1
    thread = threading.Thread(target=poll)
    try:
        thread.start()
        assert entered.wait(5)
        with module._fleet_guard:
            entry.update(at=None, value=None, gen=1)
    finally:
        release.set()
        thread.join(5)
    assert entry['value'] is None and entry['at'] is None
    assert module._cached(entry, build) == value('ready')
    assert len(calls) == 3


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


def test_retired_waiting_policy_never_imports_core_board(api, monkeypatch, tmp_path):
    module, _, _ = api
    with pytest.raises(RuntimeError, match='retired'):
        module._waiting_cards(types.SimpleNamespace(), tmp_path / 'replicas', {'default'})


def test_local_cap_parses_config_once_until_it_changes(api, monkeypatch, tmp_path):
    module, _, _ = api
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
    monkeypatch.setattr(module, '_default_local_cap', lambda: 8)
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
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
    monkeypatch.setattr(module, '_default_local_cap', lambda: 8)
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


def test_retired_synced_boards_never_scans_local_files(api, monkeypatch, tmp_path):
    module, _, _ = api
    with pytest.raises(RuntimeError, match='retired'):
        module._synced_boards()


def test_aurora_cp_gateway_section_uses_canonical_counts_without_ready_scan(api, monkeypatch):
    module, _, _ = api
    now_ms = 1_700_000_000_000
    workers = [dict(worker_id='worker-a1', status='online', max_slots=24,
                    last_seen_at='2023-11-14T22:13:15+00:00', capabilities=['linux'])]
    capacity = dict(schema_version='fleet-capacity/v1', complete=True, snapshot_age_seconds=0,
                    snapshot_at='2023-11-14T22:13:20+00:00',
                    unmatched_ready_cards=2, unmatched_ready_by_reason={'resource': 2},
                    online_worker_slots=24, total_busy_slots=3,
                    total_schedulable_slots=8, total_free_schedulable_slots=5,
                    workers=[dict(worker_id='worker-a1', status='online', max_slots=24, waiting_ready_cards=19,
                                  busy_slots=3, free_schedulable_slots=5, schedulable_slots=8, trouble_reason=None)])
    paths = []
    def get(_u, _t, path, **_kw):
        paths.append(path)
        return {'workers': workers} if path == '/v1/workers' else capacity
    def cards(_u, _t, status=None, **_kw):
        assert status == 'running'
        return []
    fake_cp = dict(DEFAULT_ENABLE_KEYS=(), config=lambda *_a, **_kw: ('fixture', 'tok'),
                   get=get, list_cards=cards, parse_ts=lambda _v: now_ms / 1000.0 - 5.0,
                   normalize_gateway=lambda h: h)
    monkeypatch.setattr(module, '_aurora_cp', lambda: fake_cp)
    monkeypatch.setattr(module, '_local_cap', lambda: None)
    section = module._aurora_cp_gateway_section(module._fleet(), now_ms)
    assert section['machines'][0]['waiting'] == 19
    assert section['machines'][0]['schedulable_slots'] == 8
    assert section['unmatched_ready_by_reason'] == {'resource': 2}
    assert set(paths) == {'/v1/workers', '/v1/views/fleet'}


def test_fleet_view_memoizes_digest_per_cached_body(disk_api, monkeypatch):
    """Cache hits reuse the fleet digest without re-serializing the body; invalidation recomputes it."""
    module, _, _, _, _, _ = disk_api
    module.FLEET_CACHE_S = 60
    builds = 0
    def fake_build(profile):
        nonlocal builds
        builds += 1
        return dict(contract_version=1, profile=profile, generated_at='2026-12-01T00:00:00Z',
                    gateways=dict(state='ready', machines=[dict(name='hub', slots=builds, running=[])]),
                    ci=dict(state='ready', machines=[]))
    digest_calls = 0
    real_digest = module.fleet_digest
    def counting_digest(body):
        nonlocal digest_calls
        digest_calls += 1
        return real_digest(body)
    monkeypatch.setattr(module, '_build_fleet', fake_build)
    monkeypatch.setattr(module, 'fleet_digest', counting_digest)
    first = module.fleet_view()
    second = module.fleet_view()
    assert first['hash'] == second['hash']
    assert builds == 1 and digest_calls == 1
    module._fleet_invalidate()
    third = module.fleet_view()
    assert third['hash'] != first['hash']
    assert builds == 2 and digest_calls == 2


def test_ui_api_auth_avoids_importing_web_server(disk_api, monkeypatch):
    _, client, _, _, _, _ = disk_api
    ui_pkg = types.ModuleType('hermes_cli.ui_api')
    ui_pkg.__path__ = []
    auth_mod = types.ModuleType('hermes_cli.ui_api.auth')
    auth_mod.has_session_token = lambda req: req.headers.get('authorization') == f'Bearer {req.app.state.ui_session_token}'
    monkeypatch.setitem(sys.modules, 'hermes_cli.ui_api', ui_pkg)
    monkeypatch.setitem(sys.modules, 'hermes_cli.ui_api.auth', auth_mod)
    monkeypatch.setitem(sys.modules, 'hermes_cli.web_server', None)  # force ImportError if touched
    client.app.state.ui_session_token = 'ui-api-tok'
    assert client.get(PREFIX + '/inventory').status_code == 401
    assert client.get(PREFIX + '/inventory', headers={'Authorization': 'Bearer ui-api-tok'}).status_code == 200


