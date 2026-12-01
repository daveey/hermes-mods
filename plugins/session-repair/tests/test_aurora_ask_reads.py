"""Retired SQLite absence must not hide authoritative asks or unavailability."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
import pytest
ROOT = Path(__file__).resolve().parents[1]

@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    spec = importlib.util.spec_from_file_location('_ask_scan_fixture', ROOT / 'scan.py')
    scan = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, scan)
    spec.loader.exec_module(scan)
    state = dict(calls=[], status=200, pending=True)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            assert self.path == '/v1/stores/pg-schema/user_steps/exec'
            assert payload['read_only'] is True
            assert self.headers['Authorization'] == 'Bearer fixture-token'
            state['calls'].append(payload)
            sql = payload['statements'][0]['sql']
            if sql.startswith('SELECT resolution'):
                result = dict(columns=['resolution'], rows=[[None]] if state['pending'] else [], rowcount=1)
            elif state.get('ask'):
                result = dict(columns=['id','revision','state','resolution','body'],
                              rows=[[state['ask']['requestId'],1,'open',None,json.dumps(state['ask'])]], rowcount=1)
            else:
                result = dict(columns=['id','revision','state','resolution','body'],
                              rows=[['fixture',1,'resolved','{}','{}']] if state['pending'] else [], rowcount=1)
            raw = json.dumps({'results': [result]}).encode()
            self.send_response(state['status'])
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    server = HTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setenv('HERMES_AURORA_CP_URL', f'http://127.0.0.1:{server.server_port}')
    class SessionDB:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setitem(sys.modules, 'hermes_state', types.SimpleNamespace(SessionDB=SessionDB))
    monkeypatch.setitem(sys.modules, 'hermes_state_outcome', types.SimpleNamespace(
        _lineage_ids=lambda db, sid: (sid,), _live_turn=lambda *a: False,
        _cron_items=lambda *a: [], _process_items=lambda *a: [], _subagent_items=lambda *a: []))
    src = scan.Sources.__new__(scan.Sources)
    src.home = lambda: tmp_path
    src.linked_chats = lambda: set()
    src.readers = types.SimpleNamespace(state_db=lambda: tmp_path / 'state.db',
        conn=lambda path: (_ for _ in ()).throw(AssertionError('SQLite fallback')))
    try: yield scan, src, state, tmp_path
    finally:
        server.shutdown()
        server.server_close()
        worker.join()

@pytest.mark.parametrize('reader', ['obligations', 'coverage'])
def test_absent_sqlite_still_reads_pg_and_propagates_failure(world, reader):
    scan, src, state, home = world
    call = (lambda: src.chat_obligations('session')) if reader == 'obligations' else (lambda: scan._red_ask_coverage(src, 'session'))
    path = home / 'user-steps/actions.sqlite3'
    assert not path.exists()
    state['status'] = 503
    with pytest.raises(sqlite3.Error): call()
    assert len(state['calls']) == 1
    state['status'] = 200
    first = call()
    if reader == 'obligations': assert first is True
    else: assert first[0] == set()
    state['pending'] = False
    second = call()
    if reader == 'obligations': assert second is False
    else: assert first[1] != second[1]
    assert len(state['calls']) == 3
    assert not path.exists()

def test_open_pg_ask_covers_exact_card_without_local_file(world):
    scan, src, state, home = world
    owner = dict(gatewayId='fixture', profile='default', storedSessionId='session')
    state['ask'] = dict(schemaVersion=2, owner=owner, requestId='00000000-0000-4000-8000-000000000001', revision=1,
        kind='choice', title='Choose scope', state='open',
        scope=dict(markdown='Decide scope for this card.', complete=True,
                   sourceRefs=[dict(type='kanban', gatewayId='fixture', profile='default', board='default', id='t_fixture')]),
        limits=[], exclusions=[], outcomes=dict(answer='Record the chosen scope'),
        choices=[dict(id='keep', label='Keep stopped', effect='answer')], aliases=[])
    assert scan._red_ask_coverage(src, 'session')[0] == {('default', 't_fixture')}
    assert len(state['calls']) == 1
    assert not (home / 'user-steps/actions.sqlite3').exists()


def test_inactive_missing_sqlite_is_empty_not_unavailable(world, monkeypatch):
    scan, src, state, home = world
    monkeypatch.setenv('HERMES_AURORA_USER_STEPS', '0')
    src.readers.conn = lambda path: None
    assert src.chat_obligations('session') is False
    assert scan._red_ask_coverage(src, 'session')[0] == set()
    assert state['calls'] == []
    assert not (home / 'user-steps/actions.sqlite3').exists()
