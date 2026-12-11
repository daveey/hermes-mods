"""Canonical pool snapshot rates: no CP usage estimate or historical collector."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from throughput_under_test import pool_rates as p


def row(**changes):
    return dict(minute=120, provider='openai', model='model-a', kind='io',
                source_class='worker', host='worker', lane='hermes', tokens=12, **changes)


def export(rows=None, started=60_000_000_000):
    return dict(version=1, process_started_at=started, rows=[] if rows is None else rows)


def test_pool_rates_completed_minute_cache_and_zero():
    io = row()
    cache = dict(io, kind='cache', tokens=999)
    provisional = dict(io, minute=180, tokens=999)
    zero = dict(io, lane='product', tokens=0)
    result = p.rates(export([io, cache, provisional, zero]), 190)
    assert result == dict(source='pool_llm', total=12, lanes={'hermes': 12, 'product': 0}, minute=120)
    assert p.rates(export([]), 190)['total'] == 0
    assert p.rates(export([io]), 190) == p.rates(export([io]), 190)  # snapshot, never additive
    assert 'ops' not in result['lanes']  # absent is not observed zero


@pytest.mark.parametrize('body', [None, {}, export(started=121_000_000_000),
    export(started=True), export([row(), row()]), export([dict(row(), tokens=True)]),
    export([dict(row(), tokens=-1)]), export([dict(row(), tokens=float('nan'))]),
    export([dict(row(), lane=[])]), export([None]), export([row()] * 4097)])
def test_invalid_or_partial_snapshot_is_unknown(body):
    assert p.rates(body, 190)['total'] is None


def test_authenticated_http_snapshot_failure_and_rollover(tmp_path, monkeypatch):
    state = {'body': json.dumps(export([row()])).encode(), 'auth': None}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == '/v1/usage/minutes'
            state['auth'] = self.headers.get('Authorization')
            self.send_response(200)
            self.end_headers()
            self.wfile.write(state['body'])
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('HERMES_POOL_LLM_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('HERMES_POOL_LLM_TOKEN', 'fixture-token')
    monkeypatch.setattr(p.time, 'time', lambda: 190)
    try:
        assert p.fetch(tmp_path)['total'] == 12
        assert state['auth'] == 'Bearer fixture-token'
        state['body'] = b'x' * 262145
        assert p.fetch(tmp_path)['total'] is None
        state['body'] = b'{}'
        assert p.fetch(tmp_path)['total'] is None
        state['body'] = json.dumps(export([row()])).encode()
        times = iter([179, 180])
        monkeypatch.setattr(p.time, 'time', lambda: next(times))
        assert p.fetch(tmp_path)['total'] is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_token_route_is_independent_of_spend_source(tmp_path, monkeypatch):
    import asyncio
    from fastapi import APIRouter
    from throughput_under_test import spend_api
    router = APIRouter()
    monkeypatch.setattr(p, 'fetch', lambda root: {'source': 'pool_llm', 'total': 0})
    spend_api.register(router, {'_state': {'root': tmp_path}})
    route = next(r for r in router.routes if r.path == '/v1/burn-tokens')
    assert asyncio.run(route.endpoint()) == {'source': 'pool_llm', 'total': 0}
