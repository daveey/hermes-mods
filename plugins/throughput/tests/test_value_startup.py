"""Scorer startup owns no remote writer transaction and survives unavailable CP."""
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from throughput_under_test import value_scorer, value_store


@pytest.fixture
def cp(tmp_path, monkeypatch):
    calls = []
    state = {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((self.path, body))
            self.send_response(503 if self.path == state.get('fail_route') else state['status'])
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            if self.path.endswith('/tx/begin'):
                response = {'tx_id': 'fixture'}
            elif self.path.endswith('/exec') and '/tx/' not in self.path:
                response = {'results': [{'columns': ['?column?'], 'rows': [[1]], 'rowcount': 1}]}
            else:
                response = {'columns': [], 'rows': [], 'rowcount': 0, 'detail': 'unavailable'}
            self.wfile.write(json.dumps(response).encode())

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_CP_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    try:
        yield tmp_path / 'cache/throughput/value.sqlite', calls, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_constructor_uses_one_read_only_batch_without_remote_transaction(cp):
    path, calls, _ = cp
    value_store.ValueStore(path)
    assert calls == [('/v1/stores/pg-schema/throughput_value/exec', {
        'read_only': True, 'statements': [{'sql': 'SELECT 1', 'params': []}],
    })]
    assert not path.exists()


def test_constructor_failure_is_fail_closed_and_can_recover(cp):
    path, calls, state = cp
    state['status'] = 503
    with pytest.raises(sqlite3.OperationalError):
        value_store.ValueStore(path)
    assert not path.exists()
    assert not any('/tx/' in route for route, _ in calls)
    state['status'] = 200
    value_store.ValueStore(path)
    assert len(calls) == 2


def test_writes_still_take_schema_lock_before_mutation_and_commit(cp):
    path, calls, _ = cp
    store = value_store.ValueStore(path)
    calls.clear()
    store.set_meta('example', 'yes')
    assert [route.rsplit('/', 1)[-1] for route, _ in calls] == ['begin', 'exec', 'exec', 'commit']
    assert calls[0][1] == {'read_only': False}
    assert calls[1][1] == {
        'sql': 'SELECT pg_advisory_xact_lock(hashtextextended(?, 0))',
        'params': ['hermes-store:throughput_value'],
    }
    assert 'INSERT' in calls[2][1]['sql']
    assert not path.exists()


def test_writer_lock_failure_rolls_back_without_mutation_or_retry(cp):
    path, calls, state = cp
    store = value_store.ValueStore(path)
    calls.clear()
    state['fail_route'] = '/v1/stores/pg-schema/throughput_value/tx/fixture/exec'
    with pytest.raises(sqlite3.OperationalError):
        store.set_meta('example', 'yes')
    assert [route.rsplit('/', 1)[-1] for route, _ in calls] == ['begin', 'exec', 'rollback']
    assert calls[1][1]['sql'].startswith('SELECT pg_advisory_xact_lock')
    assert not path.exists()


class Stop:
    """Deterministic stop-aware wait; no sleeps or real scoring."""
    def __init__(self, stop_after):
        self.waits = []
        self.stopped = False
        self.stop_after = stop_after

    def is_set(self):
        return self.stopped

    def wait(self, delay):
        self.waits.append(delay)
        self.stopped = len(self.waits) >= self.stop_after
        return self.stopped


@pytest.mark.parametrize('error', [TimeoutError('timed out'), sqlite3.OperationalError('unavailable')])
def test_loop_recovers_initialization_before_tick(tmp_path, monkeypatch, error):
    attempts = []
    ticks = []
    stop = Stop(2)

    class Scorer:
        def __init__(self, *args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise error

        def tick(self):
            ticks.append(1)

    monkeypatch.delenv(value_scorer.OFF_ENV, raising=False)
    monkeypatch.setattr(value_scorer, 'ValueScorer', Scorer)
    value_scorer._loop(stop, tmp_path)
    assert len(attempts) == 2
    assert ticks == [1]
    assert stop.waits == [value_scorer.INTERVAL_S, value_scorer.INTERVAL_S]


def test_loop_can_stop_during_initialization_backoff_and_release_flock(tmp_path, monkeypatch):
    import fcntl
    attempts = []
    stop = Stop(1)

    def fail(*args, **kwargs):
        attempts.append(1)
        raise TimeoutError('timed out')

    monkeypatch.setattr(value_scorer, 'ValueScorer', fail)
    value_scorer._loop(stop, tmp_path)
    assert len(attempts) == 1
    with (tmp_path / 'cache/throughput/value-scorer.lock').open('r') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_tick_failure_does_not_recreate_scorer_or_replay_write(tmp_path, monkeypatch):
    attempts = []
    ticks = []
    stop = Stop(2)

    class Scorer:
        def __init__(self, *args, **kwargs):
            attempts.append(1)

        def tick(self):
            ticks.append(1)
            raise TimeoutError('unknown write outcome')

    monkeypatch.delenv(value_scorer.OFF_ENV, raising=False)
    monkeypatch.setattr(value_scorer, 'ValueScorer', Scorer)
    value_scorer._loop(stop, tmp_path)
    assert len(attempts) == 1
    assert len(ticks) == 2  # unchanged periodic ticks, not an immediate transport retry
    assert stop.waits == [value_scorer.INTERVAL_S, value_scorer.INTERVAL_S]
