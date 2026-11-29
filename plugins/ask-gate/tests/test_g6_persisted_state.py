"""G6: persisted publication ownership, empty/unknown and collision contract."""
import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]

def load(name):
    spec = importlib.util.spec_from_file_location('g6_' + HERE.name.replace('-', '_') + '_' + name, HERE / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def state(profile='default', unknown=False):
    return {'version': 2, 'identity': {'gateway': 'own', 'profile': profile, 'lineage': 'root', 'tip': 'tip'},
            'rev': 71, 'computed_at': 1, 'header': {'status': 'waiting'},
            'session': {'mode': 'idle', 'processes': [], 'subagents': []},
            'cards': {}, 'asks': [], 'next_change_at': None, 'sources': {name: {'coverage': 'unknown' if unknown else 'complete'} for name in ('cards', 'controls', 'turn', 'subagents', 'processes', 'goals')}}


def publish(path, obj):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('CREATE TABLE IF NOT EXISTS session_state (lineage TEXT, rev INTEGER, body TEXT, next_change_at REAL)')
        conn.execute('CREATE TABLE IF NOT EXISTS session_state_alias (session_id TEXT, lineage TEXT)')
        conn.execute('DELETE FROM session_state')
        conn.execute('DELETE FROM session_state_alias')
        conn.execute('INSERT INTO session_state VALUES (?, ?, ?, ?)', ('root', obj['rev'], json.dumps(obj), obj.get('next_change_at')))
        conn.execute('INSERT INTO session_state_alias VALUES (?, ?)', ('tip', 'root'))


def cards(obj):
    for key, owner, red in [('default/t_12345678', 'own', True), ('other/default/default/t_12345678', 'other', False)]:
        obj['cards'][key] = {'id': 't_12345678', 'key': key, 'board': 'default', 'gateway': owner,
                             'title': owner, 'lifecycle': 'blocked', 'blocked_on': 'human' if red else 'card',
                             'red': red, 'linked': True, 'source': {'freshness': 'live'}, 'view': {}}
    obj['asks'] = [{'id': 'request', 'card': 'default/t_12345678', 'question': 'Choose a scope',
                    'state': 'open', 'choices': [{'label': 'A'}, {'label': 'B'}]}]
    return obj


def test_persisted_scope_alias_and_no_consumer_expiry(tmp_path):
    reader = load('persisted_state')
    path = tmp_path / 'state.db'
    obj = state()
    publish(path, obj)
    assert reader.read_states(path, 'tip') == [obj]
    assert reader.read_states(path, 'absent') == []
    assert reader.known(obj)  # computed_at=1 must never cause a consumer TTL expiry
    assert reader.read_states(path, 'tip')[0]['rev'] == 71


def test_missing_corrupt_profile_and_unknown_are_not_known_empty(tmp_path):
    reader = load('persisted_state')
    path = tmp_path / 'state.db'
    with pytest.raises(sqlite3.Error):
        reader.read_states(path, 'tip')
    assert not path.exists()  # mode=ro never initializes a producer database
    publish(path, state(profile='other'))
    with pytest.raises(ValueError, match='owner'):
        reader.read_states(path, 'tip')
    publish(path, state(unknown=True))
    assert not reader.known(reader.read_states(path, 'tip')[0])
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE session_state SET body='bad'")
    with pytest.raises(ValueError):
        reader.read_states(path)


def test_equal_ids_keep_remote_owner_and_revision(tmp_path):
    reader = load('persisted_state')
    path = tmp_path / 'state.db'
    publish(path, cards(state()))
    rows = list(reader.card_rows(reader.read_states(path, 'tip')[0]))
    assert len(rows) == 2 and len({r['key'] for r in rows}) == 2
    assert [r['remote'] for r in rows] == [False, True]
    assert {r['session_state_rev'] for r in rows} == {71}
    assert rows[0]['human_request']['action'] == 'Choose a scope'
    assert rows[1]['human_request'] is None


def test_g6_named_consumer_uses_publication(tmp_path, monkeypatch):
    path = tmp_path / 'state.db'
    obj = cards(state())
    publish(path, obj)
    if HERE.name == 'ask-gate':
        mod = load('core')
        monkeypatch.setattr(mod, 'home', lambda: tmp_path)
        rows, complete = mod.linked_state('tip')
        assert complete and len(rows) == 2
        assert [r['key'] for r in mod.waiting_on_david(rows)] == ['default/t_12345678']
        assert mod.card_status(['t_12345678']) == {}  # no bare-id owner collision fallback
        assert mod.card_status(['other/default/default/t_12345678'])['other/default/default/t_12345678']['remote']
        monkeypatch.setattr(mod, 'hub_replica', lambda *a: pytest.fail('status replica read'), raising=False)
        assert 'rev 71' in mod.render_cards(rows)
        assert mod.linked_state('absent') == ([], False)
    elif HERE.name == 'coach':
        mod = load('reply_check')
        monkeypatch.setattr(mod, '_hermes_home', lambda: tmp_path)
        asks = mod.session_human_asks('tip')
        assert len(asks) == 1 and asks[0]['id'] == 'default/t_12345678'
        assert asks[0]['session_state_rev'] == 71
        assert asks[0]['choices'] == ['A', 'B']
        with pytest.raises(RuntimeError, match='unknown'):
            mod.session_human_asks('absent')
    else:
        mod = load('scan')
        src = object.__new__(mod.Sources)
        src.readers = type('Readers', (), {'state_db': lambda self: path})()
        assert src.outcome_rows() == [obj]
        assert src.chat_obligations('tip')
        with pytest.raises(RuntimeError, match='unknown'):
            src.chat_obligations('absent')


def test_g6_empty_then_unknown_never_falls_back(tmp_path, monkeypatch):
    path = tmp_path / 'state.db'
    publish(path, state())
    if HERE.name == 'ask-gate':
        mod = load('core')
        monkeypatch.setattr(mod, 'home', lambda: tmp_path)
        monkeypatch.setattr(mod, 'boards', lambda: pytest.fail('raw-board status fallback'))
        assert mod.linked_state('tip') == ([], True)
        assert mod.l1_block('tip', None) is None
        publish(path, state(unknown=True))
        assert mod.linked_state('tip') == ([], False)
        assert 'coverage unknown' in mod.l1_block('tip', None)
    elif HERE.name == 'coach':
        mod = load('reply_check')
        monkeypatch.setattr(mod, '_hermes_home', lambda: tmp_path)
        assert mod.session_human_asks('tip') == []
        publish(path, state(unknown=True))
        with pytest.raises(RuntimeError):
            mod.session_human_asks('tip')
    else:
        mod = load('scan')
        src = object.__new__(mod.Sources)
        src.readers = type('Readers', (), {'state_db': lambda self: path})()
        assert not src.chat_obligations('tip')
        publish(path, state(unknown=True))
        with pytest.raises(RuntimeError):
            src.chat_obligations('tip')
