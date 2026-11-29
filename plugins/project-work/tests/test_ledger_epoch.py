"""Synthetic writer/readonly-cut contract; no live data or owner qualification."""
import importlib
import json
import sqlite3

import pytest
from conftest import Store, PACKAGE


def cut_module():
    return importlib.import_module(PACKAGE + '.ledger_epoch')


def reader(path):
    # Fixture-only opener, not a production adapter or no-filesystem-write claim.
    db = sqlite3.connect(path)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        return cut_module().read_ledger_cut(db)
    finally:
        db.close()


def insert(store):
    with store.connect() as db:
        db.execute('INSERT INTO workflows VALUES (?,?,?,?,?)',
                   ('wf', 'team', 'channel', 'thread', json.dumps({'workflow_id': 'wf', 'state': 'a'})))


def test_save_aba_advances_even_without_generation(tmp_path):
    store = Store(tmp_path / 'ledger.sqlite')
    insert(store)
    original = store.get('wf')
    before = reader(store.path)
    store.save({**original, 'state': 'b'})
    store.save(original)
    after = reader(store.path)
    assert store.get('wf') == original
    assert after['incarnation'] == before['incarnation']
    assert after['revision'] == before['revision'] + 2


@pytest.mark.parametrize('table', ['workflows', 'inbound'])
@pytest.mark.parametrize('operation', ['INSERT', 'UPDATE', 'DELETE'])
def test_external_sql_writers_are_covered(tmp_path, table, operation):
    store = Store(tmp_path / 'ledger.sqlite')
    insert(store)
    with store.connect() as db:
        db.execute("INSERT INTO inbound VALUES ('team','channel','msg','wf','{}','a')")
    before = reader(store.path)
    statements = {
        ('workflows', 'INSERT'): "INSERT INTO workflows VALUES ('other','team','channel','other','{}')",
        ('workflows', 'UPDATE'): "UPDATE workflows SET data=data",
        ('workflows', 'DELETE'): "DELETE FROM workflows",
        ('inbound', 'INSERT'): "INSERT INTO inbound VALUES ('team','channel','other','wf','{}','b')",
        ('inbound', 'UPDATE'): "UPDATE inbound SET text=text",
        ('inbound', 'DELETE'): "DELETE FROM inbound",
    }
    # Not Store.connect: every cooperating SQLite writer still fires triggers.
    with sqlite3.connect(store.path) as db:
        db.execute(statements[table, operation])
    after = reader(store.path)
    assert after['revision'] == before['revision'] + 1


def test_rollback_does_not_publish_an_epoch(tmp_path):
    store = Store(tmp_path / 'ledger.sqlite')
    insert(store)
    before = reader(store.path)
    with pytest.raises(RuntimeError):
        with store.connect() as db:
            db.execute("UPDATE workflows SET data='{}'")
            raise RuntimeError('rollback')
    assert reader(store.path) == before


def test_restart_is_stable_and_cut_reader_executes_no_mutation_sql(tmp_path):
    store = Store(tmp_path / 'ledger.sqlite')
    before = reader(store.path)
    Store(store.path)
    assert reader(store.path) == before
    db = sqlite3.connect(store.path)
    try:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        statements = []
        db.set_trace_callback(statements.append)
        assert cut_module().read_ledger_cut(db) == before
        assert db.in_transaction
        assert all(sql.startswith(('SELECT ', 'PRAGMA query_only')) for sql in statements)
        with pytest.raises(sqlite3.OperationalError):
            db.execute("UPDATE workflows SET data='{}'")
    finally:
        db.close()


def test_reader_never_opens_missing_store_or_parent(tmp_path):
    path = tmp_path / 'absent' / 'ledger.sqlite'
    with pytest.raises(ValueError, match='connection_required'):
        cut_module().read_ledger_cut(path)
    assert not path.parent.exists()


@pytest.mark.parametrize('query_only,transaction', [(False, False), (True, False), (False, True)])
def test_reader_refuses_unconstrained_connection(tmp_path, query_only, transaction):
    store = Store(tmp_path / 'ledger.sqlite')
    db = sqlite3.connect(store.path)
    try:
        if query_only:
            db.execute('PRAGMA query_only=ON')
        if transaction:
            db.execute('BEGIN')
        with pytest.raises(ValueError, match='read_transaction_required'):
            cut_module().read_ledger_cut(db)
    finally:
        db.close()


def test_old_schema_requires_writer_migration(tmp_path):
    path = tmp_path / 'old.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE workflows(workflow_id TEXT PRIMARY KEY, team_id TEXT, channel_id TEXT, thread_id TEXT, data TEXT)')
        db.execute('CREATE TABLE inbound(team_id TEXT, channel_id TEXT, message_id TEXT, workflow_id TEXT, context TEXT, text TEXT, UNIQUE(team_id,channel_id,message_id))')
        db.execute("INSERT INTO workflows VALUES ('wf','team','channel','thread','{}')")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        reader(path)
    assert path.read_bytes() == before
    Store(path)
    assert reader(path)['revision'] == 0
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT COUNT(*) FROM workflows').fetchone()[0] == 1


def test_missing_trigger_fails_closed_even_after_writer_restart(tmp_path):
    store = Store(tmp_path / 'ledger.sqlite')
    with sqlite3.connect(store.path) as db:
        name = db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchone()[0]
        db.execute('DROP TRIGGER ' + name)
    with pytest.raises(ValueError):
        reader(store.path)
    with pytest.raises(ValueError):
        Store(store.path)


def test_copied_epoch_does_not_authenticate_source_identity(tmp_path):
    store = Store(tmp_path / 'ledger.sqlite')
    before = reader(store.path)
    copied = tmp_path / 'copy.sqlite'
    with sqlite3.connect(store.path) as source, sqlite3.connect(copied) as target:
        source.backup(target)
    # A cut is intentionally only an epoch; the source adapter MUST separately
    # bind incarnation/filesystem identity and reject replacement/backup restore.
    assert reader(copied) == before


def test_new_database_has_new_incarnation(tmp_path):
    a, b = Store(tmp_path / 'a.sqlite'), Store(tmp_path / 'b.sqlite')
    assert reader(a.path)['incarnation'] != reader(b.path)['incarnation']


def test_wal_snapshot_sees_committed_revision(tmp_path):
    store = Store(tmp_path / 'ledger.sqlite')
    insert(store)
    before = reader(store.path)
    with sqlite3.connect(store.path) as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("UPDATE workflows SET data='{}'")
        assert reader(store.path) == before
    assert reader(store.path)['revision'] == before['revision'] + 1
