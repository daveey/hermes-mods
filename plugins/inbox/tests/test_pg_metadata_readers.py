"""Metadata readers select CP even with absent or stale legacy files."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import json
import sqlite3
from sqlite_fixture import _SCHEMA
import pytest

spec = importlib.util.spec_from_file_location('_inbox_metadata_reader_test', Path(__file__).resolve().parents[1] / 'store.py')
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('reader', ['list', 'get', 'social'])
def test_discussion_and_social_metadata_use_selected_reader(tmp_path, monkeypatch, legacy, reader):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    inbox = store.Inbox(home=home, read_factory=lambda: Sessions())
    if legacy:
        inbox.path.parent.mkdir()
        with sqlite3.connect(inbox.path) as db:
            db.executescript(_SCHEMA)
            db.execute("INSERT INTO discussions VALUES ('card', 'stale', 'old', 1, 1, NULL)")
    remote_path = tmp_path / 'remote-fixture.sqlite'
    pending = {'nonce': 'pending-test', 'action': 'send', 'text': 'hello'}
    with sqlite3.connect(remote_path) as db:
        db.executescript(_SCHEMA)
        db.execute('INSERT INTO discussions VALUES (?, ?, ?, ?, ?, ?)', ('card', 'tracked-discussion', 'current', 1, 2, json.dumps(pending)))
        db.execute("INSERT INTO items(session_id, key, title, accept_prompt, created_at, updated_at) VALUES ('tracked-item', 'item', 'current', 'accept', 1, 1)")
    calls = []
    def selected(home_arg, **kwargs):
        assert home_arg == home
        calls.append(kwargs)
        return sqlite3.connect(remote_path)
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', selected)
    monkeypatch.setattr(store.routing_module(), 'project_path', lambda *a: '/social')
    if reader == 'list':
        assert inbox.list_discussions() == {'card': 'tracked-discussion'}
    elif reader == 'get':
        discussion = inbox.get_discussion('card')
        assert discussion['session_id'] == 'tracked-discussion'
        assert discussion['title'] == 'current'
        assert discussion['pending_action'] == pending
    else:
        assert inbox.social_sessions() == []
    assert len(calls) == 1
    assert inbox.path.exists() is legacy


class Sessions:
    def list_sessions_rich(self, **kwargs):
        return [dict(id=sid, source='cli', title='Social draft', cwd='/social', created_at=1, ended_at=None)
                for sid in ('tracked-item', 'tracked-discussion')]
    def get_session(self, sid):
        return {'id': sid, 'title': 'current', 'archived': False}
    def get_messages(self, sid):
        return []
    def close(self):
        pass

def test_display_snapshot_shares_profile_reads(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    calls = {'metadata': 0, 'sessions': 0, 'rich': 0, 'closed': 0, 'project': 0}
    class DisplaySessions(Sessions):
        def get_session(self, sid):
            return dict(id=sid, hidden=True, archived=False)
        def list_sessions_rich(self, **kwargs):
            calls['rich'] += 1
            return super().list_sessions_rich(**kwargs) + [
                dict(id='draft', source='desktop', title='Draft tweet', cwd='/social', message_count=1)]
        def close(self):
            calls['closed'] += 1
    def reader():
        calls['sessions'] += 1
        return DisplaySessions()
    inbox = store.Inbox(home=home, read_factory=reader)
    remote = tmp_path / 'remote.sqlite'
    with sqlite3.connect(remote) as db:
        db.executescript(_SCHEMA)
        db.execute("INSERT INTO items(session_id, key, title, accept_prompt, created_at, updated_at) VALUES ('tracked-item', 'item', 'current', 'accept', 1, 1)")
        db.execute("INSERT INTO discussions VALUES ('card', 'tracked-discussion', 'thread', 1, 1, NULL)")
    def metadata(*a, **kw):
        calls['metadata'] += 1
        db = sqlite3.connect(remote)
        db.row_factory = sqlite3.Row
        return db
    def project(*a):
        calls['project'] += 1
        return '/social'
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', metadata)
    monkeypatch.setattr(store.routing_module(), 'project_path', project)
    data = inbox.display_snapshot()
    assert [r['session_id'] for r in data['items']] == ['tracked-item']
    assert [r['session_id'] for r in data['social_sessions']] == ['draft']
    assert data['discussions'] == {'card': 'tracked-discussion'}
    # Components overlap with independently owned handles; metadata/project
    # remain one read per profile and every acquired handle is closed.
    assert calls == dict(metadata=1, sessions=2, rich=1, closed=2, project=1)


def test_display_project_read_overlaps_metadata_in_request_context(tmp_path, monkeypatch):
    import threading
    import contextvars
    scope = contextvars.ContextVar('display_scope', default='wrong')
    entered, metadata_started = threading.Event(), threading.Event()
    observations = []
    inbox = store.Inbox(home=tmp_path)
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    def project(*args):
        entered.set()
        observations.append(('project', scope.get(), metadata_started.wait(2)))
        return None
    def metadata(*args, **kwargs):
        overlapped = entered.wait(2)
        metadata_started.set()
        observations.append(('metadata', scope.get(), overlapped))
        return db
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', metadata)
    monkeypatch.setattr(store.routing_module(), 'project_path', project)
    token = scope.set('named')
    try:
        assert inbox.display_snapshot() == dict(items=[], social_sessions=[], discussions={})
    finally:
        scope.reset(token)
    assert sorted(observations) == [('metadata', 'named', True), ('project', 'named', True)]


@pytest.mark.parametrize('acquisition_failure', [False, True])
def test_display_metadata_refusal_joins_project_work(tmp_path, monkeypatch, acquisition_failure):
    inbox = store.Inbox(home=tmp_path)
    joined = []
    class Future:
        def result(self):
            joined.append(True)
            return '/project'
    class Pool:
        def submit(self, *args):
            return Future()
    class Side:
        def execute(self, *args):
            raise RuntimeError('refused')
        def close(self):
            pass
    original = store._load_mtime_module
    monkeypatch.setattr(store, '_load_mtime_module', lambda path, name:
                        SimpleNamespace(get=lambda *args: Pool()) if name == '_inbox_display_pools' else original(path, name))
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    def read(*args, **kwargs):
        if acquisition_failure:
            raise RuntimeError('connection refused')
        return Side()
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', read)
    if acquisition_failure:
        with pytest.raises(RuntimeError, match='connection refused'):
            inbox.display_snapshot()
    else:
        assert inbox.display_snapshot() == dict(items=[], social_sessions=[], discussions={})
    assert joined


def test_empty_display_snapshot_does_not_open_sessions(tmp_path, monkeypatch):
    inbox = store.Inbox(home=tmp_path, read_factory=lambda: pytest.fail('empty profile opened sessions'))
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript(_SCHEMA)
    monkeypatch.setattr(inbox, 'exists', lambda: True)
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', lambda *a, **kw: db)
    monkeypatch.setattr(store.routing_module(), 'project_path', lambda *a: None)
    assert inbox.display_snapshot() == dict(items=[], social_sessions=[], discussions={})


def test_social_sessions_pushes_compact_rows_and_excluded_sources(tmp_path, monkeypatch):
    captured = {}

    class RecordingSessions(Sessions):
        def list_sessions_rich(self, **kwargs):
            captured.update(kwargs)
            return [dict(id='draft', source='desktop', title='Draft tweet', cwd='/social', message_count=1)]

    inbox = store.Inbox(home=tmp_path, read_factory=RecordingSessions)
    monkeypatch.setattr(inbox, 'exists', lambda: False)
    monkeypatch.setattr(store.routing_module(), 'project_path', lambda *a: '/social')
    rows = inbox.social_sessions()
    assert [r['session_id'] for r in rows] == ['draft']
    assert captured['compact_rows'] is True
    assert captured['include_children'] is False
    assert captured['include_subagents'] is False
    assert 'cron' in captured['exclude_sources']
    assert set(captured['exclude_sources']) == set(store._NON_INTERACTIVE_SOCIAL_SOURCES)
