import sqlite3

import pytest
from merge_queues_under_test.migrate_history import transfer
from merge_queues_under_test.store import SCHEMA


def fixture_db():
    db = sqlite3.connect(':memory:')
    db.executescript(SCHEMA)
    return db


def test_backfill_dry_run_commit_idempotence_and_verify():
    source, dest = fixture_db(), fixture_db()
    source.execute("INSERT INTO meta VALUES ('existing', 'source')")
    source.execute("INSERT INTO meta VALUES ('new', 'new')")
    source.commit()
    dest.execute("INSERT INTO meta VALUES ('existing', 'destination')")
    dest.commit()
    dry = transfer(source, dest)
    assert dry['meta'] == dict(sqlite_count=2, postgres_count=2, missing_keys=0, extra_keys=0)
    assert dest.execute('SELECT COUNT(*) FROM meta').fetchone()[0] == 1
    for _ in range(2):
        assert transfer(source, dest, commit=True) == dry
    assert dest.execute("SELECT value FROM meta WHERE key='existing'").fetchone()[0] == 'destination'
    assert transfer(source, dest, verify=True) == dry
    dest.execute("DELETE FROM meta WHERE key='new'")
    dest.commit()
    with pytest.raises(RuntimeError, match='1 missing keys'):
        transfer(source, dest, verify=True)
    source.close()
    dest.close()


def test_backfill_failure_rolls_back_all_tables():
    source, dest = fixture_db(), fixture_db()
    source.execute("INSERT INTO latest VALUES (1, 1, '{}')")
    source.commit()
    dest.execute('DROP TABLE meta')
    with pytest.raises(sqlite3.OperationalError):
        transfer(source, dest, commit=True)
    assert dest.execute('SELECT COUNT(*) FROM latest').fetchone() == (0,)
    source.close()
    dest.close()


def test_readonly_source_wal_fallback_and_missing_file(tmp_path, monkeypatch):
    from merge_queues_under_test import migrate_history
    path = tmp_path / 'history.sqlite'
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE marker(value)')
        c.execute('INSERT INTO marker VALUES (1)')
    real_connect = sqlite3.connect
    attempts = []
    def sidecar_failure(database, **kwargs):
        attempts.append(database)
        if database.endswith('?mode=ro'):
            raise sqlite3.OperationalError('fixture WAL sidecars absent')
        return real_connect(database, **kwargs)
    monkeypatch.setattr(migrate_history.sqlite3, 'connect', sidecar_failure)
    c = migrate_history._ro_connect(path)
    try:
        assert c.execute('PRAGMA query_only').fetchone() == (1,)
        assert c.execute('SELECT * FROM marker').fetchall() == [(1,)]
        with pytest.raises(sqlite3.OperationalError):
            c.execute('DELETE FROM marker')
    finally:
        c.close()
    assert attempts == [path.resolve().as_uri() + '?mode=ro', path.resolve().as_uri() + '?mode=rw']
    missing = tmp_path / 'missing.sqlite'
    with pytest.raises(sqlite3.OperationalError):
        migrate_history._ro_connect(missing)
    assert not missing.exists()

