"""Explicit CP DB-API fakes for consumer tests, never production admission.

Selection SQL runs against an in-memory reference table. Optional session
metadata is projected from a disposable core fixture. Neither proves PostgreSQL
translation or production CP availability.
"""
import sqlite3
from contextlib import closing, contextmanager
import json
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
    def __init__(self, *, threaded=False):
        self.db = sqlite3.connect(':memory:', check_same_thread=not threaded)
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


class CoreCP:
    """Profile-scoped CP reference for real gateway and execution consumers."""

    def __init__(self, root):
        self.root = root.resolve()
        self.stores = {}
        self.sessions = {}

    def _profile(self, home):
        if home == self.root:
            return 'default'
        assert home.parent == self.root / 'profiles'
        return home.name

    def add_home(self, home):
        profile = self._profile(home)
        assert profile not in self.stores
        self.stores[profile] = CPStore(threaded=True)

    def open_store(self, path, relative, feature, schema, *, read_only=False):
        assert path.name == relative
        return self.stores[self._profile(path.parent)].open_store(
            path, relative, feature, schema, read_only=read_only)

    def seed_from(self, home, db, path):
        self.sessions[self._profile(home)] = (db, path)

    def install(self, test, selection):
        from hermes_cli import aurora_sessions

        def get_session(session_id, *, profile_name):
            fixture = self.sessions.get(profile_name)
            return fixture[0].get_session(session_id) if fixture else None

        def list_children(parent_id, *, profile_name, limit):
            fixture = self.sessions.get(profile_name)
            if fixture is None:
                return []
            db, path = fixture
            # Query only disposable fixture rows. Selection sees the CP child
            # census, including explicit forks, and classifies edges itself.
            with closing(sqlite3.connect(path)) as conn:
                ids = conn.execute(
                    'SELECT id FROM sessions WHERE parent_session_id=? ORDER BY id LIMIT ?',
                    (parent_id, limit),
                ).fetchall()
            return [db.get_session(sid) for sid, in ids]

        for target, name, value in (
            (selection._storage, 'open_store', self.open_store),
            (aurora_sessions, 'is_aurora_primary_enabled', lambda: True),
            (aurora_sessions, 'get_session', get_session),
            (aurora_sessions, 'list_child_sessions', list_children),
        ):
            p = patch.object(target, name, value)
            p.start()
            test.addCleanup(p.stop)

    def close(self):
        for store in self.stores.values():
            store.close()


@contextmanager
def pending_cp_http():
    """Loopback reference for the real CP client, shared by spawned consumers.

    The advisory-lock RPC obtains the transaction's write slot. SQL then runs
    against the reference table, so the fake never implements selection CAS.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from itertools import count
    from threading import Lock, Thread

    prefix = '/v1/stores/pg-schema/account_usage/'
    token = 'account-usage-test'
    cp = CPStore(threaded=True)
    lock = Lock()
    transactions = {}
    tx_ids = count(1)

    def execute(statement):
        cursor = cp.db.execute(statement['sql'], statement['params'])
        return dict(columns=[d[0] for d in cursor.description or ()],
                    rows=[list(row) for row in cursor.fetchall()],
                    rowcount=cursor.rowcount)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if not self.path.startswith(prefix) or self.headers.get('Authorization') != 'Bearer ' + token:
                self.send_error(404)
                return
            route = self.path.removeprefix(prefix)
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if route == 'exec':
                with lock, cp.db:
                    response = dict(results=[execute(stmt) for stmt in body['statements']])
            elif route == 'tx/begin':
                tx_id = str(next(tx_ids))
                transactions[tx_id] = False
                response = dict(tx_id=tx_id)
            else:
                _, tx_id, action = route.split('/')
                if action == 'exec':
                    if body['sql'] == 'SELECT pg_advisory_xact_lock(hashtextextended(?, 0))':
                        assert body['params'] == ['hermes-store:account_usage']
                        assert not transactions[tx_id]
                        assert lock.acquire(timeout=5), 'CP reference write slot timed out'
                        transactions[tx_id] = True
                        cp.db.execute('BEGIN IMMEDIATE')
                        response = {}
                    else:
                        assert transactions[tx_id], 'write transaction missing advisory lock'
                        response = execute(body)
                elif action in ('commit', 'rollback'):
                    if transactions.pop(tx_id):
                        try:
                            getattr(cp.db, action)()
                        finally:
                            lock.release()
                    response = {}
                else:
                    self.send_error(404)
                    return
            data = json.dumps(response).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    try:
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
            thread.start()
            try:
                yield cp, f'http://127.0.0.1:{server.server_port}', token
            finally:
                server.shutdown()
                thread.join(2)
    finally:
        cp.close()
