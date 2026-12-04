"""Selecting a named board does not hide other current local membership."""
import contextlib
import pytest
from test_core_readers import api, kanban_db


def test_named_selection_keeps_default_membership_and_watch_inputs(api, tmp_path, monkeypatch):
    from hermes_cli.kanban_db_connect import connect
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    default = tmp_path / 'kanban.db'
    with contextlib.closing(connect(default)) as conn:
        first = kanban_db.create_task(conn, title='Default card', session_id='chat')
    metadata = kanban_db.create_board('other')
    other = type(default)(metadata['db_path'])
    with contextlib.closing(connect(other)) as conn:
        second = kanban_db.create_task(conn, title='Other card', session_id='chat')
    monkeypatch.setenv('HERMES_KANBAN_BOARD', 'other')
    assert kanban_db.get_current_board() == 'other'
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    try:
        assert dict(reader.boards()) == {'default': default, 'other': other}
        assert len(reader.boards()) == 2
        assert {row['id'] for row in reader.linked(['chat'])} == {first, second}
        assert reader.card(first, 'default')['detail']['task']['title'] == 'Default card'
        assert reader.card(second, 'other')['detail']['task']['title'] == 'Other card'
        assert {default, other} <= set(reader.watch_paths())
        changes, cursor = reader.board_changes(None)
        assert changes.full and set(cursor) == {str(default), str(other)}
    finally:
        reader.release()


def test_explicit_database_pin_does_not_expand_inventory(api, tmp_path, monkeypatch):
    from hermes_cli.kanban_db_connect import connect
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
    selected = tmp_path / 'pinned.db'
    with contextlib.closing(connect(selected)):
        pass
    with contextlib.closing(connect(tmp_path / 'kanban.db')):
        pass
    monkeypatch.setenv('HERMES_KANBAN_DB', str(selected))
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    assert reader.board_paths() == [selected]
    reader.release()
