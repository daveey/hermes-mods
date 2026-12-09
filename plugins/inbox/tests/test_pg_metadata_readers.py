"""Metadata readers select CP even with absent or stale legacy files."""
import importlib.util
from pathlib import Path
import json
import sqlite3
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
            db.executescript(store._SCHEMA)
            db.execute("INSERT INTO discussions VALUES ('card', 'stale', 'old', 1, 1, NULL)")
    remote_path = tmp_path / 'remote-fixture.sqlite'
    pending = {'nonce': 'pending-test', 'action': 'send', 'text': 'hello'}
    with sqlite3.connect(remote_path) as db:
        db.executescript(store._SCHEMA)
        db.execute('INSERT INTO discussions VALUES (?, ?, ?, ?, ?, ?)', ('card', 'tracked-discussion', 'current', 1, 2, json.dumps(pending)))
        db.execute("INSERT INTO items(session_id, key, title, accept_prompt, created_at, updated_at) VALUES ('tracked-item', 'item', 'current', 'accept', 1, 1)")
    calls = []
    def selected(home_arg, **kwargs):
        assert home_arg == home
        calls.append(kwargs)
        return sqlite3.connect(remote_path)
    monkeypatch.setattr(inbox._pg_bridge(), 'read_connection', selected)
    monkeypatch.setattr(store.routing_module(), 'project_path', lambda *a: '/social')
    monkeypatch.setattr(store, '_ro_connect', lambda *a, **kw: pytest.fail('metadata reader opened legacy SQLite'))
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
