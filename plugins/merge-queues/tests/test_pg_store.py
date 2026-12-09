"""Aurora routing must be live-path-only, fail closed, and never touch live CP in tests."""
import gc
import json
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).resolve().parents[1] / "mods_db_errors.py"
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]

import urllib.error
import urllib.request
from unittest.mock import patch

import pytest
from merge_queues_under_test.store import Store
from merge_queues_under_test.service import Service


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_MERGE_QUEUES_AURORA_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    for name in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES', 'HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN'):
        monkeypatch.delenv(name, raising=False)


def test_primary_live_path_never_falls_back(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    # Initialization must check the deployed schema, not silently defer to SQLite.
    with pytest.raises(storage.OperationalError):
        Store(home / 'merge-queues/history.sqlite')
    assert not (home / 'merge-queues/history.sqlite').exists()


def test_aurora_cp_env_alone_selects_live_store(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:1\nHERMES_AURORA_CP_TOKEN=fixture\n')
    with pytest.raises(storage.OperationalError):
        Service(home).store()
    assert not (home / 'merge-queues/history.sqlite').exists()


def test_primary_custom_path_stays_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    path = tmp_path / 'offline' / 'history.sqlite'
    s = Store(path)
    s.set_meta('test', 1)
    assert s.get_meta('test') == 1 and path.exists()


def test_dotenv_primary_and_explicit_environment_false(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / '.env').write_text('HERMES_AURORA_PRIMARY=1\n')
    with pytest.raises(storage.OperationalError):
        Service(home).store()
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    Service(home).store().set_meta('local', 1)
    assert (home / 'merge-queues/history.sqlite').exists()


def test_bridge_transaction_rollback_and_commit(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    requests = []
    def respond(req, timeout):
        assert req.full_url.startswith('http://127.0.0.1:1/v1/stores/pg-schema/merge_queues/')
        assert req.get_header('Authorization') == 'Bearer fixture'
        payload = json.loads(req.data)
        requests.append((req.full_url, payload))
        if req.full_url.endswith('/tx/begin'):
            data = {'tx_id': 'fixture'}
        elif req.full_url.endswith('/exec'):
            if payload.get('sql') and payload['params'] == ['bad']:
                raise storage.OperationalError('fixture failure')
            result = {'columns': ['value'], 'rows': [['1']], 'rowcount': 1}
            data = result if 'sql' in payload else {'results': [result]}
        else:
            data = {}
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return json.dumps(data).encode()
        return Response()
    with patch.object(urllib.request, 'urlopen', respond):
        store = Service(tmp_path / 'home').store()
        assert store.get_meta('x') == 1
        store.set_meta('x', 2)
        with pytest.raises(storage.OperationalError, match='fixture failure'):
            with store._conn() as c:
                c.execute('INSERT INTO meta VALUES (?, NULL)', ['bad'])
        assert any(url.endswith('/commit') for url, _ in requests)
        assert requests[-1][0].endswith('/rollback')
    assert not (tmp_path / 'home/merge-queues/history.sqlite').exists()


def test_sqlite_test_backend_closes_connections(tmp_path):
    # SQLite's native context manager commits/rolls back but does not close.
    # The injected backend must match CPConnection's close-on-exit lifetime,
    # otherwise a later GC checkpoints old WAL writes during Aurora operations.
    with patch.object(sqlite3, 'connect', wraps=sqlite3.connect) as connect:
        store = Service(tmp_path / 'home').store()
        store.set_meta('before', 1)
    assert connect.call_count == 2
    connection = store._connection_factory(store.path)
    with connection as c:
        assert c.execute('SELECT value FROM meta WHERE key=?', ('before',)).fetchone() == ('1',)
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        connection.execute('SELECT 1')


@pytest.mark.parametrize('cp_available', [False, True])
def test_existing_store_switches_without_reopening_sqlite(tmp_path, monkeypatch, cp_available):
    store = Service(tmp_path / 'home').store()
    store.set_meta('before', 1)

    def files():
        # Include WAL/SHM too: unchanged main-file mtime alone misses WAL writes.
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in store.path.parent.iterdir()}

    before = files()
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    requests = []

    def respond(req, timeout):
        # Exercise delayed finalization during the CP call, not before the baseline.
        gc.collect()
        requests.append(req.full_url)
        if not cp_available:
            raise urllib.error.URLError('fixture unavailable')
        if req.full_url.endswith('/tx/begin'):
            data = {'tx_id': 'fixture'}
        elif req.full_url.endswith('/exec'):
            data = {'columns': ['value'], 'rows': [['2']], 'rowcount': 1}
        else:
            data = {}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): return json.dumps(data).encode()
        return Response()

    # Guard both the injected fallback and the raw opener. Even a read-only
    # reopening violates cutover, regardless of whether it changes file bytes.
    with patch.object(store, '_connection_factory', side_effect=AssertionError('SQLite fallback')) as fallback, \
            patch.object(sqlite3, 'connect', side_effect=AssertionError('SQLite reopened')) as connect, \
            patch.object(urllib.request, 'urlopen', respond):
        if cp_available:
            store.set_meta('after', 2)
            assert store.get_meta('after') == 2
            assert any(url.endswith('/commit') for url in requests)
        else:
            with pytest.raises(storage.OperationalError, match='URLError'):
                store.set_meta('after', 2)
        assert requests and all('/v1/stores/pg-schema/merge_queues/' in url for url in requests)
        fallback.assert_not_called()
        connect.assert_not_called()
        assert files() == before

    # Verification is deliberately after the no-touch interval; close this
    # inspection connection explicitly as well as ending its transaction.
    from contextlib import closing
    with closing(sqlite3.connect(store.path)) as c:
        assert c.execute('SELECT key, value FROM meta').fetchall() == [('before', '1')]


def test_cp_config_precedence_and_profile_boundary(tmp_path, monkeypatch):
    from merge_queues_under_test.pg_bridge import aurora_config
    home = tmp_path / 'home'
    live = home / 'merge-queues/history.sqlite'
    (home / 'aurora-cp.env').write_text('export HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_TOKEN=cp-file\n')
    assert aurora_config(live) == ('http://127.0.0.1:1', 'cp-file')
    (home / '.env').write_text('HERMES_AURORA_CP_TOKEN=dot-file\n')
    assert aurora_config(live)[1] == 'dot-file'
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'process')
    assert aurora_config(live)[1] == 'process'
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'other-profile'))
    assert aurora_config(live) is None


def test_http_integrity_error_and_closed_connection():
    import urllib.error
    from merge_queues_under_test.pg_bridge import CPConnection
    c = CPConnection('http://127.0.0.1:1', '')
    with patch.object(urllib.request, 'urlopen', side_effect=urllib.error.HTTPError('fixture', 409, 'conflict', {}, None)):
        with pytest.raises(storage.IntegrityError):
            c.execute('INSERT INTO meta VALUES (?,?)', ['a', 'b'])
    c.close()
    with pytest.raises(storage.ProgrammingError):
        c.execute('SELECT 1')

