"""Real configured owner action endpoint composed with mounted shared-SDK consumers."""
import json
import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

import pytest
from core_runtime import require_isolated_core

require_isolated_core()
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hermes_cli.web_routers import session_state as routes
from tests.waiting import wait_until
import test_session_state_decisions_core as fixture_helpers
from hermes_cli import kanban_db as kb
from hermes_session_state_actions import apply_action

board = fixture_helpers.board
clock = fixture_helpers.clock
db = fixture_helpers.db
kanban_root = fixture_helpers.kanban_root
registry = fixture_helpers.registry
store = fixture_helpers.store


def test_configured_endpoint_mounted_panel_and_chips(tmp_path, monkeypatch, board, store):
    """HTTP is loopback-owned; only store lookup/delivery scheduling are fixture-controlled."""
    node = shutil.which('node')
    source = Path(routes.__file__).resolve().parents[2]
    desktop = source / 'apps' / 'desktop'
    if node is None or not (desktop / 'node_modules' / 'react').exists():
        pytest.skip('configured mounted proof requires isolated Desktop dependencies')
    _, st, owner, tid, payload, disposals, mirror = fixture_helpers.environment(tmp_path, monkeypatch, board, store)
    release, entered = Event(), Event()
    original = mirror.Mirror.deliver

    def held(self, operation):
        entered.set()
        assert release.wait(60), 'mounted fixture did not release delivery'
        return original(self, operation)

    monkeypatch.setattr(mirror.Mirror, 'deliver', held)
    monkeypatch.setattr(routes, '_store', lambda profile=None: store)
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            received.append(json.loads(body))
            response = client.post(self.path, content=body, headers={'Content-Type': 'application/json'})
            self.send_response(response.status_code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    fixture = tmp_path / 'mounted-action.json'
    fixture.write_text(json.dumps({'object': store.get('chat'), 'payload': payload,
        'url': f'http://127.0.0.1:{server.server_port}'}))
    script = Path(__file__).resolve().parents[3] / 'desktop-plugins/session-panel/test/fixtures/configured-action-render.mjs'
    try:
        result = subprocess.run([node, '--test', str(script)], env={**os.environ,
            'SESSION_STATE_ACTION_FIXTURE': str(fixture), 'HERMES_DESKTOP_DIR': str(desktop),
            'HERMES_CORE_SOURCE': str(source)},
            capture_output=True, text=True, timeout=45)
        print(result.stdout, result.stderr)
        assert result.returncode == 0, result.stdout + result.stderr
        assert entered.wait(5)
        assert len(st.undelivered(owner['gatewayId'], owner['profile'])) == 1
        release.set()
        wait_until(lambda: kb.get_task(board, tid).status != 'blocked', timeout=10)
        settled = apply_action(store, received[-1])
        assert settled['resolution']['delivery'] == 'committed'
        assert kb.block_task(board, tid, kind='needs_input', human_request={
            'action': 'Reply approve or decline. Unblock = continue; archive = drop.',
            'why_human': 'Only the operator can approve', 'interaction': 'approval',
            'scope': 'bounded test', 'evidence': 'isolated test',
            'choices': [{'label': 'Approve', 'value': 'yes'}, {'label': 'Decline', 'value': 'no'}]})
        assert store.recompute('chat')['cards'][payload['card']]['red']
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()
        client.close()
        for dispose in disposals:
            dispose()
