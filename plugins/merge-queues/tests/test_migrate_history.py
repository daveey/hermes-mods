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


def test_sqlite_migration_source_is_retired(tmp_path):
    from merge_queues_under_test import migrate_history
    missing = tmp_path / 'missing.sqlite'
    with pytest.raises(migrate_history.storage.OperationalError, match='retired'):
        migrate_history._ro_connect(missing)
    assert not missing.exists()

