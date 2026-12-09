"""Shared bridge contracts exercised through every independent compatibility loader."""
import http.client
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import urllib.error
import urllib.request

import pytest

PLUGINS = Path(__file__).resolve().parents[2]
ADAPTERS = ('throughput/pg_bridge.py', 'inbox/dbapi.py',
            'slack-workspace/dbapi.py', 'compute-rentals/pg_bridge.py',
            'inbox/pg_bridge.py', 'slack-workspace/pg_bridge.py')


def load(path):
    spec = importlib.util.spec_from_file_location('_bridge_contract', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=ADAPTERS)
def connection(request, monkeypatch):
    module = load(PLUGINS / request.param)
    monkeypatch.setattr('time.sleep', lambda _: None)
    if request.param in ('inbox/pg_bridge.py', 'slack-workspace/pg_bridge.py'):
        return module.Connection('http://127.0.0.1:9', 'fixture', 'fixture-namespace')
    return module.CPPostgresConnection('http://127.0.0.1:9', 'fixture')


class Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return self.body


def http_error(code):
    return urllib.error.HTTPError('http://127.0.0.1:9', code, 'failure', {},
                                  io.BytesIO(b'{"detail":"fixture error"}'))


ERRORS = [http.client.RemoteDisconnected, TimeoutError, ConnectionResetError,
          BrokenPipeError, lambda: urllib.error.URLError(TimeoutError()),
          *(lambda code=code: http_error(code) for code in (502, 503, 504))]


@pytest.mark.parametrize('error', ERRORS)
@pytest.mark.parametrize('operation', ['begin', 'read'])
def test_restart_retry_is_bounded_and_recovers(connection, monkeypatch, error, operation):
    calls = []

    def opener(req, **kwargs):
        payload = json.loads(req.data)
        calls.append((req.full_url, payload))
        if len(calls) <= 3:
            raise error()
        if req.full_url.endswith('/begin'):
            return Response({'tx_id': 'fixture-tx'})
        return Response({'results': [{'columns': ['ok'], 'rows': [[1]], 'rowcount': 1}]})

    monkeypatch.setattr(urllib.request, 'urlopen', opener)
    if operation == 'begin':
        connection.begin()
        # Namespaced adapters also acquire their advisory transaction lock.
        assert connection.in_transaction
    else:
        connection.read_only = True
        assert connection.execute('SELECT 1').fetchone()[0] == 1
    assert len([url for url, _ in calls if url == calls[0][0]]) == 4
    assert all(payload == calls[0][1] for url, payload in calls if url == calls[0][0])


@pytest.mark.parametrize('error', [http.client.RemoteDisconnected, TimeoutError,
                                  ConnectionRefusedError,
                                  lambda: urllib.error.URLError(ConnectionRefusedError()),
                                  lambda: http_error(503), lambda: http_error(403)])
@pytest.mark.parametrize('operation', ['begin', 'read', 'write', 'tx_exec', 'tx_many', 'commit', 'savepoint'])
def test_retry_budget_and_no_replay(connection, monkeypatch, error, operation):
    calls = []
    sleeps = []
    monkeypatch.setattr('time.sleep', sleeps.append)

    def opener(req, **kwargs):
        calls.append(req.full_url)
        raise error()

    monkeypatch.setattr(urllib.request, 'urlopen', opener)
    if operation in ('tx_exec', 'tx_many', 'commit', 'savepoint'):
        connection._tx_id = 'fixture-tx'
    connection.read_only = operation == 'read'
    actions = {
        'begin': connection.begin,
        'read': lambda: connection.execute('SELECT 1'),
        # Read-write single-shot calls must not replay, even for SELECT SQL.
        'write': lambda: connection.execute('SELECT 1'),
        'tx_exec': lambda: connection.execute('SELECT 1'),
        'tx_many': lambda: connection.executemany('SELECT ?', [(1,)]),
        'commit': connection.commit,
        'savepoint': lambda: connection.execute('SAVEPOINT fixture'),
    }
    with pytest.raises(sqlite3.OperationalError):
        actions[operation]()
    exc = error()
    transient = isinstance(exc, (http.client.RemoteDisconnected, TimeoutError)) or (
        isinstance(exc, urllib.error.HTTPError) and exc.code == 503)
    expected = 4 if transient and operation in ('begin', 'read') else 1
    assert len(calls) == expected
    assert len(sleeps) == expected - 1


def test_symlink_loaders_do_not_mutate_global_import_state(tmp_path):
    argv = list(sys.argv)
    path = list(sys.path)
    for adapter in ADAPTERS:
        plugin, filename = adapter.split('/')
        link = tmp_path / plugin
        if not link.exists():
            link.symlink_to(PLUGINS / plugin, target_is_directory=True)
        module = load(link / filename)
        cls = module.CPPostgresConnection if hasattr(module, 'CPPostgresConnection') else module.Connection
        assert any(Path(base.__init__.__code__.co_filename) == PLUGINS / 'pg_bridge.py'
                   for base in cls.__mro__ if base is not object)
    assert sys.argv == argv
    assert sys.path == path


def test_ledger_specific_transaction_and_savepoint_policies(monkeypatch):
    module = load(PLUGINS / 'compute-rentals/pg_bridge.py')
    conn = module.CPPostgresConnection('http://127.0.0.1:9', 'fixture', schema='worker_scaler')
    seen = []

    def post(path, payload, **kwargs):
        seen.append((path, payload, kwargs))
        return {'tx_id': 'fixture-tx'}

    monkeypatch.setattr(conn, '_post', post)
    assert conn.row_factory is None
    conn.execute('BEGIN IMMEDIATE')
    assert seen[1][1]['sql'] == "SELECT k FROM slot WHERE k='slot' FOR UPDATE"
    for sql, action in [('SAVEPOINT Fixture', 'savepoint'),
                        ('ROLLBACK TO SAVEPOINT Fixture', 'rollback'),
                        ('RELEASE SAVEPOINT Fixture', 'release')]:
        conn.execute(sql)
        assert seen[-1] == ('/v1/stores/pg-schema/worker_scaler/tx/fixture-tx/savepoint',
                            {'action': action, 'name': 'fixture'}, {})
    with pytest.raises(sqlite3.OperationalError):
        conn.executescript('DELETE FROM slot;')
    conn.executescript('CREATE TABLE IF NOT EXISTS slot(k TEXT);')

    def fail_commit(path, payload, **kwargs):
        if path.endswith('/commit'):
            raise sqlite3.OperationalError('ambiguous commit')
        return post(path, payload, **kwargs)

    monkeypatch.setattr(conn, '_post', fail_commit)
    with pytest.raises(sqlite3.OperationalError):
        conn.commit()
    assert conn.in_transaction
    conn.close()
    assert seen[-1][0].endswith('/rollback')
    conn = module.CPPostgresConnection('http://127.0.0.1:9', 'fixture')
    monkeypatch.setattr(conn, '_post', post)
    with conn:
        assert conn.in_transaction
    assert not conn.in_transaction
