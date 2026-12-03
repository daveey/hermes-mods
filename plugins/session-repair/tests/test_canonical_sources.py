"""Authenticated loopback wire tests for the real current-core ControlPlaneClient.

The response keys match CP routes/cards.py and state_projection.py, not removed
SQLite modules. No production CP, legacy shim, local fallback or write method.
"""
import copy
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from urllib.parse import parse_qs, urlparse
import pytest
from sr_helpers import load, PLUGIN

cp = pytest.importorskip('hermes_cli.control_plane')
C = load('_sr_canonical_sources_test', PLUGIN / 'canonical_sources.py')
NOW = 2_000_000_000.0


def card(**changes):
    row = {'id': 't_owned', 'status': 'scheduled', 'version': 3,
           'owning_session_id': 'owned', 'holds': [], 'waits': [],
           'budget': {'exceeded': False}, 'circuit_breaker': {'tripped': False},
           'unmet_dependencies': 0, 'metadata': {'aurora_native': True},
           'current_run_id': None, 'lease_owner': None, 'lease_expires_at': None,
           'block_kind': None, 'blocking_question': None, 'blocking_choices': [],
           'idempotency_key': None, 'title': 'Example repair card',
           'updated_at': '2026-12-03T10:00:00+00:00'}
    row.update(changes)
    return row


@contextmanager
def wire(rows=None, detail=None, *, authorized=True, pages=None, details=None, failures=None):
    rows = [card()] if rows is None else rows
    detail = ({'card': copy.deepcopy(rows[0]), 'actionability_fence_version': 1,
               'runs_complete': True, 'runs': [], 'events': [], 'dependencies': [], 'comments': []}
              if detail is None and rows else detail)
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            url = urlparse(self.path)
            requests.append((self.command, url.path, parse_qs(url.query), self.headers.get('Authorization')))
            if self.headers.get('Authorization') != 'Bearer fixture-token' or not authorized:
                self.send_response(401); self.end_headers(); return
            if failures and url.path in failures:
                self.send_response(failures[url.path]); self.end_headers(); return
            if url.path == '/v1/cards':
                offset = int(parse_qs(url.query).get('offset', ['0'])[0])
                body = pages[offset] if pages is not None else {'cards': rows, 'has_more': False}
            else:
                body = details[url.path.rsplit('/', 1)[-1]] if details is not None else detail
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers(); self.wfile.write(raw)
        def do_POST(self):
            requests.append(('POST', self.path, {}, None))
            self.send_error(405)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = cp.ControlPlaneClient('http://127.0.0.1:' + str(server.server_port),
                                       token='fixture-token', timeout=1)
        yield client, requests
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)
        assert not thread.is_alive()
        assert all(r[0] == 'GET' for r in requests)


def test_real_authenticated_wire_snapshot_is_immutable_and_history_explicit():
    with wire() as (client, requests), C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW) as src:
        rows = src.load()
        assert src.complete and len(rows) == 1
        assert rows[0].refusal(NOW) == 'history_unavailable'
        e = src.detail('t_owned')
        assert e.histories_complete and e.refusal(NOW) is None
        assert e.refusal(NOW + 31) == 'source_stale'
        assert e.refusal(NOW - 1) == 'source_stale'
        with pytest.raises(TypeError):
            e.budget['exceeded'] = True
        assert [r[1] for r in requests] == ['/v1/cards', '/v1/cards/t_owned']
        assert all(r[3] == 'Bearer fixture-token' for r in requests)
        assert requests[0][2] == {'include_terminal': ['true'], 'limit': ['500'], 'offset': ['0']}
    assert not src.complete and src.load() == ()


@pytest.mark.parametrize('changes,reason', [
    ({'holds': [{'kind': 'spend', 'clear_authority': 'human'}]}, 'held'),
    ({'budget': {'exceeded': True}}, 'budget'),
    ({'circuit_breaker': {'tripped': True}}, 'circuit_breaker'),
    ({'unmet_dependencies': 1}, 'dependency'),
    ({'admission_hold': {'reason': 'quota'}}, 'admission_hold'),
    ({'metadata': {'no_followup': True}}, 'metadata_uninterpreted'),
    ({'blocking_question': 'approval'}, 'decision'),
    ({'current_run_id': 'run'}, 'execution_owned'),
    ({'lease_owner': 'worker'}, 'execution_owned'),
])
def test_current_canonical_guards_remain_refusals(changes, reason):
    with wire([card(**changes)]) as (client, _):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW)
        assert src.load()
        assert src.detail('t_owned').refusal(NOW) == reason


@pytest.mark.parametrize('changes', [
    {'holds': None}, {'waits': '[]'}, {'budget': {}},
    {'circuit_breaker': {'tripped': 0}}, {'unmet_dependencies': True},
    {'version': True}, {'metadata': None}, {'updated_at': 'future'},
])
def test_malformed_coverage_is_visible_unavailable_not_safe(changes):
    with wire([card(**changes)]) as (client, _):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW)
        assert src.load() == () and not src.complete
        assert src.errors
        assert src.detail('t_owned') is None


def test_foreign_scope_never_leaks_into_inventory_or_detail():
    with wire([card(owning_session_id='foreign')]) as (client, requests):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW)
        assert src.load() == () and src.complete
        assert src.detail('t_owned') is None
        assert len(requests) == 1 and src.errors


def test_auth_failure_never_falls_back_to_a_local_store():
    with wire(authorized=False) as (client, requests):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW)
        assert src.load() == () and not src.complete and src.errors
        assert len(requests) == 1


@pytest.mark.parametrize('change', ['owner', 'version', 'holds', 'budget', 'history'])
def test_changed_snapshot_or_incomplete_history_never_authorizes(change):
    d = {'card': card(), 'actionability_fence_version': 1, 'runs_complete': True,
         'runs': [], 'events': [], 'dependencies': [], 'comments': []}
    if change == 'owner': d['card']['owning_session_id'] = 'foreign'
    if change == 'version': d['card']['version'] += 1
    if change == 'holds': d['card']['holds'] = [{'kind': 'containment'}]
    if change == 'budget': d['card']['budget']['exceeded'] = True
    if change == 'history': d['runs_complete'] = False
    with wire(detail=d) as (client, _):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW)
        assert src.load()
        assert src.detail('t_owned') is None and src.errors


def test_pagination_duplicate_and_budget_are_not_complete_inventory():
    pages = {0: {'cards': [card()], 'has_more': True},
             1: {'cards': [card()], 'has_more': False}}
    with wire(pages=pages) as (client, requests):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW)
        assert src.load() == () and not src.complete and src.errors
        assert len(requests) == 2
    with wire() as (client, requests):
        src = C.CanonicalSources({'owned'}, client=client, clock=lambda: NOW, detail_budget=0)
        assert src.load()
        assert src.detail('t_owned') is None and len(requests) == 1


class Elapsed:
    def __init__(self):
        self.value = 10.0

    def __call__(self):
        return self.value


@pytest.mark.parametrize('bound', [0, 1, 2])
def test_owner_checks_have_one_scope_budget_not_per_card_or_detail(bound):
    checks = []
    def verify(owner):
        checks.append(owner)
        return True
    with wire() as (client, requests), C.CanonicalSources(
            client=client, owner_verifier=verify, owner_check_budget=bound, clock=lambda: NOW) as src:
        rows = src.load()
        if bound < 2:
            assert not rows and not src.complete
            assert len(requests) == 1
        else:
            assert rows and src.complete
            assert src.detail('t_owned') is None and not src.complete
            assert len(requests) == 2
        assert src.errors and len(checks) == bound
        assert 'read budget exhausted' in src.errors[-1]['error']
        assert src.detail('t_owned') is None
        assert len(checks) == bound


def test_foreign_owner_checks_also_consume_budget_and_never_publish_partial_inventory():
    rows = [card(id='first'), card(id='foreign-card', owning_session_id='foreign')]
    checks = []
    def verify(owner):
        checks.append(owner)
        return owner == 'owned'
    with wire(rows) as (client, requests), C.CanonicalSources(client=client,
            owner_verifier=verify, owner_check_budget=2, clock=lambda: NOW) as src:
        assert src.load() == () and not src.complete
        assert checks == ['owned', 'owned'] and len(requests) == 1
        assert src.errors and not src._rows


@pytest.mark.parametrize('phase', ['before_get', 'after_get', 'after_owner', 'after_detail'])
def test_elapsed_acquisition_refuses_late_reads_and_does_not_start_more_io(phase, monkeypatch):
    elapsed = Elapsed()
    with wire() as (client, requests):
        request = client.request
        def observed_request(*args, **kwargs):
            result = request(*args, **kwargs)
            if phase == 'after_get' or (phase == 'after_detail' and len(requests) == 2):
                elapsed.value += 15
            return result
        monkeypatch.setattr(client, 'request', observed_request)
        def verify(owner):
            if phase == 'after_owner': elapsed.value += 15
            return True
        with C.CanonicalSources(client=client, owner_verifier=verify, clock=lambda: NOW,
                                monotonic=elapsed, acquisition_s=15) as src:
            if phase == 'before_get': elapsed.value += 15
            rows = src.load()
            if phase == 'after_detail':
                assert rows and src.complete
                assert src.detail('t_owned') is None
            else:
                assert not rows
            assert not src.complete and src.errors and not src._rows
            assert 'elapsed budget exhausted' in src.errors[-1]['error']
            count = len(requests)
            assert count == (0 if phase == 'before_get' else 2 if phase == 'after_detail' else 1)
            assert src.load() == () and src.detail('t_owned') is None
            assert len(requests) == count


@pytest.mark.parametrize('value', [-1, float('nan'), float('inf')])
def test_monotonic_clock_failure_is_not_fresh_empty_coverage(value):
    elapsed = Elapsed()
    with wire(rows=[]) as (client, requests), C.CanonicalSources({'owned'}, client=client,
            clock=lambda: NOW, monotonic=elapsed) as src:
        elapsed.value = value
        assert src.load() == () and not src.complete and src.errors
        assert requests == []


@pytest.mark.parametrize('bounds', [
    {'max_cards': True}, {'max_pages': -1}, {'detail_budget': 1.5},
    {'owner_check_budget': False}, {'owner_check_budget': -1},
    {'acquisition_s': 0}, {'acquisition_s': float('inf')}, {'acquisition_s': True},
])
def test_invalid_capture_bounds_refuse_before_any_request(bounds):
    with wire() as (client, requests), pytest.raises(C.SourceUnavailable):
        C.CanonicalSources({'owned'}, client=client, **bounds)
    assert requests == []
