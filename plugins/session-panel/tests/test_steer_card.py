"""Exercise the Desktop steering route through the real HTTP CP client."""
import http.server
import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_direct_aurora_asks import _load


@pytest.fixture
def steering(monkeypatch):
    state = {
        'card': {'id': 't_example', 'status': 'blocked', 'lane': 'example',
                 'owning_session_id': 'chat', 'holds': []},
        'asks': [], 'fail': None,
    }
    calls = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, data):
            raw = json.dumps(data).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            calls.append(('GET', self.path, None))
            if state['fail'] == self.path:
                return self.reply(503, {'detail': 'CP unavailable'})
            if self.path == '/v1/cards/t_example':
                return self.reply(200, {'card': state['card']})
            return self.reply(200, {'asks': state['asks']})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(('POST', self.path, body))
            if state['fail'] == self.path:
                return self.reply(409, {'detail': 'conflict'})
            if self.path.endswith('/resolve') or self.path.endswith('/clear'):
                state['card']['status'] = 'ready'
            self.reply(200, {'ok': True})

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('HERMES_AURORA_CP_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    api = _load('_sp_steer_api', 'dashboard/plugin_api.py')
    app = FastAPI()
    app.include_router(api.router, prefix='/api/plugins/session-panel')
    try:
        with TestClient(app) as client:
            yield client, calls, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def steer(client, **overrides):
    return client.post('/api/plugins/session-panel/steer-card', json={
        'card_id': 't_example', 'text': '  Use the smaller change.  ', **overrides})


def test_open_ask_resolution(steering):
    client, calls, state = steering
    state['asks'] = [
        {'id': 'ask_other', 'card_id': 't_other', 'state': 'open'},
        {'id': 'ask_closed', 'card_id': 't_example', 'state': 'answered'},
        {'id': 'ask_example', 'card_id': 't_example', 'state': 'open'},
    ]
    response = steer(client)
    assert response.status_code == 200
    assert response.json() == {'ok': True, 'mode': 'ask_resolved', 'card_id': 't_example',
                               'ask_id': 'ask_example', 'card_status': 'ready'}
    assert calls == [
        ('GET', '/v1/cards/t_example', None),
        ('GET', '/v1/sessions/chat/asks', None),
        ('POST', '/v1/asks/ask_example/resolve', {'choice_id': None, 'answer_text': 'Use the smaller change.',
                                               'choice_action': 'release', 'actor': 'human:desktop'}),
        ('GET', '/v1/cards/t_example', None),
    ]


def test_comment_and_unblock_only_active_human_holds(steering):
    client, calls, state = steering
    state['card']['holds'] = [
        {'id': 'h_human', 'clear_authority': 'human', 'state': 'active'},
        {'id': 'h_owner', 'clear_authority': 'owning_session', 'state': 'active'},
        {'id': 'h_cleared', 'clear_authority': 'human', 'state': 'cleared'},
    ]
    response = steer(client, actor='human:operator')
    assert response.status_code == 200
    assert response.json() == {'ok': True, 'mode': 'comment_steered', 'card_id': 't_example',
                               'ask_id': None, 'card_status': 'ready'}
    assert [c for c in calls if c[0] == 'POST'] == [
        ('POST', '/v1/cards/t_example/comments', {'author': 'human:operator', 'author_kind': 'human',
                                               'body': 'Use the smaller change.'}),
        ('POST', '/v1/holds/h_human/clear', {'actor': 'human:operator', 'note': 'Use the smaller change.'}),
    ]
    assert calls[-1] == ('GET', '/v1/cards/t_example', None)


@pytest.mark.parametrize('status', ['running', 'ready', 'done', 'blocked'])
def test_comment_does_not_release_unheld_card(steering, status):
    client, calls, state = steering
    state['card']['status'] = status
    assert steer(client).json()['card_status'] == status
    assert [c[1] for c in calls if c[0] == 'POST'] == ['/v1/cards/t_example/comments']


@pytest.mark.parametrize('field,value,code', [
    ('card_id', '', 422), ('text', '', 422), ('actor', None, 422),
    ('text', 123, 422), ('card_id', '  ', 400), ('text', '  ', 400), ('actor', ' ', 400),
    ('card_id', 'x' * 257, 422), ('text', 'x' * 16385, 422),
])
def test_validation_never_contacts_cp(steering, field, value, code):
    client, calls, _ = steering
    assert steer(client, **{field: value}).status_code == code
    assert calls == []


def test_cp_ask_failure_never_falls_back_to_release(steering):
    client, calls, state = steering
    state['fail'] = '/v1/sessions/chat/asks'
    assert steer(client).status_code == 502
    assert not [c for c in calls if c[0] == 'POST']


def test_resolve_conflict_is_not_reported_as_success(steering):
    client, calls, state = steering
    state['asks'] = [{'ask_id': 'a1', 'card_id': 't_example'}]
    state['fail'] = '/v1/asks/a1/resolve'
    assert steer(client).status_code == 409
    assert not any(c[1].endswith('/comments') for c in calls)


def test_ownerless_card_checks_lane_ask_feed(steering):
    client, calls, state = steering
    state['card']['owning_session_id'] = None
    state['asks'] = [{'id': 'a1', 'card_id': 't_example'}]
    assert steer(client).json()['mode'] == 'ask_resolved'
    assert calls[1][1] == '/v1/asks?limit=500&lane=example'


def test_ownerless_truncated_feed_fails_closed(steering):
    client, calls, state = steering
    state['card']['owning_session_id'] = None
    state['asks'] = [{'id': f'a{i}', 'card_id': 't_other'} for i in range(500)]
    assert steer(client).status_code == 409
    assert not [c for c in calls if c[0] == 'POST']


@pytest.mark.parametrize('owner', ['chat', None])
def test_synthetic_card_ask_uses_comment_and_human_hold_fallback(steering, owner):
    client, calls, state = steering
    state['card']['owning_session_id'] = owner
    state['card']['holds'] = [{'id': 'h1', 'clear_authority': 'human', 'state': 'active'}]
    state['asks'] = [{'ask_id': 'card:t_example', 'card_id': 't_example', 'state': 'open'}]
    response = steer(client)
    assert response.status_code == 200
    assert response.json()['mode'] == 'comment_steered'
    assert response.json()['ask_id'] is None
    assert response.json()['card_status'] == 'ready'
    assert [c[1] for c in calls if c[0] == 'POST'] == [
        '/v1/cards/t_example/comments', '/v1/holds/h1/clear']


def test_synthetic_ask_does_not_hide_real_ask_or_truncated_ownerless_feed(steering):
    client, calls, state = steering
    synthetic = {'ask_id': 'card:t_example', 'card_id': 't_example'}
    state['asks'] = [synthetic, {'ask_id': 'a1', 'card_id': 't_example'}]
    assert steer(client).json()['ask_id'] == 'a1'
    calls.clear()
    state['card']['owning_session_id'] = None
    state['asks'] = [synthetic] + [{'id': f'a{i}', 'card_id': 't_other'} for i in range(499)]
    assert steer(client).status_code == 409
    assert not [c for c in calls if c[0] == 'POST']
