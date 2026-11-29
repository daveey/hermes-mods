"""Workflow-ledger mutation cuts, NOT authenticated owner/task accounting.

Normal Store writers install this schema. Readers never migrate or repair it.
Triggers cover ordinary INSERT/UPDATE/DELETE (including other SQLite writers),
not hostile schema editing, in-place backup restore or filesystem rollback.
Those operations require an independently qualified source-incarnation protocol.
No source identity or input-access authority is granted by a matching cut.
"""
import sqlite3
import uuid


TABLE = 'project_work_ledger_epoch'
SCHEMA = f'''CREATE TABLE {TABLE} (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    version INTEGER NOT NULL CHECK(version=1),
    incarnation TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>=0))'''
TRIGGERS = {
    f'project_work_epoch_{table}_{op.lower()}':
        f'''CREATE TRIGGER project_work_epoch_{table}_{op.lower()}
        AFTER {op} ON {table} BEGIN
        UPDATE {TABLE} SET revision=revision+1 WHERE singleton=1;
        SELECT CASE WHEN changes()!=1 THEN RAISE(ABORT, 'missing ledger epoch') END;
        END'''
    for table in ('workflows', 'inbound') for op in ('INSERT', 'UPDATE', 'DELETE')
}


class UnsupportedLedger(ValueError):
    """Unqualified ledger cut; must not be interpreted as a task hold/pass."""


def _normalize(sql):
    return ' '.join(sql.split())


def _validate(db):
    objects = {name: (kind, sql) for kind, name, sql in db.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'project_work_%'")}
    expected = {TABLE: ('table', SCHEMA), **{k: ('trigger', v) for k, v in TRIGGERS.items()}}
    for name, (kind, sql) in expected.items():
        actual = objects.get(name)
        if actual is None or actual[0] != kind or _normalize(actual[1]) != _normalize(sql):
            raise UnsupportedLedger('unsupported_ledger_schema')
    rows = db.execute(f'SELECT singleton,version,incarnation,revision FROM {TABLE}').fetchall()
    if len(rows) != 1:
        raise UnsupportedLedger('unsupported_ledger_epoch')
    singleton, version, incarnation, revision = rows[0]
    if (type(singleton) is not int or singleton != 1 or type(version) is not int or version != 1
            or not isinstance(incarnation, str) or type(revision) is not int or revision < 0):
        raise UnsupportedLedger('unsupported_ledger_epoch')
    try:
        if str(uuid.UUID(incarnation)) != incarnation:
            raise ValueError
    except (ValueError, AttributeError):
        raise UnsupportedLedger('unsupported_ledger_epoch') from None
    return dict(version=version, incarnation=incarnation, revision=revision)


def initialize_ledger_epoch(db):
    """Writer-only migration, serialized and atomic; damaged schemas fail closed.

    Never call this from an observer. Revision zero begins at migration, not at
    workflow creation; no historical mutation coverage before it is claimed.
    """
    db.execute('BEGIN IMMEDIATE')
    try:
        found = db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (TABLE,)).fetchone()
        if found is None:
            # Partial installations are not silently repaired with a fresh seed.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'project_work_epoch_%'").fetchone():
                raise UnsupportedLedger('partial_ledger_schema')
            db.execute(SCHEMA)
            db.execute(f'INSERT INTO {TABLE} VALUES (1,1,?,0)', (str(uuid.uuid4()),))
            for sql in TRIGGERS.values():
                db.execute(sql)
        _validate(db)
        db.commit()
    except BaseException:
        db.rollback()
        raise


def read_ledger_cut(db):
    """Read the epoch inside a caller-owned query-only SQLite transaction.

    Deliberately no path opener: mode=ro alone can create WAL/SHM files. An
    independently authorized adapter must establish filesystem no-write custody,
    source identity and snapshot lifetime BEFORE supplying this connection. This
    function neither opens/closes connections nor begins/ends transactions. A
    matching epoch alone cannot qualify a copied/replaced database or owner.
    """
    if not isinstance(db, sqlite3.Connection):
        raise UnsupportedLedger('ledger_connection_required')
    try:
        if not db.in_transaction or db.execute('PRAGMA query_only').fetchone() != (1,):
            raise UnsupportedLedger('ledger_read_transaction_required')
        return _validate(db)
    except UnsupportedLedger:
        raise
    except sqlite3.Error:
        raise UnsupportedLedger('ledger_read_failed') from None
