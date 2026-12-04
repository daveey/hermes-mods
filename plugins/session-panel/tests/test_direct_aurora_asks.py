"""Direct Aurora Control Plane ask read/resolve tests for session-panel.

Proves that when HERMES_AURORA_PRIMARY=1:
- session-panel never imports plugins/user-steps;
- panel_reconcile / reconcile_sources are zero-LLM no-ops;
- active asks are read directly from Aurora CP (/v1/state/sessions/{id} and /v1/state);
- model.ask() / reduce_panel() emit needs_you rows with target='aurora' decide actions,
  lettered choices A/B/C, and card metadata preserving Release/Archive fallback buttons;
- GET /asks, POST /decide, POST /withdraw, and POST /decision-refresh operate with
  zero user-steps imports, zero LLM calls, and zero 404s.
"""
from __future__ import annotations

import collections
import http.server
import importlib.util
import json
import sys
import threading
import urllib.parse
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

PANEL_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    path = PANEL_ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeAuroraCP:
    """In-process stdlib HTTP server mocking Aurora Control Plane /v1/state/* routes."""

    def __init__(self, *, token: str = 'secret-aurora-token'):
        self.token = token
        self.requests_log: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self.cards: dict[str, dict] = {}
        self.fail_include_lineage_404 = False
        self.fail_asks_endpoint_404 = False
        self.fail_all_state_404 = False

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def _send(self, code: int, payload: dict):
                raw = json.dumps(payload).encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _check_auth(self) -> bool:
                if outer.token:
                    auth = self.headers.get('Authorization', '')
                    if auth != f'Bearer {outer.token}':
                        self._send(401, {'detail': 'Unauthorized'})
                        return False
                return True

            def do_GET(self):
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                outer.requests_log.append({
                    'method': 'GET',
                    'path': parsed.path,
                    'query': {k: v[0] for k, v in qs.items()},
                    'auth': self.headers.get('Authorization'),
                })
                if parsed.path == '/v1/state':
                    if outer.fail_all_state_404:
                        self._send(404, {'detail': 'Not found'})
                        return
                    self._send(200, {
                        'cursor': 42,
                        'sessions': list(outer.sessions.values()),
                        'open_cards': [],
                        'lanes': [],
                    })
                    return
                if parsed.path.startswith('/v1/state/sessions/'):
                    sid = urllib.parse.unquote(parsed.path[len('/v1/state/sessions/'):])
                    if qs.get('include_lineage') and outer.fail_include_lineage_404:
                        self._send(404, {'detail': 'include_lineage unsupported'})
                        return
                    entry = outer.sessions.get(sid)
                    if entry is None:
                        self._send(404, {'detail': f'Session {sid} not found'})
                        return
                    self._send(200, entry)
                    return
                if parsed.path.startswith('/v1/sessions/') and parsed.path.endswith('/asks'):
                    sid = urllib.parse.unquote(parsed.path[len('/v1/sessions/'):-len('/asks')])
                    if outer.fail_asks_endpoint_404:
                        self._send(404, {'detail': 'Not found'})
                        return
                    entry = outer.sessions.get(sid)
                    if entry is None:
                        self._send(404, {'detail': f'Session {sid} not found'})
                        return
                    self._send(200, {'asks': entry.get('asks', []), 'cards': entry.get('cards', [])})
                    return
                if parsed.path.startswith('/v1/cards/'):
                    cid = urllib.parse.unquote(parsed.path[len('/v1/cards/'):])
                    card_entry = outer.cards.get(cid)
                    if card_entry is None:
                        self._send(404, {'detail': f'Card {cid} not found'})
                        return
                    self._send(200, card_entry)
                    return
                self._send(404, {'detail': f'Unknown path {parsed.path}'})

            def do_POST(self):
                if not self._check_auth():
                    return
                length = int(self.headers.get('Content-Length') or '0')
                body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
                outer.requests_log.append({
                    'method': 'POST',
                    'path': self.path,
                    'body': body,
                    'auth': self.headers.get('Authorization'),
                })
                if self.path == '/v1/state/actions':
                    action = body.get('action')
                    sid = body.get('session_id')
                    ask_id = body.get('ask_id')
                    card_id = body.get('card_id')
                    if action == 'answer':
                        if ask_id and str(ask_id).startswith('card:'):
                            self._send(404, {'detail': f'Ask {ask_id} not found'})
                            return
                        if sid and sid in outer.sessions:
                            entry = outer.sessions[sid]
                            entry['asks'] = [
                                a for a in entry.get('asks', [])
                                if not ((ask_id and a.get('id') == ask_id) or (card_id and a.get('card_id') == card_id))
                            ]
                            for card in entry.get('cards', []):
                                if card_id and card.get('id') == card_id:
                                    card['status'] = 'ready'
                                    card['red'] = False
                        self._send(200, {'ok': True, 'action': 'answer', 'session': outer.sessions.get(sid)})
                        return
                    if action == 'withdraw':
                        if sid and sid in outer.sessions:
                            entry = outer.sessions[sid]
                            entry['asks'] = [a for a in entry.get('asks', []) if a.get('id') != ask_id]
                        self._send(200, {'ok': True, 'action': 'withdraw', 'session': outer.sessions.get(sid)})
                        return
                    if action in ('release', 'retry', 'archive'):
                        if sid and sid in outer.sessions:
                            entry = outer.sessions[sid]
                            entry['asks'] = [a for a in entry.get('asks', []) if not (card_id and a.get('card_id') == card_id)]
                            for card in entry.get('cards', []):
                                if card_id and card.get('id') == card_id:
                                    card['status'] = 'archived' if action == 'archive' else 'ready'
                                    card['red'] = False
                        self._send(200, {'ok': True, 'action': action, 'session': outer.sessions.get(sid)})
                        return
                    self._send(400, {'detail': f'Unsupported action {action}'})
                    return
                self._send(404, {'detail': f'Unknown path {self.path}'})

        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_port}'
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def fake_cp(monkeypatch, tmp_path):
    cp = FakeAuroraCP()
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', cp.url)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_TOKEN', cp.token)
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', cp.token)
    monkeypatch.setenv('HERMES_CP_API_TOKEN', cp.token)
    try:
        yield cp
    finally:
        cp.close()


def _sample_session_state(sid: str = 'local-sess-1') -> dict:
    return {
        'identity': {'id': sid, 'profile_name': 'default', 'title': 'Deploy PR'},
        'header': {'status': 'needs_you', 'colour': 'red', 'counts': {'needs_you': 2}},
        'cards': [
            {
                'id': 't_deadbeef01',
                'title': 'Approve prod rollout',
                'lane': 'babybear',
                'status': 'blocked',
                'block_kind': 'human',
                'blocking_question': 'Ship release v2 to production?',
                'blocking_choices': [
                    {'id': 'ship', 'label': 'Ship now', 'effect': 'approve', 'action': 'release'},
                    {'id': 'hold', 'label': 'Archive card', 'effect': 'decline', 'action': 'archive'},
                ],
                'owning_session_id': sid,
                'red': True,
            }
        ],
        'asks': [
            {
                'id': 'ask_chat_01',
                'session_id': sid,
                'card_id': None,
                'question': 'Which region should we target?\nOptions:\nA) us-west-2 (Recommended)\nB) us-east-1',
                'choices': [
                    {'id': 'opt_a', 'label': 'us-west-2', 'effect': 'answer'},
                    {'id': 'opt_b', 'label': 'us-east-1', 'effect': 'answer'},
                ],
                'state': 'open',
                'available_actions': ['answer', 'withdraw'],
            },
            {
                'id': 'card:t_deadbeef01',
                'session_id': sid,
                'card_id': 't_deadbeef01',
                'question': 'Ship release v2 to production?',
                'choices': [
                    {'id': 'ship', 'label': 'Ship now', 'effect': 'approve', 'action': 'release'},
                    {'id': 'hold', 'label': 'Archive card', 'effect': 'decline', 'action': 'archive'},
                ],
                'state': 'open',
                'available_actions': ['answer', 'release', 'archive'],
            },
        ],
    }


def _make_reader(api, home: Path):
    """Build a CoreReaders instance usable in both no-core CI and real-core runs."""
    r = api.CoreReaders.__new__(api.CoreReaders)
    r.ksc = None
    r._local = threading.local()
    r._boards = []
    r._boards_at = 0.0
    r._boards_lock = threading.Lock()
    r._aurora_sessions_lock = threading.Lock()
    r._aurora_sessions_cache = collections.OrderedDict()
    r.home_context = None
    r.installation = None
    r._unavailable_lock = threading.Lock()
    r._unavailable_hits = set()
    r._describe_memo = api._DescribeMemo()
    r._state_db = Path(home) / 'state.db'
    return r


def test_aurora_primary_never_imports_user_steps_and_reconcile_is_noop(fake_cp, tmp_path):
    api = _load('_sp_direct_api_1', 'dashboard/plugin_api.py')
    # Ensure no cached user-steps module exists before check.
    for key in [k for k in sys.modules if 'user_steps' in k or 'user-steps' in k]:
        sys.modules.pop(key, None)

    assert not hasattr(api.CoreReaders, '_user_step_api')
    assert not hasattr(api, 'panel_reconcile')
    assert not hasattr(api.CoreReaders, 'panel_reconcile')

    readers = _make_reader(api, tmp_path)
    assert readers._use_direct_aurora_asks() is True
    assert readers.reconcile_sources(['local-sess-1']) == set()
    assert readers.reconcile_unreached == []
    assert readers.panel_files_stamp() is None
    assert readers.decision_store_stamp() is None
    assert not any('user_steps' in k or 'user-steps' in k for k in sys.modules)
    assert fake_cp.requests_log == []


def test_named_profile_inherits_parent_aurora_env_file(monkeypatch, tmp_path):
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    monkeypatch.delenv('HERMES_AURORA_CP_URL', raising=False)
    monkeypatch.delenv('HERMES_CONTROL_PLANE_URL', raising=False)
    monkeypatch.delenv('HERMES_CONTROL_PLANE_TOKEN', raising=False)
    monkeypatch.delenv('HERMES_AURORA_CP_TOKEN', raising=False)
    monkeypatch.delenv('HERMES_CP_API_TOKEN', raising=False)
    (tmp_path / 'aurora-cp.env').write_text(
        'HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://198.51.100.10:8780\nHERMES_CONTROL_PLANE_TOKEN=parent-tok\n',
        encoding='utf-8',
    )
    profile_home = tmp_path / 'profiles' / 'work'
    profile_home.mkdir(parents=True)

    aa = _load('_sp_direct_aa_profile_env', 'aurora_asks.py')
    assert aa.is_aurora_primary(home=profile_home) is True
    assert aa.control_plane_url(home=profile_home) == 'http://198.51.100.10:8780'
    assert aa.control_plane_token(home=profile_home) == 'parent-tok'


def test_direct_aurora_asks_read_and_reduce_model(fake_cp, tmp_path):
    sid = 'local-sess-1'
    fake_cp.sessions[sid] = _sample_session_state(sid)

    api = _load('_sp_direct_api_2', 'dashboard/plugin_api.py')
    model = _load('_sp_direct_model_2', 'model.py')

    readers = _make_reader(api, tmp_path)
    # Works even with NO state.db and NO actions.sqlite3 on disk!
    inputs = readers.decision_inputs(sid, [sid])
    assert len(inputs['requests']) == 2
    assert all(r['target'] == 'aurora' for r in inputs['requests'])

    # Verify HTTP call hit /v1/state/sessions/{sid}?include_lineage=true with Bearer token.
    assert any(
        entry['method'] == 'GET'
        and entry['path'] == f'/v1/state/sessions/{sid}'
        and entry['query'].get('include_lineage') == 'true'
        and entry['auth'] == f'Bearer {fake_cp.token}'
        for entry in fake_cp.requests_log
    )

    # Batch decision_inputs_many hits /v1/state once.
    many = readers.decision_inputs_many({sid: [sid]})
    assert len(many[sid]['requests']) == 2
    assert any(entry['method'] == 'GET' and entry['path'] == '/v1/state' for entry in fake_cp.requests_log)

    # Reduce into Desktop panel model: both asks render in needs_you with target='aurora'
    # and lettered options A/B; card-backed ask preserves source='card' and deduplicates with task row.
    bundle = {
        'session': sid,
        'lineage': [sid],
        'profile': 'default',
        'gateway': 'hermes-hub',
        'tasks': [
            {
                'id': 't_deadbeef01',
                'source': 'aurora',
                'title': 'Approve prod rollout',
                'board': 'babybear',
                'status': 'blocked',
                'block_kind': 'human',
                'red': True,
                'owning_session_id': sid,
                'blocking_question': 'Ship release v2 to production?',
                'blocking_choices': [
                    {'id': 'ship', 'label': 'Ship now', 'effect': 'approve', 'action': 'release'},
                    {'id': 'hold', 'label': 'Archive card', 'effect': 'decline', 'action': 'archive'},
                ],
            }
        ],
        'requests': inputs['requests'],
    }
    reduced = model.reduce_panel(bundle, now=1_700_000_000.0)
    needs_you = reduced['sections']['needs_you']
    assert len(needs_you) == 2

    card_row = next(r for r in needs_you if r['source'] == 'card')
    assert card_row['id'] == 't_deadbeef01'
    assert [o['letter'] for o in card_row['options']] == ['A', 'B']
    assert [o['choice_id'] for o in card_row['options']] == ['ship', 'hold']
    assert card_row['options'][0]['choice_action'] == 'release'
    card_decide = next(a for a in card_row['actions'] if a['kind'] == 'decide')
    assert card_decide['target'] == 'aurora'
    assert card_decide['card_id'] == 't_deadbeef01'
    assert card_decide['ask_id'] is None
    assert card_decide['session_id'] == sid
    assert len(card_decide['choices']) == 2

    chat_row = next(r for r in needs_you if r['source'] == 'question')
    assert chat_row['id'] == 'ask_chat_01'
    assert [o['letter'] for o in chat_row['options']] == ['A', 'B']
    assert [o['choice_id'] for o in chat_row['options']] == ['opt_a', 'opt_b']
    chat_decide = next(a for a in chat_row['actions'] if a['kind'] == 'decide')
    assert chat_decide['target'] == 'aurora'
    assert chat_decide['ask_id'] == 'ask_chat_01'
    assert chat_decide['card_id'] is None
    assert chat_decide['session_id'] == sid
    assert any(a['kind'] == 'withdraw' and a['target'] == 'aurora' and a['ask_id'] == 'ask_chat_01' for a in chat_row['actions'])


def test_http_routes_asks_decide_withdraw_and_fallbacks(fake_cp, tmp_path):
    sid = 'local-sess-http'
    fake_cp.sessions[sid] = _sample_session_state(sid)

    api = _load('_sp_direct_api_http', 'dashboard/plugin_api.py')
    app = FastAPI()
    app.include_router(api.router, prefix='/api/plugins/session-panel')

    with TestClient(app) as client:
        # 1. GET /asks -> primary /v1/state/sessions/{sid}?include_lineage=true
        r = client.get(f'/api/plugins/session-panel/asks?session={sid}')
        assert r.status_code == 200
        body = r.json()
        assert body['ok'] is True
        assert body['session_id'] == sid
        assert len(body['asks']) == 2
        assert body['counts']['needs_you'] == 2

        # 2. Fallback to /v1/sessions/{sid}/asks when include_lineage returns 404
        fake_cp.fail_include_lineage_404 = True
        r2 = client.get(f'/api/plugins/session-panel/asks?session={sid}')
        assert r2.status_code == 200
        assert len(r2.json()['asks']) == 2
        assert any(e['path'] == f'/v1/sessions/{sid}/asks' for e in fake_cp.requests_log)

        # 3. Fallback to /v1/state/sessions/{sid} (without query) when /asks returns 404
        fake_cp.fail_asks_endpoint_404 = True
        r3 = client.get(f'/api/plugins/session-panel/asks?session={sid}')
        assert r3.status_code == 200
        assert len(r3.json()['asks']) == 2
        fake_cp.fail_include_lineage_404 = False
        fake_cp.fail_asks_endpoint_404 = False

        # 4. Absent session returns clean empty asks (no 404 in Desktop UI)
        r_missing = client.get('/api/plugins/session-panel/asks?session=nonexistent-session')
        assert r_missing.status_code == 200
        assert r_missing.json() == {
            'ok': True,
            'session_id': 'nonexistent-session',
            'asks': [],
            'counts': {'needs_you': 0},
        }

        # 5. POST /decide for a chat ask -> Aurora CP POST /v1/state/actions
        dec = client.post('/api/plugins/session-panel/decide', json={
            'session': sid,
            'askId': 'ask_chat_01',
            'choiceId': 'opt_a',
            'answerText': 'us-west-2',
            'idempotencyKey': 'idem-1',
        })
        assert dec.status_code == 200
        dec_body = dec.json()
        assert dec_body['ok'] is True
        assert dec_body['state'] == 'delivered'
        assert dec_body['ask_id'] == 'ask_chat_01'
        assert dec_body['session'] == sid

        post_call = [e for e in fake_cp.requests_log if e['method'] == 'POST' and e['path'] == '/v1/state/actions'][-1]
        assert post_call['body'] == {
            'action': 'answer',
            'session_id': sid,
            'ask_id': 'ask_chat_01',
            'card_id': None,
            'choice_id': 'opt_a',
            'choice_action': None,
            'answer_text': 'us-west-2',
            'idempotency_key': 'idem-1',
            'actor': 'human:desktop',
        }

        # 6. POST /decide for synthesized card ask ('card:t_deadbeef01') -> normalizes ask_id=None, card_id='t_deadbeef01'
        dec_card = client.post('/api/plugins/session-panel/decide', json={
            'session': sid,
            'askId': 'card:t_deadbeef01',
            'cardId': 't_deadbeef01',
            'choiceId': 'ship',
            'choiceAction': 'release',
            'answerText': 'Ship now',
            'idempotencyKey': 'idem-2',
        })
        assert dec_card.status_code == 200
        dec_card_body = dec_card.json()
        assert dec_card_body['ok'] is True
        assert dec_card_body['state'] == 'delivered'
        assert dec_card_body['ask_id'] is None
        assert dec_card_body['card_id'] == 't_deadbeef01'

        post_card = [e for e in fake_cp.requests_log if e['method'] == 'POST' and e['path'] == '/v1/state/actions'][-1]
        assert post_card['body']['ask_id'] is None
        assert post_card['body']['card_id'] == 't_deadbeef01'
        assert post_card['body']['choice_action'] == 'release'

        # 7. POST /withdraw -> Aurora CP POST /v1/state/actions with action='withdraw'
        wd = client.post('/api/plugins/session-panel/withdraw', json={
            'session': sid,
            'askId': 'ask_chat_99',
        })
        assert wd.status_code == 200
        assert wd.json()['ok'] is True
        assert wd.json()['state'] == 'withdrawn'
        post_wd = [e for e in fake_cp.requests_log if e['method'] == 'POST' and e['path'] == '/v1/state/actions'][-1]
        assert post_wd['body'] == {
            'action': 'withdraw',
            'session_id': sid,
            'ask_id': 'ask_chat_99',
            'actor': 'human:desktop',
        }

        # 8. POST /card-action -> Aurora CP POST /v1/state/actions with release/archive and human:desktop
        ca = client.post('/api/plugins/session-panel/card-action', json={
            'session': sid,
            'cardId': 't_deadbeef01',
            'action': 'release',
            'note': 'Unblock now',
        })
        assert ca.status_code == 200
        assert ca.json()['ok'] is True
        assert ca.json()['action'] == 'release'
        post_ca = [e for e in fake_cp.requests_log if e['method'] == 'POST' and e['path'] == '/v1/state/actions'][-1]
        assert post_ca['body'] == {
            'action': 'release',
            'card_id': 't_deadbeef01',
            'session_id': sid,
            'answer_text': 'Unblock now',
            'actor': 'human:desktop',
        }

        # 9. Validation errors return 400
        assert client.post('/api/plugins/session-panel/decide', json={'session': sid}).status_code == 400
        assert client.post('/api/plugins/session-panel/withdraw', json={'session': sid}).status_code == 400
        assert client.post('/api/plugins/session-panel/card-action', json={'session': sid, 'action': 'release'}).status_code == 400
        assert client.post('/api/plugins/session-panel/card-action', json={'cardId': 't_1', 'action': 'bogus'}).status_code == 400


def test_card_action_undefer_calls_bulk_undefer_and_falls_back_to_release_on_404():
    aa = _load('_sp_direct_aa_undefer', 'aurora_asks.py')
    client = aa.AuroraAsksClient(base_url='http://fake.test', api_token='tok')
    calls = []

    def ok_bulk(method, path, *, body=None):
        calls.append((method, path, body))
        return {'ok': True, 'undeferred': ['t_def1']}

    client._request = ok_bulk
    res = client.card_action(card_id='t_def1', action='undefer', session_id='s1', note='Resume now')
    assert res == {'ok': True, 'undeferred': ['t_def1']}
    assert calls == [(
        'POST',
        '/v1/cards/bulk-undefer',
        {'card_ids': ['t_def1'], 'actor': 'human:desktop', 'session_id': 's1', 'note': 'Resume now'},
    )]

    calls.clear()

    def fallback_404(method, path, *, body=None):
        calls.append((method, path, body))
        if path == '/v1/cards/bulk-undefer':
            raise aa.AuroraAsksError(404, 'not found')
        return {'ok': True, 'action': 'release'}

    client._request = fallback_404
    res2 = client.card_action(card_id='t_def2', action='undefer', session_id='s1')
    assert res2 == {'ok': True, 'action': 'release'}
    assert calls[0][1] == '/v1/cards/bulk-undefer'
    assert calls[1] == (
        'POST',
        '/v1/state/actions',
        {'action': 'release', 'card_id': 't_def2', 'actor': 'human:desktop', 'session_id': 's1'},
    )


def test_card_action_dismiss_outcome_patches_card_and_refreshes_session():
    aa = _load('_sp_direct_aa_dismiss', 'aurora_asks.py')
    client = aa.AuroraAsksClient(base_url='http://fake.test', api_token='tok')
    calls = []

    def fake_req(method, path, *, body=None):
        calls.append((method, path, body))
        return {'ok': True}

    client._request = fake_req
    res = client.card_action(card_id='t_rev1', action='dismiss_outcome', session_id='s1')
    assert res == {'ok': True}
    assert calls == [
        (
            'PATCH',
            '/v1/cards/t_rev1',
            {
                'metadata': {
                    'completion_outcome_resolved': True,
                    'completion_outcome_resolved_by': 'human:desktop',
                },
                'actor': 'human:desktop',
            },
        ),
        ('POST', '/v1/sessions/s1/refresh-outcome', {}),
    ]


def test_to_panel_request_surfaces_cb_digest_even_with_whitespace_hr_scope():
    aa = _load('_sp_direct_aa_digest', 'aurora_asks.py')
    req = aa.to_panel_request(
        {'id': 'ask_cb', 'card_id': 't_cb', 'session_id': 's1', 'question': 'CB tripped', 'choices': []},
        card={
            'id': 't_cb',
            'title': 'Fix CI',
            'metadata': {
                'human_request': {'scope': '   '},
                'circuit_breaker': {'digest': ['Runs 6/6 — worker-a3 released (5m)', 'Latest note: moved runner']},
            },
        },
    )
    assert 'Runs 6/6' in req['scope']['markdown']
    assert 'Latest note: moved runner' in req['scope']['markdown']


def test_decision_refresh_uses_local_on_decision_without_user_steps(fake_cp, tmp_path, monkeypatch):
    api = _load('_sp_direct_api_refresh', 'dashboard/plugin_api.py')
    assert not hasattr(api.CoreReaders, '_user_step_api')
    stub_reader = _make_reader(api, tmp_path)
    monkeypatch.setattr(api, 'CoreReaders', lambda: stub_reader)

    # Provide a minimal fake PROCESS_FEED so /decision-refresh runs through local _on_decision.
    class FakeFeed:
        full_every_s = 60.0
        stopped = threading.Event()
        _facts_mode = False

        @staticmethod
        def clock():
            return 100.0

        @staticmethod
        def _bundle_fresh(session, now):
            return True

        @staticmethod
        def refresh_decision(session, readers=None):
            return {
                'epoch': 'ep-1',
                'rev': 7,
                'bundle': {'session': session, 'computed_at': 100.0, 'model': {'header': {}, 'sections': {}}},
            }

        @staticmethod
        def decision_projection(bundle):
            return dict(bundle)

    feed_mod = type(sys)('_session_panel_feed_core')
    feed_mod.PROCESS_FEED = FakeFeed()
    monkeypatch.setitem(sys.modules, api._FEED_KEY, feed_mod)

    app = FastAPI()
    app.include_router(api.router, prefix='/api/plugins/session-panel')
    with TestClient(app) as client:
        resp = client.post('/api/plugins/session-panel/decision-refresh', json={'session': 'local-sess-1'})
        assert resp.status_code == 200
        data = resp.json()
        assert data['rev'] == 7
        assert data['bundle']['session'] == 'local-sess-1'


def test_structural_v1_ask_projects_with_zero_regex_parsing(monkeypatch):
    aa = _load('_sp_direct_aa_v1', 'aurora_asks.py')
    brief = _load('_sp_direct_brief_v1', 'brief.py')
    model_mod = _load('_sp_direct_model_v1', 'model.py')
    monkeypatch.setattr(model_mod, '_brief', brief)

    # Poison every regex-based legacy parser function to prove structural v1 calls ZERO regex parsers!
    for legacy_fn in ('parse_brief', 'sections', 'options', 'synthesize_situation', 'extract_questions', '_why_parts'):
        monkeypatch.setattr(brief, legacy_fn, lambda *a, _fn=legacy_fn, **kw: pytest.fail(f'unexpected regex call {_fn}'))

    raw_ask = {
        'id': 'ask_struct_01',
        'session_id': 'sess-struct',
        'card_id': 't_struct01',
        'ask_kind': 'decision',
        'title': 'Decide how to finish testing the Mac app fix (PR 1697)',
        'situation': 'The Mac app idle-screen fix is merged; 3 of 4 checks passed and the last check needs a restart.',
        'tried': 'Attached to the test app (exited) and checked read-only state without restarting.',
        'why_human': 'Allow a Desktop restart, or accept 3 of 4 checks.',
        'if_skipped': 'Card stays blocked in Needs you.',
        'recommended_choice_id': 'ship',
        'unblock_effect': 'Runs one supervised test run with debugging.',
        'archive_effect': 'Closes the card at 3 of 4 checks.',
        'context': {'pr_url': 'https://github.com/Softmax-Universe/daveey-hermes/pull/1697', 'reason': 'Covers the exact idle bug.'},
        'choices': [
            {
                'id': 'ship',
                'label': 'Ship fix',
                'value': 'ship',
                'consequence': 'Merges PR and rolls out (~$2, reversible)',
                'cost_estimate': '~$2',
                'recommended': True,
                'choice_action': 'release',
            },
            {
                'id': 'drop',
                'label': 'Accept 3 of 4 checks',
                'value': 'drop',
                'consequence': 'Closes card with documented gap (no cost)',
                'cost_estimate': '$0',
                'recommended': False,
                'choice_action': 'archive',
            },
        ],
    }

    req = aa.to_panel_request(raw_ask, session_id='sess-struct')
    assert req['ask_kind'] == 'decision'
    assert req['situation'].startswith('The Mac app idle-screen fix')
    assert req['recommended_choice_id'] == 'ship'
    assert req['unblock_effect'] == 'Runs one supervised test run with debugging.'
    assert req['archive_effect'] == 'Closes the card at 3 of 4 checks.'
    assert req['choices'][0]['choice_action'] == 'release'
    assert req['choices'][0]['cost_estimate'] == '~$2'

    row = model_mod.ask({'id': 't_struct01', 'title': raw_ask['title'], 'status': 'blocked'}, req)
    assert row['title'] == 'Decide how to finish testing the Mac app fix (PR 1697)'
    assert row['situation'] == raw_ask['situation']
    assert row['only_you'] == 'Only you can: Allow a Desktop restart, or accept 3 of 4 checks.'
    assert row['tried'] == raw_ask['tried']
    assert row['if_skipped'] == 'Card stays blocked in Needs you.'
    assert row['unblock_effect'] == 'Runs one supervised test run with debugging.'
    assert row['archive_effect'] == 'Closes the card at 3 of 4 checks.'
    assert row['recommend_letter'] == 'A'
    assert row['reason'] == 'Covers the exact idle bug.'
    assert len(row['options']) == 2
    assert row['options'][0]['letter'] == 'A'
    assert row['options'][0]['name'] == 'Ship fix'
    assert row['options'][0]['recommended'] is True
    assert row['options'][0]['choice_id'] == 'ship'
    assert row['options'][0]['choice_action'] == 'release'
    assert row['options'][0]['cost_estimate'] == '~$2'
    assert row['options'][1]['choice_action'] == 'archive'
    assert row['options'][1]['detail'] == 'Closes card with documented gap (no cost) ($0)'


def test_aurora_kanban_missing_is_primary_never_raises_attribute_error(fake_cp, tmp_path, monkeypatch):
    import types

    api = _load('_sp_direct_api_ak_guard', 'dashboard/plugin_api.py')
    kh_mod = _load('_sp_direct_kh_ak_guard', 'dashboard/keyed_hints.py')

    # Simulate upstream hermes_cli.aurora_kanban module WITHOUT `is_primary` or `is_enabled`.
    stub_ak = types.ModuleType('hermes_cli.aurora_kanban')
    parent = sys.modules.get('hermes_cli') or types.ModuleType('hermes_cli')
    monkeypatch.setitem(sys.modules, 'hermes_cli', parent)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_kanban', stub_ak)
    monkeypatch.setattr(parent, 'aurora_kanban', stub_ak, raising=False)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')

    reader = _make_reader(api, tmp_path)
    assert reader._aurora_primary() is True
    assert reader._aurora_kanban_active() is True
    assert reader.boards() == []
    monkeypatch.setattr(reader, '_aurora_cp_session_tasks', lambda ids, st: [{'id': 't_cp_1', 'status': 'ready'}])
    assert reader._session_tasks(['sess-1'], ('ready',)) == [{'id': 't_cp_1', 'status': 'ready'}]

    # Exercise unmocked _aurora_cp_card_detail against FakeAuroraCP (/v1/cards/<id>) for both 200+deps and 404.
    fake_cp.cards['t_cp_1'] = {
        'card': {
            'id': 't_cp_1',
            'title': 'Hydrated Aurora card',
            'lane': 'babybear',
            'status': 'blocked',
            'dependencies': [{'id': 't_parent_1'}, 't_parent_2'],
        },
        'runs': [{'id': 'run_1', 'status': 'completed'}],
        'comments': [{'id': 'c_1', 'body': 'note'}],
        'events': [{'id': 'ev_1', 'kind': 'blocked'}],
    }
    res_200 = reader._card('t_cp_1', 'default')
    assert res_200 is not None
    assert res_200['board'] == 'babybear'
    detail = res_200['detail']
    assert detail['source'] == 'aurora'
    assert detail['task']['id'] == 't_cp_1'
    assert detail['task']['board'] == 'babybear'
    assert detail['runs'] == [{'id': 'run_1', 'status': 'completed'}]
    assert detail['comments'] == [{'id': 'c_1', 'body': 'note'}]
    assert detail['events'] == [{'id': 'ev_1', 'kind': 'blocked'}]
    assert detail['parents'] == [{'id': 't_parent_1'}, {'id': 't_parent_2'}]
    assert detail['links'] == {'parents': ['t_parent_1', 't_parent_2'], 'children': []}

    # 404 from /v1/cards/<id> must return None cleanly instead of raising HTTPError under HERMES_AURORA_PRIMARY=1.
    assert reader._card('t_nonexistent_404', 'default') is None

    # High-comment cards are bounded to the newest MAX_CARD_COMMENTS entries so feed bundles stay compact.
    fake_cp.cards['t_cp_chatty'] = {
        'card': {'id': 't_cp_chatty', 'title': 'Chatty card', 'lane': 'babybear', 'status': 'ready'},
        'runs': [],
        'comments': [{'id': f'c_{i}', 'body': f'note {i}'} for i in range(50)],
        'events': [],
    }
    res_chatty = reader._card('t_cp_chatty', 'default')
    assert res_chatty is not None
    assert [c['id'] for c in res_chatty['detail']['comments']] == [f'c_{i}' for i in range(40, 50)]

    kh = kh_mod.KeyedHints.__new__(kh_mod.KeyedHints)
    assert kh.sessions({}, 'default') == set()


def test_synthetic_kanban_owner_skip_and_negative_404_cache(fake_cp):
    aa = _load('_sp_direct_aa_negcache', 'aurora_asks.py')
    aa.invalidate_missing_session_cache()
    client = aa.AuroraAsksClient()
    fake_cp.requests_log.clear()

    # 1. Synthetic kanban_owner_* sessions fire ZERO HTTP requests (except kanban_owner_needs_you).
    for synth in ('kanban_owner_hermes_hub', 'kanban_owner_hub_gw_worker_1', 'kanban_owner_bb_device', 'kanban_owner_cron_daily'):
        assert client.get_session_asks(synth)['asks'] == []
    assert fake_cp.requests_log == []

    # 2. Missing regular session fires ONLY 1 GET (short-circuits on session-not-found 404 instead of 3 sequential GETs)
    #    and subsequent polls within TTL fire ZERO GETs!
    assert client.get_session_asks('unmigrated-sqlite-sess-1')['asks'] == []
    assert len(fake_cp.requests_log) == 1
    assert fake_cp.requests_log[0]['path'] == '/v1/state/sessions/unmigrated-sqlite-sess-1'

    for _ in range(5):
        assert client.get_session_asks('unmigrated-sqlite-sess-1')['asks'] == []
    assert len(fake_cp.requests_log) == 1

    # 3. Write invalidates the negative cache so newly created asks on that session become visible immediately.
    fake_cp.sessions['unmigrated-sqlite-sess-1'] = _sample_session_state('unmigrated-sqlite-sess-1')
    client.card_action(card_id='t_deadbeef01', action='release', session_id='unmigrated-sqlite-sess-1')
    res_after = client.get_session_asks('unmigrated-sqlite-sess-1')
    assert res_after['session_state'] is not None


def test_stale_row_human_request_never_clobbers_aurora_request_and_synthesizes_v1_choices(fake_cp, tmp_path):
    """Regression for t_e626558375bc461e:
    1) Stale row.human_request never clobbers Aurora CP request fields (question, situation, tried, why_human, unblock/archive effects).
    2) Missing request.title surfaces request.question prominently (never buried behind internal card title).
    3) Aurora card asks with choices=[] synthesize clean v1 A/B tiles (__aurora_release__ / __aurora_archive__)
       whose submission strips synthetic IDs into clean choice_action='release'|'archive' on Aurora CP.
    """
    aa = _load('_sp_direct_aa_clobber', 'aurora_asks.py')
    model_mod = _load('_sp_direct_model_clobber', 'model.py')
    api = _load('_sp_direct_api_clobber', 'dashboard/plugin_api.py')

    sid = 'local-sess-qa'
    card_id = 't_e626558375bc461e'
    stale_row = {
        'id': card_id,
        'source': 'aurora',
        'title': 'Finish Aurora QA and Desktop verification',
        'status': 'blocked',
        'block_kind': 'human',
        'owning_session_id': sid,
        'human_request': {
            'action': 'Finish Aurora QA and Desktop verification',
            'scope': 'Native read-only probe lacked screen permission on earlier run.',
        },
    }
    raw_ask = {
        'id': 'ask_qa_01',
        'session_id': sid,
        'card_id': card_id,
        'title': None,
        'ask_kind': 'physical_step',
        'question': 'Provide connected native Desktop access on MacBook so QA can verify live UI.',
        'situation': '12 of 13 Aurora QA checks passed; only live Desktop verification remains.',
        'tried': 'Verified API and headless JSDOM suites; Mac screen was locked.',
        'why_human': 'Unlock MacBook or confirm native Desktop window is open.',
        'unblock_effect': 'Runs final native Desktop check and closes QA card.',
        'archive_effect': 'Accepts 12/13 checks and archives QA card.',
        'choices': [],
        'state': 'open',
    }
    req = aa.to_panel_request(raw_ask, session_id=sid, card=stale_row)
    row = model_mod.ask(stale_row, req)

    # Bug #1 + #2: Concise request.question promoted to title (since ask.title was None), situation & why_human preserved!
    assert row['title'] == 'Provide connected native Desktop access on MacBook so QA can verify live UI.'
    assert row['situation'] == '12 of 13 Aurora QA checks passed; only live Desktop verification remains.'
    assert row['only_you'] == 'Only you can: Unlock MacBook or confirm native Desktop window is open.'
    assert row['tried'] == 'Verified API and headless JSDOM suites; Mac screen was locked.'
    assert any('Card: Finish Aurora QA and Desktop verification' in d for d in row['details'])
    assert any('Native read-only probe lacked screen permission' in d for d in row['details'])

    # Long request.question (>100 chars) keeps card title crisp and prepends question into situation so it is never lost!
    long_question = (
        'Provide connected native Desktop access on David MacBook Pro and ensure the Hermes Desktop window '
        'is unlocked on the active Space so the QA runner can capture the live Session Status Panel.'
    )
    req_long = aa.to_panel_request({**raw_ask, 'question': long_question}, session_id=sid, card=stale_row)
    row_long = model_mod.ask(stale_row, req_long)
    assert row_long['title'] == 'Finish Aurora QA and Desktop verification'
    assert long_question in row_long['situation']
    assert '12 of 13 Aurora QA checks passed' in row_long['situation']

    # Bug #3: Empty choices synthesize structured v1 A/B options with __aurora_release__ / __aurora_archive__
    assert len(row['options']) == 2
    opt_a, opt_b = row['options']
    assert opt_a == {
        'letter': 'A',
        'name': 'Done · Continue card',
        'detail': 'Runs final native Desktop check and closes QA card.',
        'consequence': 'Runs final native Desktop check and closes QA card.',
        'recommended': True,
        'reason': '',
        'choice_id': '__aurora_release__',
        'choice_action': 'release',
    }
    assert opt_b == {
        'letter': 'B',
        'name': 'Skip · Archive card',
        'detail': 'Accepts 12/13 checks and archives QA card.',
        'consequence': 'Accepts 12/13 checks and archives QA card.',
        'recommended': False,
        'reason': '',
        'choice_id': '__aurora_archive__',
        'choice_action': 'archive',
    }
    assert row['recommend_letter'] == 'A'

    # Verify /decide normalizes __aurora_release__ and __aurora_archive__ to choice_id=None + clean choice_action
    fake_cp.sessions[sid] = {'identity': {'id': sid}, 'asks': [raw_ask], 'cards': [dict(stale_row, red=True)]}
    app = FastAPI()
    app.include_router(api.router, prefix='/api/plugins/session-panel')
    with TestClient(app) as http_client:
        resp_rel = http_client.post('/api/plugins/session-panel/decide', json={
            'session': sid,
            'askId': 'ask_qa_01',
            'cardId': card_id,
            'choiceId': '__aurora_release__',
            'choiceAction': 'release',
            'answerText': 'Done · Continue card',
            'idempotencyKey': 'idem-synth-rel',
        })
        assert resp_rel.status_code == 200
        post_rel = [e for e in fake_cp.requests_log if e['method'] == 'POST' and e['path'] == '/v1/state/actions'][-1]
        assert post_rel['body']['choice_id'] is None
        assert post_rel['body']['choice_action'] == 'release'
        assert post_rel['body']['answer_text'] == 'Done · Continue card'

        resp_arch = http_client.post('/api/plugins/session-panel/decide', json={
            'session': sid,
            'askId': 'ask_qa_01',
            'cardId': card_id,
            'choiceId': '__aurora_archive__',
            'answerText': 'Skip · Archive card',
            'idempotencyKey': 'idem-synth-arch',
        })
        assert resp_arch.status_code == 200
        post_arch = [e for e in fake_cp.requests_log if e['method'] == 'POST' and e['path'] == '/v1/state/actions'][-1]
        assert post_arch['body']['choice_id'] is None
        assert post_arch['body']['choice_action'] == 'archive'


def test_aurora_asks_export_env_and_panel_requests_many_no_n_plus_one(tmp_path, monkeypatch):
    aa = _load('_sp_direct_aa_export_batch', 'aurora_asks.py')
    env_path = tmp_path / 'aurora-cp.env'
    env_path.write_text(
        'export HERMES_AURORA_PRIMARY=1\n'
        'export HERMES_CONTROL_PLANE_URL="http://127.0.0.1:18888/"\n'
        'export HERMES_CONTROL_PLANE_TOKEN=\'tok-exp\'\n',
        encoding='utf-8',
    )
    assert not hasattr(aa, 'user_steps_disabled')
    parsed = aa._aurora_guard()['read_env_file_cached'](env_path)
    assert parsed['HERMES_AURORA_PRIMARY'] == '1'
    assert parsed['HERMES_CONTROL_PLANE_URL'] == 'http://127.0.0.1:18888/'
    assert parsed['HERMES_CONTROL_PLANE_TOKEN'] == 'tok-exp'

    client = aa.AuroraAsksClient(base_url='http://127.0.0.1:18888', api_token='tok-exp')
    calls = []

    def fake_request(method, path, *, query=None, body=None):
        calls.append((method, path, query))
        if path == '/v1/state':
            assert query == {'include_archived': False, 'limit': 500}
            return {
                'sessions': [
                    {'identity': {'id': 's1'}, 'asks': [], 'cards': []},
                ],
            }
        if path == '/v1/asks':
            assert query == {'limit': 500}
            return {
                'asks': [
                    {
                        'id': 'ask_201',
                        'session_id': 's201',
                        'question': 'Approve deploy?',
                        'choices': [{'id': 'yes', 'label': 'Yes', 'effect': 'approve'}],
                        'state': 'open',
                    },
                ],
            }
        raise AssertionError(f'unexpected N+1 call: {method} {path}')

    monkeypatch.setattr(client, '_request', fake_request)
    res = client.panel_requests_many({
        's1': ['s1'],
        's201': ['s201'],
        's202': ['s202'],
    })
    assert res['s1'] == []
    assert len(res['s201']) == 1 and res['s201'][0]['ask_id'] == 'ask_201'
    assert res['s202'] == []
    assert calls == [
        ('GET', '/v1/state', {'include_archived': False, 'limit': 500}),
        ('GET', '/v1/asks', {'limit': 500}),
    ]


def test_panel_requests_many_truncated_asks_falls_back(monkeypatch):
    aa = _load('_sp_direct_aa_trunc_batch', 'aurora_asks.py')
    client = aa.AuroraAsksClient(base_url='http://127.0.0.1:18888', api_token='tok-trunc')
    fallback_calls = []

    def fake_request(method, path, *, query=None, body=None):
        if path == '/v1/state':
            return {'sessions': []}
        if path == '/v1/asks':
            return {
                'asks': [
                    {
                        'id': 'ask_hit_0' if i == 0 else f'other_{i}',
                        'session_id': 's_trunc_parent' if i == 0 else f'other_s_{i}',
                        'question': 'Q?',
                        'choices': [],
                        'state': 'open',
                    }
                    for i in range(500)
                ],
            }
        raise AssertionError(f'unexpected call: {method} {path}')

    def fake_panel_requests(sid, lineage_ids=None, **kw):
        fallback_calls.append((sid, list(lineage_ids or ())))
        return [
            {'ask_id': 'ask_hit_0'},
            {'ask_id': 'ask_missed_beyond_500'},
        ]

    monkeypatch.setattr(client, '_request', fake_request)
    monkeypatch.setattr(client, 'panel_requests', fake_panel_requests)
    res = client.panel_requests_many({'s_trunc': ['s_trunc', 's_trunc_parent']})
    assert fallback_calls == [('s_trunc', ['s_trunc', 's_trunc_parent'])]
    assert [r['ask_id'] for r in res['s_trunc']] == ['ask_hit_0', 'ask_missed_beyond_500']



