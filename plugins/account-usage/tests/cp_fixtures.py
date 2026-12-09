"""Explicit CP DB-API fakes for consumer tests, never production admission.

SQLite is only a test SQL evaluator in memory. No production pathname is opened,
and these fixtures do not prove PostgreSQL translation or CP availability.
"""
import sqlite3
from unittest.mock import patch


class CPConnection:
    def __init__(self, backend, *, read_only=False):
        self.backend = backend
        self.read_only = read_only
        self.closed = False

    def execute(self, sql, params=()):
        if self.closed:
            raise AssertionError('CP connection already closed')
        if self.read_only and not sql.lstrip().upper().startswith('SELECT '):
            raise AssertionError('consumer tried to write pacing history')
        self.backend.queries.append((sql, params))
        return self.backend.db.execute(sql, params)

    def commit(self):
        self.backend.db.commit()

    def close(self):
        self.backend.db.rollback()
        self.closed = True


class CPStore:
    def __init__(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE selection (
                profile TEXT, session TEXT, provider TEXT, revision INTEGER,
                model TEXT, account_id TEXT, state TEXT,
                PRIMARY KEY (profile, session, provider));
            CREATE TABLE samples (ts REAL, provider TEXT, account_hash TEXT,
                kind TEXT, used REAL, reset_at, source TEXT);
        ''')
        self.queries = []
        self.connections = []

    def open_store(self, path, relative, feature, schema, *, read_only=False):
        assert feature == 'HERMES_AURORA_ACCOUNT_USAGE'
        assert (relative, schema) in {
            ('account_usage_selection.sqlite3', 'account_usage'),
            ('llm_pacing_history.sqlite', 'llm_pacing'),
        }
        assert read_only == (schema == 'llm_pacing')
        connection = CPConnection(self, read_only=read_only)
        self.connections.append(connection)
        return connection

    def samples(self, rows, source='default'):
        self.db.executemany('INSERT INTO samples VALUES (?,?,?,?,?,?,?)',
                            [(*row, source) for row in rows])
        self.db.commit()

    def install(self, module):
        return patch.object(module._storage, 'open_store', side_effect=self.open_store)

    def close(self):
        self.db.close()
