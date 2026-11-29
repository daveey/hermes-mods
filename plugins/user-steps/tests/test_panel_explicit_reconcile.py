"""Home-bound panel writer must mint real actions, not perpetually defer.

This local producer milestone does not certify remote acquisition or transport.
"""
import json
import sqlite3

import pytest

from test_kanban_mirror import fixture
from test_withdrawal import ROOT, load_module


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / 'explicit'
    home.mkdir()
    _, _, board, ask = fixture(home)
    SessionDB = pytest.importorskip('hermes_state').SessionDB
    state = SessionDB(db_path=home / 'state.db')
    try:
        state.create_session('session-a', source='desktop')
    finally:
        state.close()
    api = load_module('explicit_panel_reconcile_api', ROOT / 'dashboard/plugin_api.py')
    core = api._load('core')
    # Prime canonical imports before installing home resolver tripwires.
    api._load('kanban_mirror').Mirror(core, core.ActionStore(home / 'prime.sqlite3'), boards={})
    def forbidden(*args, **kwargs):
        raise AssertionError('ambient home resolution')
    monkeypatch.setattr(core, 'home', forbidden)
    monkeypatch.setattr(core, 'kanban_root', forbidden)
    return home, board, ask, api


def reconcile(world, sid='session-a', lineage=()):
    home, _, _, api = world
    return api.panel_reconcile(home, sid, lineage, install_id='a' * 32,
                               profile='named', bound=True)


def requests(world, sid='session-a', lineage=()):
    home, _, _, api = world
    return api.panel_requests(home, sid, lineage, reconcile=False,
                              install_id='a' * 32, profile='named', bound=True)


def test_bound_producer_creates_and_updates_real_canonical_action(world):
    assert requests(world) == []
    assert reconcile(world) == []
    rows = requests(world)
    assert len(rows) == 1
    assert rows[0]['owner'] == {'gatewayId': 'install:' + 'a' * 32,
                                'profile': 'named', 'storedSessionId': 'session-a'}
    assert rows[0]['state'] == 'open'
    home, board, ask, _ = world
    ask = dict(ask, action='Choose a new scope. Unblock = continue; archive = abandon.')
    with sqlite3.connect(board) as c:
        c.execute('UPDATE tasks SET human_request=?', (json.dumps(ask),))
        c.execute("INSERT INTO task_events(task_id,kind) VALUES ('t_test','blocked')")
    assert reconcile(world) == []
    after = requests(world)
    opened = [r for r in after if r['state'] == 'open']
    assert len(opened) == 1
    assert opened[0]['requestId'] != rows[0]['requestId']
    assert any(r['requestId'] == rows[0]['requestId'] and r['state'] == 'withdrawn' for r in after)
    assert 'new scope' in opened[0]['scope']['markdown']


def test_bound_source_departure_withdraws_without_command_delivery(world):
    assert reconcile(world) == []
    original = requests(world)[0]
    with sqlite3.connect(world[1]) as c:
        c.execute("UPDATE tasks SET status='done',human_request=NULL")
    assert reconcile(world) == []
    after = requests(world)
    assert len(after) == 1
    assert after[0]['requestId'] == original['requestId']
    assert after[0]['state'] == 'withdrawn'
    with sqlite3.connect(world[1]) as c:
        assert c.execute('SELECT COUNT(*) FROM task_comments').fetchone()[0] == 0


def test_bound_writer_relocates_compression_continuation(world):
    assert reconcile(world) == []
    original = requests(world)[0]
    with sqlite3.connect(world[0] / 'state.db') as c:
        c.execute("UPDATE sessions SET end_reason='compression' WHERE id='session-a'")
    from hermes_state import SessionDB
    state = SessionDB(db_path=world[0] / 'state.db')
    try:
        state.create_session('tip', parent_session_id='session-a', source='desktop')
    finally:
        state.close()
    assert reconcile(world, 'tip', ['session-a']) == []
    moved = requests(world, 'tip', ['session-a'])
    opened = [r for r in moved if r['state'] == 'open']
    assert len(opened) == 1
    assert opened[0]['owner']['storedSessionId'] == 'tip'
    # Canonical Mirror changes identity with the owner and withdraws the ancestor.
    assert original['requestId'] != opened[0]['requestId']


def test_enabled_remote_source_defers_but_does_not_suppress_local(world):
    (world[0] / 'config.yaml').write_text('kanban:\n  sync:\n    enabled: true\n    gateway: example\n')
    deferred = reconcile(world)
    assert deferred and 'remote' in str(deferred).lower()
    assert len([r for r in requests(world) if r['state'] == 'open']) == 1


def test_missing_watched_session_does_not_inherit_ancestor_authority(world):
    assert reconcile(world, 'absent', ['session-a']) == []
    assert requests(world) == []


def test_bound_memo_custody_is_not_shared_between_generations(world):
    home, _, _, api = world
    module = api._load('kanban_mirror')
    core = api._load('core')
    store = core.ActionStore(home / 'user-steps/actions.sqlite3')
    factory = api._load('bound_mirror')
    make = lambda generation: factory.create(
        core, module, home, store, install_id='a' * 32, profile='named',
        memo_scope=('life-1', generation))
    first, same, successor = make('auth-1'), make('auth-1'), make('auth-2')
    owner = core.server_owner('session-a', install_id='a' * 32, profile='named')
    assert module._owner_key(first, owner) == module._owner_key(same, owner)
    assert module._owner_key(first, owner) != module._owner_key(successor, owner)
    assert module._local_key(first, owner) != module._local_key(successor, owner)
    legacy = module.Mirror(core, store, boards={})
    assert module._owner_key(legacy, owner) == module.encoded(owner)
    assert module._owner_key(first, owner) != module._owner_key(legacy, owner)


def test_bound_local_complete_request_bytes_equal_legacy_mirror(world, monkeypatch):
    core = world[3]._load('core')
    monkeypatch.setattr(core.time, 'time', lambda: 1700000000.0)
    assert reconcile(world) == []
    actual = requests(world)
    home, _, _, api = world
    core, module = api._load('core'), api._load('kanban_mirror')
    monkeypatch.setattr(core, '_state_db', lambda: home / 'state.db')
    store = core.ActionStore(home / 'legacy-control.sqlite3')
    legacy = module.Mirror(core, store, boards=core.kanban_boards(root=home))
    monkeypatch.setattr(legacy.remote, 'reconcile', lambda owner: True)
    owner = core.server_owner('session-a', install_id='a' * 32, profile='named')
    legacy.reconcile_panel(owner)
    expected = legacy.views([owner], include_withdrawn=True)
    assert json.dumps(actual, sort_keys=True, separators=(',', ':')) == json.dumps(
        expected, sort_keys=True, separators=(',', ':'))
