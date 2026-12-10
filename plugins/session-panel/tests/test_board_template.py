"""Retired schema-template contract: panel fixtures must not revive local boards.

The former template isolation/schema/replacement tests exercised a deleted
SQLite implementation, not CP readers. Current reader isolation and real core
translation are covered by test_cards_batch and test_cp_only_readers instead.
"""
import sqlite3

import pytest

core = pytest.importorskip('hermes_cli.kanban_db_connect')
import conftest


@pytest.mark.parametrize('entry', ['connect', 'init_db', 'repair_db', 'connect_closing'])
@pytest.mark.parametrize('existing', [False, True])
def test_retired_board_entrypoints_preserve_files_without_opening_sqlite(
        tmp_path, monkeypatch, entry, existing):
    path = tmp_path / 'board.db'
    sentinel = b'retired board bytes must remain untouched'
    if existing:
        path.write_bytes(sentinel)

    def forbidden(*args, **kwargs):
        pytest.fail('retired board entrypoint opened SQLite')

    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    with pytest.raises(RuntimeError, match='Local Kanban storage has been retired'):
        if entry == 'connect_closing':
            with core.connect_closing(path):
                pytest.fail('retired context manager yielded a connection')
        else:
            getattr(core, entry)(path)
    assert sorted(p.name for p in tmp_path.iterdir()) == (['board.db'] if existing else [])
    if existing:
        assert path.read_bytes() == sentinel


def test_panel_fixture_has_no_local_schema_factory():
    assert not hasattr(conftest, 'EmptyBoardTemplate')
    assert not hasattr(conftest, 'empty_board_template')
    assert not hasattr(conftest, 'empty_synced_board_template')
