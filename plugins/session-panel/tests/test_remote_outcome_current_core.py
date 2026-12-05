"""Outcome reads use current public core over authenticated loopback HTTP.

The CP protocol double is core's own fixture, not a locally invented batch API.
Ask reads are isolated here; their real HTTP coverage lives in test_direct_aurora_asks.
"""
from __future__ import annotations

import copy
import http.server
import importlib.util
from pathlib import Path
import threading

import httpx
import pytest

from test_event_recovery import api_module


def load_core_fixture():
    core = pytest.importorskip('hermes_cli.aurora_sessions')
    path = Path(core.__file__).parents[1] / 'tests/hermes_cli/_fake_aurora_cp.py'
    if not path.is_file():
        pytest.skip('requires public core source fixtures')
    spec = importlib.util.spec_from_file_location('_panel_public_core_cp_fixture', path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return core, mod._FakeControlPlane()


@pytest.fixture
def remote(monkeypatch, tmp_path):
    core, cp = load_core_fixture()
    token = ['panel-loopback-test-token']
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.respond()

        def do_GET(self):
            self.respond()

        def respond(self):
            length = int(self.headers.get('Content-Length', '0'))
            body = self.rfile.read(length)
            auth = self.headers.get('Authorization')
            seen.append((self.command, self.path, auth))
            if auth != 'Bearer ' + token[0]:
                response = httpx.Response(401, json={'detail': 'Unauthorized'})
            else:
                request = httpx.Request(self.command, 'http://127.0.0.1' + self.path, content=body)
                response = cp.handler(request)
            self.send_response(response.status_code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', token[0])
    core.set_http_client_for_tests(None)
    core.close_client()
    api = api_module()
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    # This test isolates outcome authority, not the independently tested ask API.
    monkeypatch.setattr(reader, '_aurora_requests_for_session', lambda *a: [])
    monkeypatch.setattr(reader, '_aurora_requests_many', lambda groups: {s: [] for s in groups})
    try:
        yield api, reader, cp, seen, token
    finally:
        reader.release()
        core.close_client()
        server.shutdown()
        server.server_close()
        worker.join(5)
        assert not worker.is_alive()


def put(cp, sid='chat', outcome=None, profile='default'):
    cp.sessions[sid] = {'id': sid, 'profile_name': profile,
                        'metadata': {'outcome': copy.deepcopy(outcome)}}


def expire(reader):
    with reader._aurora_sessions_lock:
        for sid, (_, row) in reader._aurora_sessions_cache.items():
            reader._aurora_sessions_cache[sid] = (0, row)


def outcome(kind='waiting'):
    return {'kind': kind, 'updated_at': 10,
            'status': {'status_version': 1, 'revision': 1, 'generation': 1,
                       'kind': kind, 'identity': {'session_id': 'chat', 'profile': 'default', 'gateway': 'aurora'},
                       'coverage': {'state': 'complete', 'reasons': []},
                       'presentation': {'stripe': kind, 'reason_codes': []}, 'items': []}}


def test_remote_outcome_single_many_runtime_initial_and_copy(remote):
    api, reader, cp, seen, token = remote
    expected = outcome()
    put(cp, outcome=expected)
    assert reader.decision_inputs('chat', ['chat']) == {'outcome_json': expected, 'requests': []}
    many = reader.decision_inputs_many({'chat': ['chat']})
    assert many['chat']['outcome_json'] == expected
    assert reader.runtime_inputs('chat', ['chat']) == {'outcome_json': expected, 'processes': []}
    initial = reader.panel_inputs('chat', ['chat'])
    assert initial['outcome_json'] == expected
    # Composite capture also asks the current rental ledger. This session-only
    # CP fixture has no rental store: preserve its explicit unavailable result,
    # rather than hiding the authenticated request or fabricating an inventory.
    assert initial['rentals'] == []
    assert 'rentals unavailable' in initial['input_errors']
    many['chat']['outcome_json']['status']['kind'] = 'corrupted'
    assert reader.decision_inputs('chat', ['chat'])['outcome_json'] == expected
    assert seen == [('POST', '/v1/sessions/batch', 'Bearer ' + token[0]),
                    ('POST', '/v1/stores/pg-schema/compute_rentals/tx/begin', 'Bearer ' + token[0])]
    assert cp.requests[0][2] == {'session_ids': ['chat'], 'profile_name': 'default'}


def test_missing_foreign_and_named_profile(remote, monkeypatch, tmp_path):
    api, reader, cp, seen, token = remote
    put(cp, outcome=outcome())
    put(cp, 'foreign', outcome('done'), profile='work')
    result = reader.decision_inputs_many({s: [s] for s in ('chat', 'missing', 'foreign')})
    assert result['chat']['outcome_json'] == outcome()
    assert result['missing'] == result['foreign'] == {'outcome_json': None, 'requests': []}
    assert reader.runtime_inputs('missing', ['missing'])['outcome_json'] is None
    reader._state_db = tmp_path / 'profiles/work/state.db'
    assert reader.decision_inputs('foreign', ['foreign'])['outcome_json'] == outcome('done')
    assert cp.requests[-1][2]['profile_name'] == 'work'
    assert reader.decision_inputs('chat', ['chat']) == {'outcome_json': None, 'requests': []}


def test_credential_switch_never_reuses_authorized_cache(remote, monkeypatch):
    api, reader, cp, seen, token = remote
    put(cp, outcome=outcome())
    assert reader.runtime_inputs('chat', ['chat'])['outcome_json'] == outcome()
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'wrong-token')
    with pytest.raises(Exception, match='401'):
        reader.runtime_inputs('chat', ['chat'])
    assert seen[-1][2] == 'Bearer wrong-token'
    token[0] = 'new-test-token'
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', token[0])
    put(cp, outcome=outcome('done'))
    assert reader.runtime_inputs('chat', ['chat'])['outcome_json'] == outcome('done')
    assert len(seen) == 3


@pytest.mark.parametrize('bad', [[], False, 1, 'broken-json', '[]'])
def test_malformed_outcome_is_per_chat_failure(remote, bad):
    api, reader, cp, seen, token = remote
    put(cp, 'bad', bad)
    put(cp, 'chat', outcome())
    result = reader.decision_inputs_many({'bad': ['bad'], 'chat': ['chat']})
    assert isinstance(result['bad'], Exception)
    assert result['chat']['outcome_json'] == outcome()
    with pytest.raises((TypeError, ValueError)):
        reader.decision_inputs('bad', ['bad'])
    with pytest.raises((TypeError, ValueError)):
        reader.runtime_inputs('bad', ['bad'])
    initial = reader.panel_inputs('bad', ['bad'])
    assert initial['input_errors'], 'initial acquisition must not report healthy emptiness'


def test_status_content_invalidates_stamp_without_timestamp_change(remote):
    api, reader, cp, seen, token = remote
    put(cp, outcome=outcome())
    before = reader.panel_stamp('chat')
    changed = outcome()
    changed['status']['presentation']['reason_codes'] = ['new_status_only_reason']
    put(cp, outcome=changed)
    # The shared 3-second cache coalesces a whole pass.
    assert reader.panel_stamp('chat') == before
    expire(reader)
    assert reader.panel_stamp('chat') != before
    assert reader.decision_inputs('chat', ['chat'])['outcome_json'] == changed
    assert len(seen) == 2


def test_bounded_cache_and_lineage_upgrade(remote):
    api, reader, cp, seen, token = remote
    for n in range(520):
        put(cp, str(n), outcome())
    assert len(reader._aurora_session_rows([str(n) for n in range(520)])) == 520
    assert len(reader._aurora_sessions_cache) == 512
    assert len(seen) == 2, 'current core chunks at its public batch limit'
    rows = reader._aurora_session_rows(['519'], include_lineage=True)
    assert rows['519']['_lineage_ids'] == ['519']
    assert cp.requests[-1][2]['include_lineage'] is True
    assert len(reader._aurora_sessions_cache) == 512
