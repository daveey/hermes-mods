"""Real HTTP CP transport and Desktop REST wiring for operator controls."""
import http.server
import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_direct_aurora_asks import _load
from test_model import model, bundle, task


@pytest.fixture
def controls(monkeypatch):
    calls = []
    state = {'name': 'example', 'paused': False, 'pause_epoch': 2}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, payload):
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            calls.append(('GET', self.path, None, self.headers.get('Authorization')))
            self.reply(200, {'lanes': [state]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(('POST', self.path, body, self.headers.get('Authorization')))
            if self.path.endswith('/directives'):
                self.reply(201, {'directive': {'id': 42, **body}})
            elif body['expected_epoch'] != state['pause_epoch']:
                self.reply(409, {'detail': {'error': 'stale_pause_epoch', 'current_epoch': state['pause_epoch']}})
            else:
                state['paused'] = self.path.endswith('/pause')
                state['pause_epoch'] += int(state['paused'])
                self.reply(200, {'lane': state})

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-control-token')
    api = _load('_sp_controls_api', 'dashboard/plugin_api.py')
    app = FastAPI()
    app.include_router(api.router, prefix='/panel')
    try:
        with TestClient(app) as client:
            yield client, calls, state, api
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_lane_read_pause_resume_epoch_conflict(controls):
    client, calls, state, _ = controls
    assert client.get('/panel/lane-control', params={'lane': 'example'}).json()['lane']['pause_epoch'] == 2
    payload = {'lane': 'example', 'action': 'pause', 'expected_epoch': 2}
    assert client.post('/panel/lane-control', json=payload).json()['lane']['paused'] is True
    assert calls[-1][1:3] == ('/v1/lanes/example/pause', {
        'actor': 'human:desktop', 'expected_epoch': 2, 'reason': 'Desktop operator request'})
    payload.update(action='resume')
    conflict = client.post('/panel/lane-control', json=payload)
    assert conflict.status_code == 409
    assert conflict.json()['detail'] == {'error': 'stale_pause_epoch', 'current_epoch': 3}
    assert state['paused'] is True
    payload['expected_epoch'] = 3
    assert client.post('/panel/lane-control', json=payload).json()['lane']['paused'] is False
    assert all(c[3] == 'Bearer fixture-control-token' for c in calls)
    assert client.get('/panel/lane-control', params={'lane': 'missing'}).status_code == 404


@pytest.mark.parametrize('epoch', [None, -1, True, '2', 1.5])
def test_invalid_epoch_never_posts(controls, epoch):
    client, calls, _, _ = controls
    res = client.post('/panel/lane-control', json={'lane': 'example', 'action': 'resume', 'expected_epoch': epoch})
    assert res.status_code == 422
    assert not calls


def test_directive_wire_and_blank_validation(controls):
    client, calls, _, _ = controls
    res = client.post('/panel/directive', json={'card_id': 't_example', 'body': '  Please preserve evidence.  ', 'session': 'chat'})
    assert res.status_code == 200
    assert res.json()['directive']['id'] == 42
    assert calls[-1][1:3] == ('/v1/cards/t_example/directives', {
        'body': 'Please preserve evidence.', 'author': 'human:desktop', 'author_kind': 'human', 'run_id': None})
    for field in ('body', 'card_id'):
        payload = {'card_id': 't_example', 'body': 'hello', field: '  '}
        assert client.post('/panel/directive', json=payload).status_code == 400
    assert len(calls) == 1


def test_running_contract_conflict_is_actionable_without_retry(controls, monkeypatch):
    client, calls, _, api = controls
    aa = api._aurora_asks_module()

    def locked(**kwargs):
        raise aa.AuroraAsksError(409, 'locked', detail={'detail': {
            'error': 'card_running_locked', 'locked_fields': ['title']}})

    monkeypatch.setattr(aa, 'submit_card_action', locked)
    res = client.post('/panel/card-action', json={'card_id': 't_example', 'action': 'release'})
    assert res.status_code == 409
    detail = res.json()['detail']
    assert detail['error'] == 'card_running_locked'
    assert detail['locked_fields'] == ['title']
    assert 'Send Directive' in detail['message']
    assert not calls


def test_model_carries_directive_count_and_lane():
    row = task(status='running', lane='example', unacked_directive_count=3)
    reduced = model.reduce_panel(bundle(row), now=1795281000, wire=True)
    views = [v for rows in reduced['sections'].values() for v in rows]
    assert len(views) == 1
    assert views[0]['unacked_directive_count'] == 3
    assert views[0]['lane'] == 'example'


@pytest.mark.parametrize('count', [True, -1, '3', None])
def test_model_rejects_malformed_directive_count(count):
    assert 'unacked_directive_count' not in model.row_view(task(unacked_directive_count=count))
