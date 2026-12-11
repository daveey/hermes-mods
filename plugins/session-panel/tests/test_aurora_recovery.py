"""Retirement, retry, health-only heartbeats and reconnect recovery contracts."""
import io
import threading
import types

import pytest

from test_aurora_events import events
from test_aurora_bridge import broadcaster, cp_config, fixture_feed
from test_aurora_inputs_and_reply import _fake_aurora_readers


class RetryClock:
    def __init__(self, attempts):
        self.delays = []
        self.attempts = attempts
    def is_set(self):
        return False
    def wait(self, delay):
        self.delays.append(delay)
        return len(self.delays) >= self.attempts


@pytest.mark.parametrize('accepted', [True, False])
def test_backoff_resets_only_after_accepted_delivery(accepted):
    attempts = []
    class Response(io.BytesIO):
        headers = {'Content-Type': 'text/event-stream'}
    def opener(*args, **kwargs):
        attempts.append(1)
        if len(attempts) in (1, 2, 4, 5):
            raise OSError('offline')
        return Response(b'id: 7\nevent: resync\ndata: {}\n\n')
    def receive(*args):
        if not accepted:
            raise RuntimeError('not admitted')
    stream = events.EventStream('http://example.com', 'fixture', receive, opener=opener)
    stream.stop = RetryClock(5)
    stream.run()
    assert stream.stop.delays == ([1., 2., 1., 2., 4.] if accepted else [1., 2., 4., 8., 16.])


def test_quiesce_tracks_stream_after_owner_dies(tmp_path, monkeypatch):
    api, readers, _, _ = _fake_aurora_readers(tmp_path, monkeypatch)
    _, f = fixture_feed(api, readers)
    release = threading.Event()
    # Deliberately uninterruptible reader: closing alone cannot prove retirement.
    worker = threading.Thread(target=release.wait, daemon=True)
    worker.start()
    closes = []
    f._aurora_stream = types.SimpleNamespace(thread=worker, close=lambda: closes.append(1))
    f._aurora_thread = threading.Thread(target=lambda: None)
    f._aurora_thread.start()
    f._aurora_thread.join()
    try:
        assert not api._quiesce(f, timeout=.02)
        assert closes and worker.is_alive()
        release.set()
        assert api._quiesce(f, timeout=2)
        assert not worker.is_alive()
    finally:
        release.set()
        worker.join(2)


def fake_owner(tmp_path, monkeypatch):
    api, readers, _, _ = _fake_aurora_readers(tmp_path, monkeypatch)
    _, f = fixture_feed(api, readers)
    cp_config(api, monkeypatch, 'http://example.com')
    packets = broadcaster(monkeypatch)
    clock = [0.]
    monkeypatch.setattr(api, 'time', types.SimpleNamespace(monotonic=lambda: clock[0]))
    streams = []
    class Stream:
        def __init__(self, url, token, receive, **kwargs):
            self.receive = receive
            self.on_health = kwargs.get('on_health', lambda value: None)
            self.healthy = False
            self.thread = types.SimpleNamespace(join=lambda timeout: None)
            streams.append(self)
        def start(self):
            pass
        def close(self):
            self.healthy = False
            self.on_health(False)
    monkeypatch.setattr(api, '_load_helper_vars', lambda path: {'EventStream': Stream})
    return api, f, clock, streams, packets


def test_admission_failure_retries_without_another_sse_frame(tmp_path, monkeypatch):
    api, f, clock, streams, packets = fake_owner(tmp_path, monkeypatch)
    attempts = []
    class Wake:
        def set(self):
            pass
        def clear(self):
            pass
        def wait(self, delay):
            clock[0] += delay
            if not attempts:
                streams[0].receive('cards', None)
            if clock[0] > 7:
                f.stopped.set()
            return True
    monkeypatch.setattr(api, 'threading', types.SimpleNamespace(Lock=threading.Lock, Event=Wake))
    def admit(feed, topics):
        attempts.append(set(topics))
        if len(attempts) == 1:
            # A concurrent frame must be unioned with the failed batch.
            streams[0].receive('workers', None)
            raise RuntimeError('transient admission failure')
        feed.stopped.set()
    monkeypatch.setattr(api, '_aurora_admit', admit)
    # Avoid real-time batching sleeps in the old implementation's RED run.
    monkeypatch.setattr(f.stopped, 'wait', lambda delay: False)
    api._run_aurora(f, ('http://example.com', 'fixture'))
    assert attempts[:2] == [{'cards'}, {'cards', 'workers'}]


def test_health_heartbeat_and_transitions_do_not_enqueue_reads(tmp_path, monkeypatch):
    api, f, clock, streams, packets = fake_owner(tmp_path, monkeypatch)
    class Wake:
        def set(self):
            pass
        def clear(self):
            pass
        def wait(self, delay):
            clock[0] += delay
            stream = streams[0]
            if clock[0] == .5:
                stream.healthy = True
                stream.on_health(True)
            if clock[0] == 21:
                stream.healthy = False
                stream.on_health(False)
            if clock[0] >= 32:
                # Production _Stop.set() deliberately wakes every data lane.
                # Stop only this fake owner so those shutdown wakes cannot be
                # mistaken for reads caused by a health heartbeat.
                threading.Event.set(f.stopped)
            return False
    monkeypatch.setattr(api, 'threading', types.SimpleNamespace(Lock=threading.Lock, Event=Wake))
    generation = api._AURORA_INVALIDATION
    before = f.status()
    api._run_aurora(f, ('http://example.com', 'fixture'))
    bodies = [p[-1] for p in packets]
    assert bodies[:6] == [
        {'healthy': False, 'topic': 'health'},
        {'healthy': True, 'topic': 'health'},
        {'healthy': True, 'topic': 'health'},
        {'healthy': True, 'topic': 'health'},
        {'healthy': False, 'topic': 'health'},
        {'healthy': False, 'topic': 'health'},
    ]
    assert all(p[:2] == ('session-panel', 'aurora') for p in packets)
    assert api._AURORA_INVALIDATION == generation
    assert not f._decide.is_set() and not f._board.is_set()
    assert not f.__dict__.get('_keyed_pending')
    assert f.status() == {**before, 'stopped': True}


def test_health_callback_tracks_accepted_stream_and_disconnect():
    states = []
    class Response(io.BytesIO):
        headers = {'Content-Type': 'text/event-stream'}
    stream = events.EventStream('http://example.com', 'fixture', lambda *a: None,
                                opener=lambda *a, **kw: Response(b'id: 1\nevent: resync\ndata: {}\n\n'),
                                on_health=states.append)
    stream.stop = RetryClock(1)
    stream.run()
    assert states == [True, False]
    assert not stream.healthy
