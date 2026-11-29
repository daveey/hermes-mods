"""Qualify real consumer entrypoints against core collect -> reduce -> persist.

No handwritten SessionState objects or consumer status stubs. Core owns aliases,
coverage, asks, resolution, passive watches, and the SQLite schema.
"""
import importlib.util
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest


def _load(path, name):
    import sys
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def publication(tmp_path, monkeypatch):
    pytest.importorskip('hermes_session_state_store')
    from hermes_state import SessionDB
    from hermes_cli.kanban_db_connect import connect
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_session_activity as ksa
    from hermes_session_state_requests import register_request_provider
    from hermes_session_state_store import SessionStateStore
    import hermes_state_outcome as so
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path / 'kanban'))
    monkeypatch.setenv('HERMES_HUB_STATE', str(tmp_path / 'hub'))
    for name in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_RUN_ID', 'HERMES_KANBAN_BOARD'):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / 'kanban').mkdir()
    board = connect(tmp_path / 'kanban' / 'kanban.db')
    monkeypatch.setattr(ksa, '_hub_db_path', lambda: None)
    ksa._reset_cache_for_tests()
    so._reset_hooks_for_tests()
    dispose = register_request_provider('g6-test', lambda context: [])
    db = SessionDB(db_path=tmp_path / 'state.db')
    db.create_session('chat', source='desktop')
    store = SessionStateStore(db)
    yield tmp_path, kb, board, db, store
    store.stop()
    db.close()
    board.close()
    dispose()
    ksa._reset_cache_for_tests()
    so._reset_hooks_for_tests()


def test_core_publication_reaches_all_three_consumers(publication, monkeypatch):
    home, kb, board, db, store = publication
    tid = kb.create_task(board, title='Approve deploy', assignee='worker', session_id='chat')
    hr = {'action': 'Approve deployment?', 'why_human': 'Requires approval',
          'interaction': 'approval', 'scope': 'deploy', 'evidence': 'CI green',
          'choices': [{'label': 'Ship', 'value': 'yes'}, {'label': 'Hold', 'value': 'no'}],
          'resolved_check_dropped_at': 1700000000, 'resolved_check_drop_reason': 'resolved_check_broken'}
    assert kb.block_task(board, tid, kind='needs_input', human_request=hr)
    # Core normalizes new requests; model a later probe-retirement history update.
    import json
    board.execute('UPDATE tasks SET human_request=? WHERE id=?', (json.dumps(hr), tid))
    board.commit()
    obj = store.recompute('chat')
    from hermes_session_state_schema import validate
    assert validate(obj) == []
    key = 'default/' + tid
    assert obj['cards'][key]['red'] and obj['asks']
    plugins = Path(__file__).resolve().parents[2]
    gate = _load(plugins / 'ask-gate' / 'core.py', 'g6_actual_gate')
    monkeypatch.setattr(gate, 'home', lambda: home)
    # Raw-board evidence is retained for warning wording only.
    monkeypatch.setattr(gate, '_board_path', lambda board: home / 'kanban' / 'kanban.db')
    rows, complete = gate.linked_state('chat')
    assert complete and [r['key'] for r in gate.waiting_on_david(rows)] == [key]
    assert 'Automatic detection stopped' in gate.l1_block('chat', None)
    assert gate.card_status([key])[key]['status'] == obj['cards'][key]['lifecycle']
    assert str(obj['rev']) in gate.render_cards(rows)
    coach = _load(plugins / 'coach' / 'reply_check.py', 'g6_actual_coach')
    monkeypatch.setattr(coach, '_hermes_home', lambda: home)
    assert coach.session_human_asks('chat')[0]['id'] == key
    repair = _load(plugins / 'session-repair' / 'scan.py', 'g6_actual_repair')
    source = object.__new__(repair.Sources)
    source.readers = type('Readers', (), {'state_db': lambda self: home / 'state.db'})()
    assert source.chat_obligations('chat')
    assert source.outcome_rows()[0]['rev'] == obj['rev']
    # Genuine persisted timer-only renewal: readers must splice the schedule column.
    with closing(sqlite3.connect(home / 'state.db')) as conn, conn:
        conn.execute('UPDATE session_state SET next_change_at=12345 WHERE lineage=?', ('chat',))
    assert source.outcome_rows()[0]['next_change_at'] == 12345
    # Consumer known-empty is demonstrated only after core recomputes completion.
    board.execute("UPDATE tasks SET status='done', human_request=NULL WHERE id=?", (tid,))
    board.commit()
    from hermes_cli import kanban_session_activity as ksa
    ksa._reset_cache_for_tests()
    after = store.recompute('chat')
    assert after['rev'] > obj['rev']
    assert coach.session_human_asks('chat') == []
    assert gate.waiting_on_david(gate.linked_cards('chat')) == []
    assert not source.chat_obligations('chat')


def test_missing_source_coverage_never_certifies_empty(publication):
    home, _, _, _, store = publication
    obj = store.recompute('chat')
    reader = _load(Path(__file__).resolve().parents[1] / 'persisted_state.py', 'g6_actual_reader')
    assert reader.known(obj)
    for field in ('cards', 'controls', 'turn', 'subagents', 'processes', 'goals'):
        broken = {**obj, 'sources': {k: v for k, v in obj['sources'].items() if k != field}}
        assert not reader.known(broken)
    assert not reader.known({**obj, 'sources': {'cards': {}}})


def test_named_profile_matches_core_served_home_not_process_profile(publication, monkeypatch):
    home, _, _, _, _ = publication
    named = home / 'profiles' / 'research'
    named.mkdir(parents=True)
    monkeypatch.setenv('HERMES_HOME', str(named))
    monkeypatch.setenv('HERMES_PROFILE', 'unrelated-process-label')
    from hermes_state import SessionDB
    from hermes_session_state_store import SessionStateStore
    db = SessionDB(db_path=named / 'state.db')
    store = SessionStateStore(db)
    try:
        db.create_session('named-chat', source='desktop')
        obj = store.recompute('named-chat')
        reader = _load(Path(__file__).resolve().parents[1] / 'persisted_state.py', 'g6_named_reader')
        assert obj['identity']['profile'] == 'research'
        assert reader.read_states(named / 'state.db', 'named-chat') == [obj]
    finally:
        store.stop()
        db.close()
