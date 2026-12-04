"""Frozen source must cover a whole namespace, never repair partial state."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import pytest

spec = importlib.util.spec_from_file_location('_snapshot_migration', Path(__file__).resolve().parents[1] / 'migrate_to_pg.py')
migration = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = migration
spec.loader.exec_module(migration)


class Remote:
    namespace = 'fixture'

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.writes = 0

    def begin(self):
        self.db.execute('BEGIN')

    def execute(self, *args):
        return self.db.execute(*args)

    def executemany(self, *args):
        self.writes += 1
        return self.db.executemany(*args)

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()

    def close(self):
        self.db.close()


@pytest.fixture
def stores(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    home = tmp_path / 'home'
    source = home / 'slack-workspace/observed.sqlite'
    source.parent.mkdir(parents=True)
    target = tmp_path / 'target.sqlite'
    for path in (source, target):
        with sqlite3.connect(path) as db:
            for table, keys in migration.TABLE_KEYS.items():
                cols = ','.join('"' + k + '" TEXT' for k in keys)
                pk = ','.join('"' + k + '"' for k in keys)
                db.execute(f'CREATE TABLE {table} ({cols}, value TEXT, PRIMARY KEY ({pk}))')
                db.execute(f'INSERT INTO {table} VALUES ({",".join("?" for _ in range(len(keys)+1))})', ['key']*len(keys)+['value'])
    remotes = []
    def connect(_home):
        remote = Remote(target)
        remotes.append(remote)
        return remote
    monkeypatch.setattr(migration.bridge, 'open_connection', connect)
    return home, source, target, remotes


@pytest.mark.parametrize('table', list(migration.TABLE_KEYS))
def test_nonempty_namespace_cannot_restore_an_empty_table(stores, table):
    home, source, target, remotes = stores
    with sqlite3.connect(target) as db:
        db.execute(f'DELETE FROM {table}')
    with pytest.raises(RuntimeError, match='differs in content or ordering'):
        migration.backfill(home, apply=True)
    assert remotes[-1].writes == 0
    with sqlite3.connect(target) as db:
        assert db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0


@pytest.mark.parametrize('table', list(migration.TABLE_KEYS))
def test_absent_source_table_is_rejected_before_any_write(stores, table):
    home, source, target, remotes = stores
    with sqlite3.connect(source) as db:
        db.execute(f'DROP TABLE {table}')
    with pytest.raises(RuntimeError, match='missing source tables'):
        migration.backfill(home, apply=True)
    assert remotes[-1].writes == 0


def test_empty_namespace_import_dry_run_apply_and_exact_replay(stores):
    home, source, target, remotes = stores
    with sqlite3.connect(target) as db:
        for table in migration.TABLE_KEYS:
            db.execute(f'DELETE FROM {table}')
    dry = migration.backfill(home)
    assert all(stats['readback'] == 0 for stats in dry['tables'].values())
    assert migration.backfill(home, apply=True)['committed'] is True
    replay = migration.backfill(home, apply=True)
    assert set(replay['tables']) == set(migration.TABLE_KEYS)
    assert all(stats['inserted'] == 0 for stats in replay['tables'].values())
    assert remotes[-1].writes == 0