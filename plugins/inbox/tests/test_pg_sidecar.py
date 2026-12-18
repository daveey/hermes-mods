"""Aurora sidecar routing must never create a fallback SQLite database."""
import importlib.util
from pathlib import Path
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).resolve().parents[1] / "mods_db_errors.py"
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]

import pytest

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('_inbox_pg_test', HERE / 'store.py')
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


@pytest.fixture
def live(tmp_path, monkeypatch):
    home = tmp_path / 'hermes'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    return home


@pytest.mark.parametrize('source', ['env', '.env', 'aurora-cp.env'])
def test_live_primary_never_opens_sqlite(live, monkeypatch, source):
    if source == 'env':
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    else:
        (live / source).write_text('export HERMES_AURORA_PRIMARY="1"\n')
    inbox = store.Inbox(home=live)
    con = inbox._side()
    try:
        assert not isinstance(con, sqlite3.Connection)
        with pytest.raises(storage.OperationalError):
            con.execute('SELECT * FROM items')
        assert not inbox.path.exists()
        assert inbox.exists()  # Availability is logical, not a legacy-file existence gate.
    finally:
        con.close()


def test_explicit_disposable_path_stays_sqlite(live, monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    inbox = store.Inbox(home=tmp_path / 'fixture')
    with pytest.raises(storage.OperationalError, match='canonical home'):
        inbox._side()
    assert not inbox.path.exists()



def test_configured_profiles_route_without_legacy_file(live, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    other = live / 'profiles' / 'alpha'
    other.mkdir(parents=True)
    inbox = store.Inbox.for_home(other)
    con = inbox._side()
    try:
        assert not isinstance(con, sqlite3.Connection)
        assert inbox.exists()
        assert not inbox.path.exists()
    finally:
        con.close()


def test_atomic_sends_one_stateless_batch_without_sqlite(live, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    class Sessions:
        _aurora_primary = True
        def close(self):
            pass
    inbox = store.Inbox(home=live, db_factory=Sessions)
    bridge = inbox._pg_bridge()
    calls = []
    def post(self, path, payload):
        calls.append((path, payload))
        assert '/tx/' not in path
        return {'results': [{'columns': ['locked'], 'rows': [[True]], 'rowcount': 1}] * len(payload['statements'])}
    monkeypatch.setattr(bridge.Connection, '_post', post)
    with inbox._atomic() as (conn, db):
        assert isinstance(conn, bridge.Connection)
        conn.execute('SELECT * FROM inbox.items')
        conn.execute("UPDATE inbox.items SET state='archived' WHERE session_id='s'")
    writes = [p for _, p in calls if len(p['statements']) > 1]
    assert len(writes) == 1, calls  # the buffered write is ONE atomic stateless /exec batch
    assert 'pg_advisory_xact_lock' in writes[0]['statements'][0]['sql']
    assert 'UPDATE items' in writes[0]['statements'][1]['sql']
    assert not any('/tx/' in path for path, _ in calls)
    assert not inbox.path.exists()


def test_remote_profiles_discovered_without_sqlite(live, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    (live / 'profiles' / 'alpha').mkdir(parents=True)
    assert ('alpha', live / 'profiles' / 'alpha') in store.profile_homes(live)


def test_watch_uses_sse_not_cp_watermarks(live, monkeypatch):
    import asyncio
    import io
    import contextvars
    import threading
    from types import SimpleNamespace
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    spec = importlib.util.spec_from_file_location('_pg_inbox_dashboard', HERE / 'dashboard/plugin_api.py')
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    monkeypatch.setattr(api, '_store', lambda: store)
    bridge = store.Inbox._pg_bridge()
    def forbidden(*args, **kwargs):
        pytest.fail('SSE watcher must not read CP watermarks, asks or local signatures')
    monkeypatch.setattr(bridge, 'open_connection', forbidden)
    monkeypatch.setattr(api, '_all_asks', forbidden)
    monkeypatch.setattr(api, '_signature', forbidden)
    # Real transport/decoder, held open without any timed CP reads.
    events = api._load_mtime_module(HERE.parent / 'session-panel/aurora_events.py', '_inbox_test_events')
    scope = contextvars.ContextVar('inbox_scope', default='wrong')
    sent, streams, configs = [], [], []
    ready = threading.Event()
    def factory(config, callback):
        configs.append(config)
        stream = events.EventStream(*config, callback)
        def opener(req, timeout):
            ready.set()
            stream.stop.wait(2)
            return SimpleNamespace()  # not entered after test closes stream
        stream.opener = opener
        streams.append(stream)
        return stream
    monkeypatch.setattr(api, '_event_stream', factory)
    watcher = api._watch()
    watcher._emit = lambda payload: sent.append((scope.get(), payload, dict(api._ITEMS_CACHE)))
    token = scope.set('root')
    try:
        watcher.start()
        watcher.start()  # one stream, even with concurrent/repeated /items
    finally:
        scope.reset(token)
    try:
        assert ready.wait(2)
        assert len(streams) == 1
        assert configs == [('http://127.0.0.1:1', 'fixture-token')]
        stream = streams[0]
        # All subscribed topics and retention-gap resync invalidate before push.
        for n, topic in enumerate(('cards', 'lanes', 'workers', 'sessions', None), 1):
            api._ITEMS_CACHE[('home', 'default')] = (0, {'items': ['stale']})
            frame = ('event: resync' if topic is None else 'event: change')
            import json
            stream.consume(io.BytesIO((frame + '\nid: ' + str(n) + '\ndata: ' +
                json.dumps({'topic': topic, 'entity_id': 'untrusted-hint'}) + '\n\n').encode()))
            assert stream.cursor == str(n)
            assert sent[-1] == ('root', {'feed': api.FEED_ID, 'seq': n},
                                {('home', 'default'): (0, {'items': ['stale']})})
            assert ('home', 'default') in api._ITEMS_DIRTY
        asyncio.run(api._changed())  # API write is immediate, not watermark-driven
        assert sent[-1][1]['seq'] == 6
        assert watcher.check(settle=True) is False  # no redundant CP background lane
    finally:
        watcher.close()
        watcher.thread.join(3)
        assert not watcher.thread.is_alive()


def test_sse_failed_delivery_does_not_commit_cursor(live, monkeypatch):
    import io
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    spec = importlib.util.spec_from_file_location('_pg_inbox_failed_push', HERE / 'dashboard/plugin_api.py')
    assert spec is not None and spec.loader is not None
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    def fail(payload):
        raise RuntimeError('broadcast unavailable')
    watcher = api._Watch(emit=fail)
    stream = api._event_stream(('http://127.0.0.1:1', 'fixture-token'), watcher.notify)
    with pytest.raises(RuntimeError, match='broadcast unavailable'):
        stream.consume(io.BytesIO(b'event: change\nid: 7\ndata: {"topic":"cards"}\n\n'))
    assert stream.cursor is None
    assert not stream.healthy


def test_sse_reconnect_replays_cursor_and_resync_in_captured_scope(live, monkeypatch):
    import io
    import contextvars
    import urllib.parse
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    spec = importlib.util.spec_from_file_location('_pg_inbox_replay', HERE / 'dashboard/plugin_api.py')
    assert spec is not None and spec.loader is not None
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    scope = contextvars.ContextVar('scope', default='wrong')
    requests, sent = [], []
    w = api._Watch(emit=lambda payload: sent.append((scope.get(), dict(api._ITEMS_CACHE))))
    token = scope.set('named')
    w.ctx = contextvars.copy_context()
    scope.reset(token)
    stream = api._event_stream(('http://127.0.0.1:1', 'fixture-token'), w.notify)
    class Response(io.BytesIO):
        headers = {'Content-Type': 'text/event-stream'}
    def opener(req, timeout):
        requests.append(req)
        api._ITEMS_CACHE[('home', 'named')] = (0, {'items': ['old']})
        if len(requests) == 1:
            return Response(b'event: change\nid: 19\ndata: {"topic":"cards"}\n\n')
        return Response(b'event: resync\nid: 27\ndata: {}\n\n')
    class Stop:
        def is_set(self):
            return False
        def wait(self, delay):
            return len(requests) == 2
    stream.opener, stream.stop = opener, Stop()
    stream.run()  # EOF/reconnect, without real sleeps or mocked consume callbacks
    assert stream.cursor == '27'
    assert sent == [('named', {('home', 'named'): (0, {'items': ['old']})})] * 2
    assert ('home', 'named') in api._ITEMS_DIRTY
    assert requests[1].get_header('Last-event-id') == '19'
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(requests[1].full_url).query)
    assert params == {'cursor': ['19'], 'topics': ['cards,lanes,workers,sessions,inbox']}


def test_postwrite_push_failure_preserves_completed_write(live, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location('_inbox_write_push_failure', HERE / 'dashboard/plugin_api.py')
    assert spec is not None and spec.loader is not None
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    def fail():
        raise RuntimeError('offline broadcast')
    api.WATCHES[live] = SimpleNamespace(thread=object(), check=fail)
    api._ITEMS_CACHE[('home', 'default')] = (0, {'items': ['stale']})
    asyncio.run(api._changed())
    assert not api._ITEMS_CACHE


def test_no_primary_refuses_sqlite(live):
    inbox = store.Inbox(home=live)
    with pytest.raises(storage.OperationalError, match='Aurora primary is required'):
        inbox._side()
    assert not inbox.path.exists()


def test_concurrent_pg_bridge_and_routing_loads_never_expose_partial_modules(live, monkeypatch):
    """Concurrent ThreadPoolExecutor callers (_gather_items_payload) must wait for _load() exec_module."""
    import concurrent.futures
    import sys

    routing_spec = importlib.util.spec_from_file_location('_inbox_routing_test', HERE / 'routing.py')
    routing = importlib.util.module_from_spec(routing_spec)
    routing_spec.loader.exec_module(routing)

    bridge_path = HERE / 'pg_bridge.py'
    mtime = bridge_path.stat().st_mtime_ns
    keys = (
        f"_inbox_cp_dbapi_{(HERE / 'dbapi.py').stat().st_mtime_ns}",
        f"_inbox_cp_guard_{(HERE.parent / 'aurora_cp.py').stat().st_mtime_ns}",
        f"_hermes_inbox_pg_bridge_{mtime}",
        f"_inbox_routing_bridge_{mtime}",
    )
    for key in keys:
        sys.modules.pop(key, None)

    def worker(i):
        if i % 2 == 0:
            m = store.Inbox._pg_bridge()
            assert hasattr(m, 'Connection') and hasattr(m._base, 'CPPostgresConnection')
            return 'bridge'
        with pytest.raises(storage.OperationalError, match='Aurora primary is required'):
            routing.project_path(live)
        rb = sys.modules[f"_inbox_routing_bridge_{mtime}"]
        assert hasattr(rb, 'project_connection') and not getattr(rb, '_hermes_loading', False)
        return 'routing'

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(worker, i) for i in range(16)]
        results = [f.result() for f in futures]
    assert results.count('bridge') == 8 and results.count('routing') == 8

