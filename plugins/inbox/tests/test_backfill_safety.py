"""Regression contract for fenced, immutable-source backfills (no network)."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import pytest

spec = importlib.util.spec_from_file_location('_inbox_safety_migration', Path(__file__).resolve().parents[1] / 'migrate_to_pg.py')
migration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = migration
spec.loader.exec_module(migration)
DDL = 'CREATE TABLE items(session_id TEXT PRIMARY KEY, title TEXT, key TEXT, created_at REAL, updated_at REAL, state TEXT)'


def create_schema(db):
    db.execute(DDL)
    for table, keys in migration.TABLE_KEYS.items():
        if table != 'items':
            db.execute(f'CREATE TABLE {table} (' + ','.join('"' + key + '" TEXT' for key in keys) + ')')


class Remote:
    namespace = 'fixture'
    def __init__(self):
        self.db = sqlite3.connect(':memory:')
        create_schema(self.db)
    def begin(self):
        self.db.execute('BEGIN')
    def execute(self, *args):
        return self.db.execute(*args)
    def executemany(self, *args):
        return self.db.executemany(*args)
    def commit(self):
        self.db.commit()
    def rollback(self):
        self.db.rollback()
    def close(self):
        self.db.rollback()


@pytest.fixture
def pair(tmp_path, monkeypatch):
    path = tmp_path / 'inbox' / 'inbox.db'
    path.parent.mkdir()
    source = sqlite3.connect(path)
    create_schema(source)
    source.executemany('INSERT INTO items VALUES (?,?,?,?,?,?)', [
        ('one', 'old', 'same', 1, 1, 'open'), ('two', 'second', 'same', 1, 1, 'open')])
    source.commit()
    remote = Remote()
    monkeypatch.setattr(migration.bridge, 'open_connection', lambda home: remote)
    yield tmp_path, source, remote
    source.close()
    remote.db.close()


def test_dry_run_rolls_back_and_identical_retry_is_safe(pair):
    home, source, remote = pair
    assert not migration.backfill(home)['committed']
    assert remote.execute('SELECT COUNT(*) FROM items').fetchone()[0] == 0
    assert migration.backfill(home, apply=True)['tables']['items']['inserted'] == 2
    assert migration.backfill(home, apply=True)['tables']['items']['inserted'] == 0


@pytest.mark.parametrize('change', ["UPDATE items SET title='revised',state='resolved' WHERE session_id='one'", "DELETE FROM items WHERE session_id='one'"])
def test_retry_refuses_stale_mutable_or_deleted_source(pair, change):
    home, source, remote = pair
    migration.backfill(home, apply=True)
    source.execute(change)
    source.commit()
    with pytest.raises(RuntimeError, match='differs in content or ordering'):
        migration.backfill(home, apply=True)
    assert remote.execute("SELECT title,state FROM items WHERE session_id='one'").fetchone() == ('old', 'open')


def test_partial_target_refused_instead_of_reversing_tie_order(pair):
    home, source, remote = pair
    remote.execute('INSERT INTO items VALUES (?,?,?,?,?,?)', ('two', 'second', 'same', 1, 1, 'open'))
    remote.commit()
    with pytest.raises(RuntimeError, match='differs in content or ordering'):
        migration.backfill(home, apply=True)
    assert remote.execute('SELECT session_id FROM items ORDER BY rowid').fetchall() == [('two',)]
