"""Exercise the composed API namespace and real feed SSE lifecycle."""
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from test_aurora_inputs_and_reply import _fake_aurora_readers


def fixture_feed(api, readers):
    core = api._load_feed()
    f = core.Feed(readers, emit=lambda packet: None)
    f.interest['s1'] = 0
    return core, f


def broadcaster(monkeypatch):
    packets = []
    module = types.ModuleType('hermes_cli.plugin_events')
    module.broadcast_plugin_event = lambda *args: packets.append(args)
    monkeypatch.setitem(sys.modules, 'hermes_cli.plugin_events', module)
    return packets


def cp_config(api, monkeypatch, url, *, refusal=None):
    calls = []
    def config(home, **kwargs):
        calls.append((home, kwargs))
        return None if url is None else (url, 'fixture')
    cp = {'config': config, 'DEFAULT_ENABLE_KEYS': ('HERMES_AURORA_KANBAN',),
          'live_cp_refusal_message': lambda target: refusal}
    monkeypatch.setattr(api, '_aurora_cp', lambda: cp)
    return cp, calls


def test_push_invalidates_warm_session_and_card_caches(tmp_path, monkeypatch):
    api, readers, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    cp, _ = cp_config(api, monkeypatch, 'http://127.0.0.1:9')
    cards = [{'id': 'c1', 'owning_session_id': 's1', 'status': 'running'}]
    card_calls = []
    def list_cards(*args, **kwargs):
        card_calls.append(kwargs)
        return [dict(c) for c in cards]
    cp['list_cards'] = list_cards
    packets = broadcaster(monkeypatch)
    _, f = fixture_feed(api, readers)
    before = readers._aurora_session_rows(['s1'])
    assert readers._aurora_cp_session_tasks(['s1'], ['running'])[0]['id'] == 'c1'
    readers._aurora_session_rows(['s1'])
    readers._aurora_cp_session_tasks(['s1'], ['running'])
    assert calls == ['s1'] and len(card_calls) == 1
    rows['s1'] = {**rows['s1'], 'parent_session_id': 'new-parent'}
    cards[0]['id'] = 'c2'
    api._aurora_admit(f, {'sessions'})
    assert f._decide.is_set() and f._board.is_set()
    assert f.__dict__['_keyed_pending'] == {'s1'}
    assert packets == [('session-panel', 'aurora', {'topic': 'sessions', 'healthy': True})]
    assert readers._aurora_session_rows(['s1']) != before
    assert readers._aurora_cp_session_tasks(['s1'], ['running'])[0]['id'] == 'c2'
    assert calls == ['s1', 's1'] and len(card_calls) == 2
    api._aurora_admit(f, {'cards', 'lanes'})
    assert packets[-1][-1] == {'topic': None, 'healthy': True}
    f.stopped.set()
    generation, count = api._AURORA_INVALIDATION, len(packets)
    api._aurora_admit(f, {'workers'})
    assert api._AURORA_INVALIDATION == generation and len(packets) == count


@pytest.mark.parametrize('url,refusal', [(None, None), ('http://example.com', 'Refusing live CP')])
def test_disabled_or_refused_stream_keeps_polling_feed(tmp_path, monkeypatch, url, refusal):
    api, readers, _, _ = _fake_aurora_readers(tmp_path, monkeypatch)
    _, f = fixture_feed(api, readers)
    cp_config(api, monkeypatch, url, refusal=refusal)
    before = f.status()
    api._start_aurora(f)
    assert not hasattr(f, '_aurora_thread')
    assert not f.stopped.is_set() and f.status() == before


def test_configuration_failure_does_not_break_polling(tmp_path, monkeypatch):
    api, readers, _, _ = _fake_aurora_readers(tmp_path, monkeypatch)
    _, f = fixture_feed(api, readers)
    def unavailable():
        raise RuntimeError('helper unavailable')
    monkeypatch.setattr(api, '_aurora_cp', unavailable)
    before = f.status()
    api._start_aurora(f)
    assert not hasattr(f, '_aurora_thread')
    assert f.status() == before and not f.stopped.is_set()


def test_http_failure_keeps_feed_status_and_polling_inputs(tmp_path, monkeypatch):
    api, readers, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    _, f = fixture_feed(api, readers)
    failed = threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            self.send_error(404)
            failed.set()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    cp_config(api, monkeypatch, f'http://127.0.0.1:{server.server_port}')
    broadcaster(monkeypatch)
    before = f.status()
    try:
        api._start_aurora(f)
        assert failed.wait(2)
        assert not f._aurora_stream.healthy
        assert f.status() == before and not f.stopped.is_set()
        assert readers._aurora_session_rows(['s1'])['s1'] == rows['s1']
        assert calls == ['s1']
        assert api._quiesce(f, timeout=3)
        assert not f._aurora_stream.thread.is_alive()
    finally:
        f.stopped.set()
        api._quiesce(f, timeout=3)
        server.shutdown()
        server.server_close()
        worker.join(2)


def test_feed_startup_real_http_wakes_and_retires_stream(tmp_path, monkeypatch):
    api, readers, _, _ = _fake_aurora_readers(tmp_path, monkeypatch)
    core, f = fixture_feed(api, readers)
    connected, hold = threading.Event(), threading.Event()
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(b'id: 1\nevent: resync\ndata: {}\n\n')
            self.wfile.flush()
            connected.set()
            hold.wait(5)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    cp, config_calls = cp_config(api, monkeypatch, f'http://127.0.0.1:{server.server_port}')
    packets = broadcaster(monkeypatch)
    core.PROCESS_FEED = f
    monkeypatch.setattr(api, '_load_feed', lambda: core)
    monkeypatch.setattr(api._GENERATIONS, 'invoke', lambda token, name, fn, args, kwargs: fn(*args, **kwargs))
    # Keep the actual feed() owner/startup path; isolate unrelated producer IO.
    for name in ('_run_decisions', '_run_board', '_run_cold'):
        monkeypatch.setattr(api, name, lambda feed, *args: feed.stopped.wait())
    f._feed_thread = threading.Thread(target=f.stopped.wait, daemon=True)
    f._feed_thread.start()
    try:
        # Holding the loader lock also qualifies the process->loader inversion fix.
        with api._LOADER.lock:
            assert api.feed() is f
        assert connected.wait(2)
        assert f._decide.wait(2) and f._board.wait(2)
        assert packets == [
            ('session-panel', 'aurora', {'topic': 'health', 'healthy': False}),
            ('session-panel', 'aurora', {'topic': 'health', 'healthy': True}),
            ('session-panel', 'aurora', {'topic': None, 'healthy': True}),
        ]
        stream, owner = f._aurora_stream, f._aurora_thread
        assert stream.healthy
        assert 'HERMES_AURORA_PRIMARY' in config_calls[0][1]['enable_keys']
        api.feed()
        assert f._aurora_thread is owner and len(requests) == 1
        assert api._quiesce(f, timeout=3)
        assert not owner.is_alive() and not stream.thread.is_alive()
        assert not stream.healthy
        count = len(packets)
        api._aurora_admit(f, {'cards'})
        assert len(packets) == count
    finally:
        f.stopped.set()
        hold.set()
        if hasattr(f, '_aurora_stream'):
            f._aurora_stream.close()
        api._quiesce(f, timeout=3)
        server.shutdown()
        server.server_close()
        worker.join(2)
