"""Tests verifying orchestrator reads asks from Aurora CP when user-steps is disabled/absent."""
from __future__ import annotations

import asyncio
import http.server
import importlib.util
import json
import sys
import threading
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('orchestrator_plugin_api_aurora_test', ROOT / 'dashboard' / 'plugin_api.py')
assert SPEC is not None and SPEC.loader is not None
api = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(api)


class _FakeAuroraServer:
    def __init__(self, sessions_payload: list[dict]):
        self.sessions_payload = sessions_payload
        self.calls: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                outer.calls.append(parsed.path)
                if parsed.path == '/v1/state':
                    raw = json.dumps({'cursor': 1, 'sessions': outer.sessions_payload}).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        self._server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self._server.server_port}'
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


def test_read_requests_uses_aurora_when_primary_without_importing_user_steps(monkeypatch, tmp_path):
    server = _FakeAuroraServer([
        {
            'identity': {'id': 'chat-1'},
            'asks': [
                {
                    'id': 'ask_orch_1',
                    'session_id': 'chat-1',
                    'card_id': 't_card_1',
                    'question': 'Approve merge to main?',
                    'choices': [
                        {'id': 'yes', 'label': 'Approve', 'effect': 'approve', 'action': 'release'},
                        {'id': 'no', 'label': 'Hold', 'effect': 'decline'},
                    ],
                    'state': 'open',
                }
            ],
            'cards': [],
        }
    ])
    try:
        monkeypatch.setenv('HERMES_HOME', str(tmp_path))
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
        monkeypatch.setenv('HERMES_AURORA_CP_URL', server.url)
        monkeypatch.delenv('HERMES_CONTROL_PLANE_TOKEN', raising=False)
        monkeypatch.setattr(api, 'producer', lambda name: (_ for _ in ()).throw(AssertionError(f'unexpected producer({name})')))

        panel = {
            'bundles': {
                'chat-1': {
                    'bundle': {
                        'session': 'chat-1',
                        'gateway': 'hermes-hub',
                        'profile': 'default',
                        'lineage': ['chat-1'],
                        'tasks': [],
                    }
                }
            }
        }
        requests = api.read_requests(panel)
        assert 'chat-1' in requests
        assert len(requests['chat-1']) == 1
        req = requests['chat-1'][0]
        assert req['target'] == 'aurora'
        assert req['ask_id'] == 'ask_orch_1'
        assert req['card_id'] == 't_card_1'
        assert req['owner']['gatewayId'] == 'hermes-hub'
        assert req['owner']['gatewayId'] != 'aurora'
        assert server.calls == ['/v1/state']

        # Verify project() accepts the Aurora request cleanly into human rows with real gateway route.
        proj = api.project(
            {'configured': True, 'flow_complete': True, 'summary_complete': True, 'governors': {'available': True}, 'lanes': {}},
            panel,
            requests,
            {},
            [
                {'name': 'lanes', 'state': 'healthy'},
                {'name': 'session-panel', 'state': 'healthy'},
                {'name': 'user-steps', 'state': 'healthy'},
            ],
        )
        assert len(proj['human']) == 1
        assert proj['human'][0]['request']['target'] == 'aurora'
        assert proj['human'][0]['route']['gatewayId'] == 'hermes-hub'
        assert proj['totals']['human'] == 1
    finally:
        server.close()


def test_read_requests_returns_empty_when_user_steps_disabled_and_no_aurora(monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    monkeypatch.delenv('HERMES_AURORA_CP_URL', raising=False)
    monkeypatch.delenv('HERMES_CONTROL_PLANE_URL', raising=False)
    monkeypatch.delenv('HERMES_CONTROL_PLANE_TOKEN', raising=False)
    monkeypatch.delenv('HERMES_AURORA_CP_TOKEN', raising=False)
    monkeypatch.delenv('HERMES_CP_API_TOKEN', raising=False)
    (tmp_path / 'config.yaml').write_text('plugins:\n  disabled:\n    - user-steps\n', encoding='utf-8')
    monkeypatch.setattr(api, 'producer', lambda name: (_ for _ in ()).throw(AssertionError(f'unexpected producer({name})')))

    panel = {'bundles': {'chat-2': {'bundle': {'session': 'chat-2', 'lineage': ['chat-2'], 'tasks': []}}}}
    assert api.read_requests(panel) == {'chat-2': []}
