"""Read-only consumers must see fresh CP state, never a process-global SQL cache."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from test_withdrawal import complete_request, core, OWNER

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


@pytest.fixture
def orphan_cp(tmp_path, monkeypatch):
    """Real client/ActionStore over loopback SQL, not production PostgreSQL."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '0')
    path = tmp_path / 'actions.sqlite3'
    local = core.ActionStore(path)
    ref = dict(type='kanban', gatewayId=OWNER['gatewayId'], profile=OWNER['profile'],
               board='default', id='t_fixture_blocked')
    asks = {
        'projected': local.create(OWNER, complete_request(refs=[ref])),
        'ordinary': local.create(OWNER, complete_request()),
        'alias': local.create(OWNER, complete_request(aliases=[ref])),
    }
    db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    db.execute('CREATE TABLE kanban_projections(namespace,request_id,session,board,task,snapshot,request,'
               'PRIMARY KEY(namespace,request_id))')
    db.execute('INSERT INTO kanban_projections VALUES (?,?,?,?,?,?,?)',
               (local._ns(OWNER), asks['projected']['requestId'], OWNER['storedSessionId'],
                'default', ref['id'], '{}', '{}'))
    state = {'calls': [], 'fail_projection': False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state['calls'].append((self.path, payload))
            assert self.headers['Authorization'] == 'Bearer fixture-token'
            try:
                if self.path.endswith('/tx/begin'):
                    db.execute('BEGIN')
                    out = {'tx_id': 'fixture-tx'}
                elif self.path.endswith('/commit'):
                    db.commit()
                    out = {}
                elif self.path.endswith('/rollback'):
                    db.rollback()
                    out = {}
                else:
                    def execute(q):
                        if state['fail_projection'] and 'kanban_projections' in q['sql']:
                            raise sqlite3.OperationalError('projection read unavailable')
                        cur = db.execute(q['sql'], q.get('params', []))
                        return dict(columns=[c[0] for c in cur.description] if cur.description else [],
                                    rows=cur.fetchall() if cur.description else [], rowcount=cur.rowcount)
                    out = ({'results': [execute(q) for q in payload['statements']]}
                           if 'statements' in payload else execute(payload))
                status = 200
            except sqlite3.Error as exc:
                status, out = 503, {'detail': str(exc)}
            raw = json.dumps(out).encode()
            self.send_response(status)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    # Positive owner-absence seam; selection, bridge, store, withdrawal and receipts are real.
    monkeypatch.setattr(core, 'queue_controls_refresh', lambda *a, **kw: None)
    monkeypatch.setattr(core, 'server_owner', lambda sid: dict(OWNER, storedSessionId=sid))
    monkeypatch.setattr(core, '_owner_chat_absent', lambda owner: True)
    monkeypatch.setattr(core, '_absent_owner_sessions', lambda owner, sessions: set(sessions))
    try:
        store = core.ActionStore(path)
        assert store.is_aurora
        ledger = core.Ledger(tmp_path / 'ledger', tmp_path / 'missing-state.db')
        yield store, ledger, db, asks, state
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        db.close()


def test_aurora_orphan_sweep_preserves_projection_custody(orphan_cp):
    store, ledger, db, asks, state = orphan_cp
    ids = {r['requestId'] for r, life in store.moot_candidates(OWNER)}
    assert ids == {asks['ordinary']['requestId']}
    core.reconcile_moot(store, ledger, OWNER, boards=[])
    assert {key: store.view(OWNER, r['requestId'])['state'] for key, r in asks.items()} == {
        'projected': 'open', 'ordinary': 'withdrawn', 'alias': 'open'}
    assert state['calls']
    # Protected projection remains mutable by its actual lifecycle owner.
    db.execute('DELETE FROM kanban_projections')
    assert asks['projected']['requestId'] in {r['requestId'] for r, _ in store.moot_candidates(OWNER)}


@pytest.mark.parametrize('column,value', [('namespace', 'other-namespace'), ('session', 'other-session')])
def test_aurora_projection_exclusion_is_namespace_and_session_qualified(orphan_cp, column, value):
    store, ledger, db, asks, state = orphan_cp
    db.execute(f'UPDATE kanban_projections SET {column}=?', (value,))
    assert {r['requestId'] for r, _ in store.moot_candidates(OWNER)} == {
        asks['projected']['requestId'], asks['ordinary']['requestId']}


def test_aurora_projection_read_error_is_not_absence(orphan_cp):
    store, ledger, db, asks, state = orphan_cp
    state['fail_projection'] = True
    before = list(db.iterdump())
    with pytest.raises(sqlite3.OperationalError, match='projection read unavailable'):
        store.moot_candidates(OWNER)
    with pytest.raises(sqlite3.OperationalError, match='projection read unavailable'):
        core.reconcile_moot(store, ledger, OWNER, boards=[])
    assert list(db.iterdump()) == before
    state['fail_projection'] = False
    assert store.get(OWNER, asks['projected']['requestId'])['state'] == 'open'
