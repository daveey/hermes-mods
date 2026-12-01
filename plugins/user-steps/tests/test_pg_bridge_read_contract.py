"""Read-only consumers must see fresh CP state, never a process-global SQL cache."""
import importlib.util
from pathlib import Path
import sqlite3

import pytest


def bridge():
    spec = importlib.util.spec_from_file_location('read_contract_bridge', Path(__file__).parents[1] / 'pg_bridge.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_panel_read_only_contract_and_freshness(monkeypatch, tmp_path):
    mod = bridge()
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:9')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    path = tmp_path / 'user-steps' / 'actions.sqlite3'
    conn = mod.open_user_steps_pg(path, read_only=True, timeout=5.0)
    calls = []
    def post(route, payload):
        calls.append((route, payload))
        assert payload['read_only'] is True
        return {'results': [{'columns': ['state'], 'rows': [[str(len(calls))]], 'rowcount': 1}]}
    monkeypatch.setattr(conn, '_post', post)
    assert dict(conn.execute('SELECT state FROM requests WHERE id=?', ('request',)).fetchone()) == {'state': '1'}
    assert dict(conn.execute('SELECT state FROM requests WHERE id=?', ('request',)).fetchone()) == {'state': '2'}
    assert conn.timeout == 5.0
    assert all(route == '/v1/stores/pg-schema/user_steps/exec' for route, _ in calls)
    assert not conn.in_transaction
    conn.close()
    assert len(calls) == 2
    assert not path.exists()


def test_no_auth_cross_talk_or_prewrite_cache(monkeypatch):
    mod = bridge()
    calls = []
    value = ['old']
    def post(self, route, payload):
        calls.append((self.token, payload))
        sql = payload['statements'][0]['sql']
        if sql.startswith('UPDATE'):
            value[0] = 'new'
        return {'results': [{'columns': ['value'], 'rows': [[self.token + ':' + value[0]]], 'rowcount': 1}]}
    monkeypatch.setattr(mod.CPPostgresConnection, '_post', post)
    a = mod.CPPostgresConnection('http://127.0.0.1:9', 'a')
    b = mod.CPPostgresConnection('http://127.0.0.1:9', 'b', read_only=True)
    sql = 'SELECT state FROM requests'
    assert a.execute(sql).fetchone()[0] == 'a:old'
    assert b.execute(sql).fetchone()[0] == 'b:old'
    a.execute('UPDATE requests SET state=?', ('new',))
    assert a.execute(sql).fetchone()[0] == 'a:new'
    assert b.execute(sql).fetchone()[0] == 'b:new'
    assert len(calls) == 5


def test_bridge_read_failure_is_not_empty_success(monkeypatch):
    mod = bridge()
    conn = mod.CPPostgresConnection('http://127.0.0.1:9', 'fixture-token', read_only=True)
    def fail(*args):
        raise sqlite3.OperationalError('fixture unavailable')
    monkeypatch.setattr(conn, '_post', fail)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute('SELECT state FROM requests')
