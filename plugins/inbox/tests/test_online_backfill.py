"""Online retries may add keys, never silently overwrite mutable histories."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import pytest

spec = importlib.util.spec_from_file_location('_online_snapshot_fixtures', Path(__file__).with_name('test_backfill_snapshot.py'))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
stores = fixtures.stores
migration = fixtures.migration


def test_source_schema_is_fully_covered_by_importer(tmp_path, monkeypatch):
    home = tmp_path / 'schema-home'
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    conn = migration.store.Inbox(home=home)._side()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    finally:
        conn.close()
    assert tables == set(migration.TABLE_KEYS)


def test_online_additive_catchup(stores):
    home, source, target, remotes = stores
    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO unmutes VALUES ('new', 'payload')")
    report = migration.backfill(home, apply=True, online=True, quiet_seconds=0)
    assert report['tables']['unmutes']['inserted'] == 1
    assert report['data_fence']['stable'] is True
    assert migration.backfill(home, apply=True, online=True, quiet_seconds=0)['tables']['unmutes']['inserted'] == 0


def test_online_mutable_overlap_refuses_before_dml(stores):
    home, source, target, remotes = stores
    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO handled_archives VALUES ('new', 'payload')")
        db.execute("UPDATE unmutes SET value='changed'")
    with pytest.raises(RuntimeError, match='overlapping key differs'):
        migration.backfill(home, apply=True, online=True, quiet_seconds=0)
    assert remotes[-1].writes == 0


def test_source_write_during_copy_rolls_back(stores, monkeypatch):
    home, source, target, remotes = stores
    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO unmutes VALUES ('new', 'payload')")
    original = fixtures.Remote.executemany
    def racing_copy(remote, *args):
        result = original(remote, *args)
        # A write in WAL mode succeeds while the migration holds a read snapshot.
        with sqlite3.connect(source) as db:
            db.execute("INSERT OR REPLACE INTO unmutes VALUES ('racing', 'write')")
        return result
    # WAL is established before the fingerprint to avoid a fixture-only timeout.
    with sqlite3.connect(source) as db:
        db.execute('PRAGMA journal_mode=WAL')
    monkeypatch.setattr(fixtures.Remote, 'executemany', racing_copy)
    with pytest.raises(RuntimeError, match='source changed'):
        migration.backfill(home, apply=True, online=True, quiet_seconds=0)
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT COUNT(*) FROM unmutes WHERE poster='new'").fetchone()[0] == 0


def test_online_items_prefix_preserves_order(stores):
    home, source, target, remotes = stores
    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO items VALUES ('later', 'payload')")
    report = migration.backfill(home, apply=True, online=True, quiet_seconds=0)
    assert report['tables']['items']['inserted'] == 1
    with sqlite3.connect(target) as db:
        assert [r[0] for r in db.execute('SELECT session_id FROM items ORDER BY rowid')] == ['key','later']


def test_online_items_hole_is_refused_before_dml(stores):
    home, source, target, remotes = stores
    with sqlite3.connect(source) as db:
        db.execute("INSERT INTO items VALUES ('later', 'payload')")
    with sqlite3.connect(target) as db:
        db.execute('DELETE FROM items')
        db.execute("INSERT INTO items VALUES ('later', 'payload')")
    with pytest.raises(RuntimeError, match='ordered source prefix'):
        migration.backfill(home, apply=True, online=True, quiet_seconds=0)
    assert remotes[-1].writes == 0


def test_quiet_window_write_rolls_back(stores, monkeypatch):
    home, source, target, remotes = stores
    with sqlite3.connect(source) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute("INSERT INTO unmutes VALUES ('new', 'payload')")
    def write_during_sleep(_seconds):
        with sqlite3.connect(source) as db:
            db.execute("UPDATE unmutes SET value='raced' WHERE poster='key'")
    monkeypatch.setattr(migration.time, 'sleep', write_during_sleep)
    with pytest.raises(RuntimeError, match='source changed during quiet window'):
        migration.backfill(home, apply=True, online=True, quiet_seconds=0.01)
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT COUNT(*) FROM unmutes WHERE poster='new'").fetchone()[0] == 0


@pytest.mark.parametrize('stage', ['source_open', 'remote_open', 'remote_begin'])
def test_source_replacement_during_setup_refuses_before_dml(stores, monkeypatch, stage):
    import shutil
    home, source, target, remotes = stores
    replacement = source.with_suffix('.replacement')
    shutil.copyfile(source, replacement)
    with sqlite3.connect(replacement) as db:
        db.execute("UPDATE unmutes SET value='replacement'")
    if stage == 'source_open':
        original = migration.store._ro_connect
        def racing_open(path):
            db = original(path)
            replacement.replace(source)
            return db
        monkeypatch.setattr(migration.store, '_ro_connect', racing_open)
    elif stage == 'remote_open':
        original = migration.bridge.open_connection
        def racing_remote_open(home):
            replacement.replace(source)
            return original(home)
        monkeypatch.setattr(migration.bridge, 'open_connection', racing_remote_open)
    else:
        original = fixtures.Remote.begin
        def racing_begin(remote):
            replacement.replace(source)
            return original(remote)
        monkeypatch.setattr(fixtures.Remote, 'begin', racing_begin)
    with pytest.raises(RuntimeError, match='source changed'):
        migration.backfill(home, apply=True, online=True, quiet_seconds=0)
    assert remotes[-1].writes == 0
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT value FROM unmutes").fetchone()[0] == 'value'


def test_missing_primary_is_not_live_sqlite_fallback(tmp_path, monkeypatch):
    home = tmp_path / '.hermes'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    monkeypatch.setattr(migration.bridge, 'test_sqlite_allowed', lambda: False, raising=False)
    with pytest.raises(sqlite3.OperationalError, match='Aurora primary is required'):
        migration.bridge.open_connection(home)
    assert not (home / 'inbox/inbox.db').exists()