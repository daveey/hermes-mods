"""Real HTTP cursor/reconnect transport and bounded parser qualification."""
import importlib.util
import io
import json
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

spec = importlib.util.spec_from_file_location('panel_events_test', Path(__file__).parents[1] / 'aurora_events.py')
events = importlib.util.module_from_spec(spec)
spec.loader.exec_module(events)


def test_frames_comments_multiline_and_incomplete():
    raw = b': heartbeat\n\nid: 1\nevent: change\ndata: {"topic":\ndata: "cards"}\n\nid: 2\ndata: {}'
    assert list(events.frames(io.BytesIO(raw))) == [('change', '1', {'topic': 'cards'})]


def test_frame_limit_and_bad_json():
    with pytest.raises(ValueError):
        list(events.frames(io.BytesIO(b'data: ' + b'x' * events.MAX_FRAME)))
    with pytest.raises(ValueError):
        list(events.frames(io.BytesIO(b'data: nope\n\n')))


def test_cursor_committed_only_after_successful_admission():
    stream = events.EventStream('http://example.com', 'fixture', lambda *a: (_ for _ in ()).throw(RuntimeError()))
    with pytest.raises(RuntimeError):
        stream.consume(io.BytesIO(b'id: 17\nevent: resync\ndata: {}\n\n'))
    assert stream.cursor is None
    got = []
    stream.on_event = lambda *a: got.append(a)
    stream.consume(io.BytesIO(b'id: 17\nevent: resync\ndata: {}\n\n'))
    assert got == [(None, None)] and stream.cursor == '17'
    with pytest.raises(ValueError):
        stream.consume(io.BytesIO(b'id: 18\nevent: change\ndata: {"topic":"unexpected"}\n\n'))
    assert stream.cursor == '17'


def test_real_http_reconnect_cursor_and_all_topics():
    requests, got = [], []
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.path, self.headers.get('Last-Event-ID'), self.headers.get('Authorization')))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            if len(requests) == 1:
                self.wfile.write(b'id: 41\nevent: resync\ndata: {"reason":"connected"}\n\n')
            else:
                for i, topic in enumerate(events.TOPICS, 42):
                    body = json.dumps({'topic': topic, 'entity_id': 'fixture'})
                    self.wfile.write(f'id: {i}\nevent: change\ndata: {body}\n\n'.encode())
            self.wfile.flush()

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()

    def receive(topic, entity):
        got.append(topic)
        if len(got) == 5:
            done.set()

    stream = events.EventStream(f'http://127.0.0.1:{server.server_port}', 'fixture', receive)
    stream.start()
    try:
        assert done.wait(6)
        assert got == [None, *events.TOPICS]
        assert 'cursor=41' in requests[1][0]
        assert requests[1][1:] == ('41', 'Bearer fixture')
    finally:
        stream.close()
        stream.thread.join(3)
        server.shutdown()
        server.server_close()
        worker.join(2)
    assert not stream.thread.is_alive()


def test_live_test_isolation_refuses_before_connect():
    with pytest.raises(RuntimeError, match='Refusing'):
        events.EventStream('http://example.com', 'fixture', lambda *a: None, refusal='Refusing live CP')
