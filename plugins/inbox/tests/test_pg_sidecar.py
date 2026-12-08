"""Aurora sidecar routing must never create a fallback SQLite database."""
import importlib.util
from pathlib import Path
import sqlite3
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
        with pytest.raises(sqlite3.OperationalError):
            con.execute('SELECT * FROM items')
        assert not inbox.path.exists()
        assert inbox.exists()  # Availability is logical, not a legacy-file existence gate.
    finally:
        con.close()


def test_explicit_disposable_path_stays_sqlite(live, monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    inbox = store.Inbox(home=tmp_path / 'fixture')
    con = inbox._side()
    try:
        assert isinstance(con, sqlite3.Connection)
    finally:
        con.close()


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


def test_no_primary_retains_sqlite(live):
    con = store.Inbox(home=live)._side()
    try:
        assert isinstance(con, sqlite3.Connection)
    finally:
        con.close()


@pytest.mark.parametrize('source', ['env', '.env', 'aurora-cp.env'])
def test_store_specific_inbox_flag_routes_without_primary(live, monkeypatch, source):
    """Non-hub Macs (HERMES_AURORA_PRIMARY=0/unset) activate PG Inbox via HERMES_AURORA_INBOX=1."""
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    if source == 'env':
        monkeypatch.setenv('HERMES_AURORA_INBOX', '1')
    else:
        (live / source).write_text('HERMES_AURORA_PRIMARY=0\nHERMES_AURORA_INBOX=1\n')
    inbox = store.Inbox(home=live)
    con = inbox._side()
    try:
        assert not isinstance(con, sqlite3.Connection)
        assert inbox.exists()
        assert not inbox.path.exists()
    finally:
        con.close()


def test_explicit_falsy_inbox_flag_overrides_primary_in_tests_and_fails_closed_live(live, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_INBOX', '0')
    con = store.Inbox(home=live)._side()
    try:
        assert isinstance(con, sqlite3.Connection)
    finally:
        con.close()
    bridge = store.Inbox._pg_bridge()
    monkeypatch.setattr(bridge, 'test_sqlite_allowed', lambda: False)
    with pytest.raises(sqlite3.OperationalError, match='HERMES_AURORA_INBOX=1'):
        bridge.config(live)


def test_concurrent_pg_bridge_load_never_exposes_partial_dbapi_module(tmp_path):
    """Concurrent ThreadPoolExecutor callers (_gather_items_payload) must wait for _load() exec_module."""
    import concurrent.futures
    import sys

    bridge_path = HERE / 'pg_bridge.py'
    dbapi_key = f"_inbox_cp_dbapi_{(HERE / 'dbapi.py').stat().st_mtime_ns}"
    guard_key = f"_inbox_cp_guard_{(HERE.parent / 'aurora_cp.py').stat().st_mtime_ns}"
    bridge_key = f"_hermes_inbox_pg_bridge_{bridge_path.stat().st_mtime_ns}"
    for key in (dbapi_key, guard_key, bridge_key):
        sys.modules.pop(key, None)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(store.Inbox._pg_bridge) for _ in range(16)]
        mods = [f.result() for f in futures]
    assert all(hasattr(m, 'Connection') and hasattr(m._base, 'CPPostgresConnection') for m in mods)

