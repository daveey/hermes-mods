"""Aurora sidecar routing must never create a fallback SQLite database."""
import importlib.util
from pathlib import Path
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).resolve().parents[1] / "storage_errors.py"
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]

import pytest

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('_inbox_pg_test', HERE / 'store.py')
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


@pytest.fixture
def live(tmp_path, monkeypatch):
    home = tmp_path / 'hermes'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    return home


@pytest.mark.parametrize('source', ['env', '.env', 'aurora-cp.env'])
def test_live_primary_never_opens_sqlite(live, monkeypatch, source):
    if source == 'env':
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    else:
        (live / source).write_text('export HERMES_AURORA_PRIMARY="1"\n')
    inbox = store.Inbox(home=live)
    con = inbox._side()
    try:
        assert not isinstance(con, sqlite3.Connection)
        with pytest.raises(storage.OperationalError):
            con.execute('SELECT * FROM items')
        assert not inbox.path.exists()
        assert inbox.exists()  # Availability is logical, not a legacy-file existence gate.
    finally:
        con.close()


def test_explicit_disposable_path_stays_sqlite(live, monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    inbox = store.Inbox(home=tmp_path / 'fixture')
    with pytest.raises(storage.OperationalError, match='canonical home'):
        inbox._side()
    assert not inbox.path.exists()



def test_configured_profiles_route_without_legacy_file(live, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    other = live / 'profiles' / 'alpha'
    other.mkdir(parents=True)
    inbox = store.Inbox.for_home(other)
    con = inbox._side()
    try:
        assert not isinstance(con, sqlite3.Connection)
        assert inbox.exists()
        assert not inbox.path.exists()
    finally:
        con.close()


def test_atomic_uses_remote_transaction_without_sqlite(live, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    class Sessions:
        _aurora_primary = True
        def close(self):
            pass
    inbox = store.Inbox(home=live, db_factory=Sessions)
    bridge = inbox._pg_bridge()
    calls = []
    def post(self, path, payload):
        calls.append((path, payload))
        if path.endswith('/tx/begin'):
            return {'tx_id': 'fixture-tx'}
        return {'columns': ['locked'], 'rows': [[True]], 'rowcount': 1}
    monkeypatch.setattr(bridge.Connection, '_post', post)
    with inbox._atomic() as (conn, db):
        assert isinstance(conn, bridge.Connection)
        conn.execute('SELECT * FROM inbox.items')
    assert any(path.endswith('/commit') for path, _ in calls)
    assert any('pg_advisory_xact_lock' in p.get('sql', '') for _, p in calls)
    assert not inbox.path.exists()


def test_remote_profiles_discovered_without_sqlite(live, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    (live / 'profiles' / 'alpha').mkdir(parents=True)
    assert ('alpha', live / 'profiles' / 'alpha') in store.profile_homes(live)


def test_watch_uses_one_cp_watermark_for_all_profiles(live, monkeypatch):
    import threading
    assert not [t for t in threading.enumerate() if t.name == 'inbox-watch'], \
        'a prior test leaked a live Inbox watcher into this test\'s shared bridge mock'
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    spec = importlib.util.spec_from_file_location('_pg_inbox_dashboard', HERE / 'dashboard/plugin_api.py')
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    monkeypatch.setattr(api, '_store', lambda: store)
    bridge = store.Inbox._pg_bridge()
    calls = []
    class Cursor:
        def fetchone(self):
            return (7,)
    class Remote:
        def execute(self, sql):
            calls.append(sql)
            return Cursor()
        def close(self):
            pass
    monkeypatch.setattr(bridge, 'open_connection', lambda home: Remote())
    paths = [live / 'inbox/inbox.db', live / 'profiles/alpha/inbox/inbox.db']
    assert api._signature(paths) == tuple((str(p), 'postgres', 7) for p in paths)
    assert calls == ['SELECT version FROM change_version']


def test_no_primary_refuses_sqlite(live):
    inbox = store.Inbox(home=live)
    with pytest.raises(storage.OperationalError, match='Aurora primary is required'):
        inbox._side()
    assert not inbox.path.exists()


def test_concurrent_pg_bridge_and_routing_loads_never_expose_partial_modules(live, monkeypatch):
    """Concurrent ThreadPoolExecutor callers (_gather_items_payload) must wait for _load() exec_module."""
    import concurrent.futures
    import sys

    routing_spec = importlib.util.spec_from_file_location('_inbox_routing_test', HERE / 'routing.py')
    routing = importlib.util.module_from_spec(routing_spec)
    routing_spec.loader.exec_module(routing)

    bridge_path = HERE / 'pg_bridge.py'
    mtime = bridge_path.stat().st_mtime_ns
    keys = (
        f"_inbox_cp_dbapi_{(HERE / 'dbapi.py').stat().st_mtime_ns}",
        f"_inbox_cp_guard_{(HERE.parent / 'aurora_cp.py').stat().st_mtime_ns}",
        f"_hermes_inbox_pg_bridge_{mtime}",
        f"_inbox_routing_bridge_{mtime}",
    )
    for key in keys:
        sys.modules.pop(key, None)

    def worker(i):
        if i % 2 == 0:
            m = store.Inbox._pg_bridge()
            assert hasattr(m, 'Connection') and hasattr(m._base, 'CPPostgresConnection')
            return 'bridge'
        with pytest.raises(storage.OperationalError, match='Aurora primary is required'):
            routing.project_path(live)
        rb = sys.modules[f"_inbox_routing_bridge_{mtime}"]
        assert hasattr(rb, 'project_connection') and not getattr(rb, '_hermes_loading', False)
        return 'routing'

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(worker, i) for i in range(16)]
        results = [f.result() for f in futures]
    assert results.count('bridge') == 8 and results.count('routing') == 8

