"""Typed display reads must not start interactive SQL transactions."""
import importlib.util
import io
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

spec = importlib.util.spec_from_file_location('_inbox_typed_test', Path(__file__).resolve().parents[1] / 'store.py')
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


@pytest.fixture
def bridge(monkeypatch):
    mod = store.Inbox._pg_bridge()
    monkeypatch.setattr(mod._guard, 'pytest_live_aurora_blocked', lambda: True)
    return mod


def test_paginated_typed_display_and_get(bridge, monkeypatch, tmp_path):
    calls = []
    rows = [dict(session_id='a', updated_at=1, title='first'),
            dict(session_id='b', updated_at=5, title='latest')]
    def open_(req, timeout):
        calls.append(req)
        assert req.method == 'GET' and req.data is None
        assert req.get_header('Authorization') == 'Bearer fixture'
        query = parse_qs(urlsplit(req.full_url).query)
        assert query['namespace'] == ['host:profile']
        if urlsplit(req.full_url).path.endswith('/items'):
            assert query['state'] == ['open']
            result = {'items': [rows[1]], 'next_after': None} if 'after' in query else {
                'items': [rows[0]], 'next_after': 'a'}
        else:
            result = rows[0]
        return io.BytesIO(json.dumps(result).encode())
    monkeypatch.setattr(bridge.urllib.request, 'urlopen', open_)
    monkeypatch.setattr(bridge.Connection, '_post', lambda *a: pytest.fail('SQL is forbidden'))
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'host:profile')
    inbox = store.Inbox(home=tmp_path)
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    monkeypatch.setattr(inbox, '_side', lambda: conn)
    class Sessions:
        def get_session(self, sid):
            return {'hidden': True, 'archived': False, 'last_read_at': 0}
        def close(self):
            pass
    monkeypatch.setattr(inbox, '_reader', Sessions)
    # list() closes its connection, just as the original DBAPI implementation did.
    assert [r['session_id'] for r in inbox.list()] == ['b', 'a']
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'host:profile')
    assert inbox.get('a') == rows[0]
    assert len(calls) == 3


def test_empty_list_does_not_open_sessions(bridge, monkeypatch, tmp_path):
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'ns')
    monkeypatch.setattr(conn, '_get', lambda *a, **kw: {'items': [], 'next_after': None})
    inbox = store.Inbox(home=tmp_path)
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    monkeypatch.setattr(inbox, '_side', lambda: conn)
    monkeypatch.setattr(inbox, '_reader', lambda: pytest.fail('empty list opened sessions'))
    assert inbox.list() == []


@pytest.mark.parametrize('status', [404, 403, 500])
def test_get_only_404_is_absence(bridge, monkeypatch, status):
    def fail(req, timeout):
        raise HTTPError(req.full_url, status, 'fixture', {}, io.BytesIO(b'{}'))
    monkeypatch.setattr(bridge.urllib.request, 'urlopen', fail)
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'ns')
    if status == 404:
        assert conn.get_item('missing') is None
    else:
        with pytest.raises(bridge.storage.OperationalError):
            conn.get_item('missing')
    with pytest.raises(bridge.storage.OperationalError):
        conn.list_items()  # A missing list endpoint is never an empty Inbox.


@pytest.mark.parametrize('page', [
    {}, {'items': [], 'next_after': 'a'},
    {'items': [{'session_id': 'a', 'updated_at': 1}], 'next_after': 'wrong'},
    {'items': [{'session_id': 'a', 'updated_at': 1}], 'next_after': 'a'},
])
def test_invalid_or_nonadvancing_pages_fail_closed(bridge, monkeypatch, page):
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'ns')
    monkeypatch.setattr(conn, '_get', lambda *a, **kw: page)
    with pytest.raises(bridge.storage.OperationalError):
        conn.list_items()


def test_transaction_closed_and_live_test_guards(bridge, monkeypatch):
    monkeypatch.setattr(bridge.urllib.request, 'urlopen', lambda *a, **kw: pytest.fail('transport reached'))
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'ns')
    conn._pending = []
    with pytest.raises(bridge.storage.ProgrammingError):
        conn.list_items()
    conn._pending = None
    conn._closed = True
    with pytest.raises(bridge.storage.ProgrammingError):
        conn.get_item('a')
    conn._closed = False
    conn.base_url = 'https://example.com'
    with pytest.raises(bridge.storage.OperationalError, match='live Aurora access blocked'):
        conn.get_item('a')


def test_display_metadata_is_one_read_only_batch(bridge, monkeypatch):
    posts = []
    def post(self, path, payload):
        posts.append((path, payload))
        return {'results': [
            {'columns': ['session_id', 'updated_at'], 'rows': [['a', 1]], 'rowcount': 1},
            {'columns': ['target_key', 'session_id', 'updated_at'], 'rows': [['k', 'd', 2], [None, 'a', 1]], 'rowcount': 2},
        ]}
    monkeypatch.setattr(bridge.Connection, '_post', post)
    conn = bridge.Connection('http://127.0.0.1:1', 'fixture', 'ns')
    with pytest.raises(bridge.storage.ProgrammingError):
        conn.display_metadata()  # writers/transaction snapshots never use the display batch
    conn.read_only = True
    items, metadata = conn.display_metadata()
    assert len(posts) == 1 and posts[0][1]['read_only'] is True and len(posts[0][1]['statements']) == 2
    assert [r['session_id'] for r in items] == ['a']
    assert [tuple(r) for r in metadata] == [('k', 'd', 2), (None, 'a', 1)]


def test_display_batch_failure_falls_back_to_independent_reads(bridge, monkeypatch, tmp_path):
    """A failed shared batch must not hide open cards that the separate reads can still return."""
    inbox = store.Inbox(home=tmp_path)
    class Side:
        def display_metadata(self):
            raise RuntimeError('batch timeout')
        def list_items(self):
            return [dict(session_id='a', updated_at=1)]
        def execute(self, sql):
            raise RuntimeError('discussions unavailable')
        def close(self):
            pass
    seen = []
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', lambda *a, **k: Side())
    monkeypatch.setattr(store.routing_module(), 'project_path', lambda *a: None)
    monkeypatch.setattr(inbox, '_reader', lambda **kw: seen.append(kw) or (_ for _ in ()).throw(RuntimeError('stop')))
    inbox.display_snapshot()
    assert seen == [{'preflight': False}]  # rows survived the batch failure; display skips the preflight


@pytest.mark.parametrize('items_fail,social_fail', [(False, False), (True, False), (False, True)])
def test_display_items_and_social_overlap_with_owned_handles(bridge, monkeypatch, tmp_path,
                                                             items_fail, social_fail):
    import contextvars
    import threading
    marker = contextvars.ContextVar('display_fixture', default='missing')
    marker.set('request')
    rendezvous = threading.Barrier(2)
    handles = []
    class Reader:
        def __init__(self):
            self.owner = threading.get_ident()
            self.closed = False
        def close(self):
            assert self.owner == threading.get_ident()
            self.closed = True
    def reader(**kw):
        assert kw == {'preflight': False}
        r = Reader()
        handles.append(r)
        return r
    class Side:
        closed = False
        def display_metadata(self):
            return ([{'session_id': 'a'}], [('key', 'discussion', 1)])
        def close(self):
            self.closed = True
    side = Side()
    inbox = store.Inbox(home=tmp_path)
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', lambda *a, **k: side)
    monkeypatch.setattr(store.routing_module(), 'project_path', lambda *a: '/workspace/pr')
    monkeypatch.setattr(inbox, '_reader', reader)
    def component(db, fail):
        assert marker.get() == 'request'
        assert db.owner == threading.get_ident() and not db.closed
        rendezvous.wait(timeout=2)  # serialized implementation cannot pass
        if fail:
            raise RuntimeError('component unavailable')
    def items(side, db, rows):
        component(db, items_fail)
        return rows
    def social(**kw):
        assert kw['_tracked_ids'] == {'discussion'}
        component(kw['_db'], social_fail)
        return [{'session_id': 'social'}]
    monkeypatch.setattr(inbox, '_open_items', items)
    monkeypatch.setattr(inbox, 'social_sessions', social)
    out = inbox.display_snapshot()
    assert out == {'items': [] if items_fail else [{'session_id': 'a'}],
                   'social_sessions': [] if social_fail else [{'session_id': 'social'}],
                   'discussions': {'key': 'discussion'}}
    assert len(handles) == 2 and all(r.closed for r in handles) and side.closed
