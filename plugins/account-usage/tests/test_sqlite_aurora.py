import importlib.util
import sqlite3
import sys
import json
import threading
from contextlib import contextmanager
from types import SimpleNamespace, ModuleType
from unittest.mock import Mock
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location('b5_' + name, ROOT / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    return tmp_path


def test_selection_cp_failure_never_creates_sqlite(live):
    selection = load('selection')
    path = live / 'account_usage_selection.sqlite3'
    with pytest.raises(selection._storage._load('throughput/pg_bridge.py').OperationalError):
        selection.PendingStore(path)
    assert not path.exists()


def test_forecast_uses_cp_even_without_sqlite_file(live):
    forecast = load('forecast')
    with pytest.raises(forecast._storage._load('throughput/pg_bridge.py').OperationalError):
        forecast.read_samples(live, 'example', 0)
    assert not (live / forecast.PACING_DB).exists()


def test_selection_explicit_cp_fixture_consumes_once(live, monkeypatch, cp_store):
    selection = load('selection')
    cp = cp_store
    monkeypatch.setattr(selection._storage, 'open_store', cp.open_store)
    store = selection.PendingStore(live / 'account_usage_selection.sqlite3')
    key = ('profile', 'session', 'example')
    store.replace(key, expected_revision=0, model='example', account_id='example')
    assert store.consume(key, model='example')['revision'] == 1
    assert store.consume(key, model='example') is None


@pytest.fixture(params=[('absent', False), ('quarantined', False),
                        ('absent', True), ('quarantined', True)])
def runtime(live, monkeypatch, request):
    """Exercise real wrappers without needing a private core checkout."""
    selection = load('selection')
    state, profile = request.param
    if profile:
        # Credentials live only at the root; HERMES_HOME may remain the root
        # while the registered runtime belongs to a named profile.
        (live / 'aurora-cp.env').write_text(
            'HERMES_AURORA_CP_URL=http://127.0.0.1:1\nHERMES_AURORA_CP_TOKEN=fixture\n')
        monkeypatch.delenv('HERMES_AURORA_CP_URL')
        monkeypatch.delenv('HERMES_AURORA_CP_TOKEN')
        live = live / 'profiles' / 'fixture'
        live.mkdir(parents=True)
    path = live / 'account_usage_selection.sqlite3'
    if state == 'quarantined':
        path.write_bytes(b'retained fixture source')
        path.rename(live / 'retained.sqlite3')
    constants = ModuleType('hermes_constants')
    constants.get_hermes_home = lambda: live
    middleware = ModuleType('hermes_cli.middleware')
    class DownstreamError(Exception):
        def __init__(self, original):
            self.original = original
    middleware._DownstreamExecutionError = DownstreamError
    monkeypatch.setitem(sys.modules, 'hermes_constants', constants)
    monkeypatch.setitem(sys.modules, 'hermes_cli.middleware', middleware)
    agent = SimpleNamespace(provider='example', model='before', base_url='https://example.com')
    server = SimpleNamespace(_sessions={'runtime': {'agent': agent, 'profile_home': str(live)}},
                             _sessions_lock=threading.RLock(), _hermes_home=str(live))
    monkeypatch.setitem(sys.modules, 'tui_gateway.server', server)
    integration = object.__new__(selection.ExecutionIntegration)
    integration.home, integration.active, integration.error = str(live), False, 'core drift'
    integration.calling_agent = lambda: agent
    return selection, integration, agent, path, DownstreamError


def test_route_change_checks_cp_without_legacy_source(runtime):
    selection, integration, agent, path, _ = runtime
    def switch(agent):
        agent.model = 'after'
    with pytest.raises(selection._storage._load('throughput/pg_bridge.py').OperationalError):
        integration.route_wrapper(switch)(agent)
    assert agent.model == 'after'
    assert not path.exists()


def test_disabled_integration_checks_cp_fail_closed(runtime):
    _, integration, _, path, error = runtime
    downstream = Mock(return_value='must not send')
    with pytest.raises(error):
        integration.middleware(next_call=downstream, request={})
    downstream.assert_not_called()
    assert not path.exists()


def test_missing_lease_checks_cp_fail_closed(runtime, monkeypatch):
    selection, _, agent, path, _ = runtime
    @contextmanager
    def missing(**kwargs):
        raise selection.LeaseMissing('missing fixture lease')
        yield
    monkeypatch.setattr(selection, 'owner_scope', missing)
    with pytest.raises(selection._storage._load('throughput/pg_bridge.py').OperationalError):
        selection.SelectionService(path.parent).consume_for_agent(agent)
    assert not path.exists()


def test_runtime_rejection_is_portable_atomic_and_scoped(tmp_path, monkeypatch, cp_store):
    selection = load('selection')
    cp = cp_store
    monkeypatch.setattr(selection._storage, 'open_store', cp.open_store)
    store = selection.PendingStore(tmp_path / 'account_usage_selection.sqlite3')
    runtime = 'runtime"\\%_'
    def key(r, c, p='example', home='profile'):
        return home, json.dumps([r, c]), p
    target = [key(runtime, 'old'), key(runtime, 'new', 'other')]
    untouched = [key('unrelated', 'old'), key(runtime + 'suffix', 'new'),
                 key(runtime, 'new', home='other-profile')]
    for k in target + untouched:
        store.replace(k, expected_revision=0, model='before', account_id='fixture')
    consumed = key(runtime, 'consumed')
    store.replace(consumed, expected_revision=0, model='before', account_id='fixture')
    store.consume(consumed, model='before')
    assert store.reject_runtime('profile', runtime)
    for k in target:
        assert store.read(k)['state'] == 'rejected'
        assert store.read(k)['revision'] == 2
    for k in untouched:
        assert store.read(k)['state'] == 'pending'
        assert store.read(k)['revision'] == 1
    assert store.read(consumed)['state'] == 'consumed'
    assert not store.reject_runtime('profile', runtime)


@pytest.fixture
def working_cp(runtime, monkeypatch):
    import os
    from urllib.parse import urlparse
    url = os.environ.get('HERMES_AUX_TEST_CP_URL')
    if not url:
        pytest.skip('requires disposable local CP + PostgreSQL')
    parsed = urlparse(url)
    assert parsed.hostname == '127.0.0.1' and parsed.port not in (None, 8780)
    monkeypatch.setenv('HERMES_AURORA_CP_URL', url)
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    selection, integration, agent, path, error = runtime
    store = selection.PendingStore(path)
    key = str(path.parent), json.dumps(['runtime', 'conversation']), agent.provider
    store.replace(key, expected_revision=0, model='before', account_id='fixture')
    return selection, integration, agent, path, error, store, key


def test_real_cp_empty_intent_still_allows_unselected_chat(working_cp, monkeypatch):
    selection, integration, agent, path, _, store, key = working_cp
    store.cancel(key, expected_revision=1)
    owner = Mock(side_effect=AssertionError('disabled owner resolver must not run'))
    monkeypatch.setattr(selection, 'owner_scope', owner)
    downstream = Mock(return_value='unselected')
    assert integration.middleware(next_call=downstream, request={}) == 'unselected'
    owner.assert_not_called()
    @contextmanager
    def missing(**kwargs):
        raise selection.LeaseMissing('missing fixture lease')
        yield
    monkeypatch.setattr(selection, 'owner_scope', missing)
    assert selection.SelectionService(path.parent).consume_for_agent(agent) is None
    assert not path.exists()


@pytest.mark.parametrize('retained', [False, True])
def test_real_cp_route_away_back_and_guarded_dispatch(working_cp, monkeypatch, retained):
    selection, integration, agent, path, error, store, key = working_cp
    if retained:
        # A retained real source must neither select SQLite nor hide JSON1 SQL
        # incompatibility. Record its bytes so it cannot be silently modified.
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE retained (value TEXT)')
        original = path.read_bytes()
    unrelated = (key[0], json.dumps(['other-runtime', 'conversation']), key[2])
    store.replace(unrelated, expected_revision=0, model='before', account_id='fixture')
    def switch(agent, model):
        agent.model = model
    wrapped = integration.route_wrapper(switch)
    wrapped(agent, 'away')
    wrapped(agent, 'before')
    assert store.read(key)['state'] == 'rejected'
    assert store.read(key)['revision'] == 2
    assert store.read(unrelated)['state'] == 'pending'
    store.replace(key, expected_revision=2, model='before', account_id='fixture')
    @contextmanager
    def owner(**kwargs):
        yield SimpleNamespace(key=key)
    monkeypatch.setattr(selection, 'owner_scope', owner)
    downstream = Mock(return_value='must not send')
    with pytest.raises(error):
        integration.middleware(next_call=downstream, request={})
    downstream.assert_not_called()
    @contextmanager
    def missing(**kwargs):
        raise selection.LeaseMissing('missing fixture lease')
        yield
    monkeypatch.setattr(selection, 'owner_scope', missing)
    with pytest.raises(selection.LeaseMissing):
        selection.SelectionService(path.parent).consume_for_agent(agent)
    if retained:
        assert path.read_bytes() == original
    else:
        assert not path.exists()

@pytest.mark.parametrize('retained', [False, True])
@pytest.mark.parametrize('primary', ['0', '1'])
def test_production_cp_outage_never_opens_legacy_stores(live, monkeypatch, retained, primary):
    selection, forecast = load('selection'), load('forecast')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', primary)
    monkeypatch.setenv('HERMES_AURORA_ACCOUNT_USAGE', '0')
    paths = [live / 'account_usage_selection.sqlite3', live / forecast.PACING_DB]
    before = []
    if retained:
        for path in paths:
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE retained (value TEXT)')
                db.execute("INSERT INTO retained VALUES ('must not be read')")
            before.append(path.read_bytes())
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError('production opened retired SQLite')
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    for mod, operation in (
        (selection, lambda: selection.PendingStore(paths[0])),
        (forecast, lambda: forecast.read_samples(live, 'anthropic', 0)),
    ):
        with pytest.raises(mod._storage._load('throughput/pg_bridge.py').OperationalError):
            operation()
    assert calls == []
    if retained:
        assert [path.read_bytes() for path in paths] == before
    else:
        assert all(not path.exists() for path in paths)


def test_production_nonlive_path_refused_not_silently_local(live, monkeypatch):
    selection = load('selection')
    path = live / 'fixture.sqlite'
    sqlite_open = Mock(side_effect=AssertionError('local fallback reached'))
    monkeypatch.setattr(sqlite3, 'connect', sqlite_open)
    with pytest.raises(selection._storage._load('throughput/pg_bridge.py').OperationalError,
                       match='exact default/profile path'):
        selection.PendingStore(path)
    sqlite_open.assert_not_called()
    assert not path.exists()
