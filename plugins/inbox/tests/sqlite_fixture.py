"""SQLite adapters for legacy unit fixtures only, injected by conftest.

Runtime contracts run in fresh subprocesses without this adapter. Selected Aurora
connections are never replaced after an I/O failure.
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path


def local_allowed(bridge, home):
    try:
        return bridge.config(home) is None
    except bridge.storage.OperationalError as exc:
        return 'canonical home is required' in str(exc) or 'Aurora primary is required' in str(exc)


def ro_connect(path, timeout=2):
    # Existing WAL readers may need writable sidecars, but never create a DB.
    conn = None
    try:
        conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=timeout)
        conn.execute('SELECT 1 FROM sqlite_master LIMIT 1')
        return conn
    except sqlite3.OperationalError:
        if conn is not None:
            conn.close()
        conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=rw', uri=True, timeout=timeout)
        conn.execute('PRAGMA query_only=ON')
        return conn


def install(module, monkeypatch):
    filename = getattr(module, '__file__', None)
    if not isinstance(filename, str):
        return
    path = Path(filename).resolve()
    if path.parent != Path(__file__).resolve().parents[1]:
        return
    if path.name == 'migrate_to_pg.py':
        install(module.store, monkeypatch)
        monkeypatch.setattr(module.store, '_ro_connect', ro_connect)
    elif path.name == 'store.py' and hasattr(module, 'Inbox'):
        cls = module.Inbox
        if getattr(cls, '_sqlite_fixture_installed', False):
            return
        monkeypatch.setattr(cls, '_sqlite_fixture_installed', True, raising=False)
        # Functions execute with the real module globals so normal test patches
        # to session facades and SQL helpers remain effective.
        monkeypatch.setattr(module, 'sqlite3', sqlite3, raising=False)
        monkeypatch.setattr(module.storage, 'Row', sqlite3.Row)
        side_local, atomic_local = legacy_methods(module)
        side_remote, atomic_remote = cls._side, cls._atomic
        def side(self):
            return side_local(self) if local_allowed(self._pg_bridge(), self.home) else side_remote(self)
        def atomic(self):
            return atomic_local(self) if local_allowed(self._pg_bridge(), self.home) else atomic_remote(self)
        monkeypatch.setattr(cls, '_side', side)
        monkeypatch.setattr(cls, '_atomic', atomic)
        exists = cls.exists
        monkeypatch.setattr(cls, 'exists', lambda self: self.path.exists() if local_allowed(self._pg_bridge(), self.home) else exists(self))
        monkeypatch.setattr(module, '_ro_connect', ro_connect)
    elif path.name == 'pg_bridge.py':
        if getattr(module, '_sqlite_fixture_installed', False):
            return
        monkeypatch.setattr(module, '_sqlite_fixture_installed', True, raising=False)
        reader = module.read_connection
        def read(home, *, timeout=10):
            if local_allowed(module, home):
                return ro_connect(Path(home) / 'inbox/inbox.db', timeout)
            return reader(home, timeout=timeout)
        monkeypatch.setattr(module, 'read_connection', read)
    elif path.name == 'routing.py':
        if getattr(module, '_sqlite_fixture_installed', False):
            return
        monkeypatch.setattr(module, '_sqlite_fixture_installed', True, raising=False)
        remote = module.project_path
        def project_path(home, slug=module.PROJECT_SLUG):
            bridge = __import__('sys').modules.get('_hermes_inbox_pg_bridge_' + str((path.parent / 'pg_bridge.py').stat().st_mtime_ns))
            if bridge is not None and not local_allowed(bridge, home):
                return remote(home, slug)
            db = Path(home) / 'projects.db'
            if not db.exists() and Path(home).parent.name == 'profiles':
                db = Path(home).parent.parent / 'projects.db'
            if not db.exists():
                return None
            with ro_connect(db) as conn:
                row = conn.execute('SELECT id, primary_path FROM projects WHERE slug=? AND archived=0', (slug,)).fetchone()
                if not row:
                    return None
                folder = conn.execute('SELECT path FROM project_folders WHERE project_id=? ORDER BY is_primary DESC, added_at LIMIT 1', (row[0],)).fetchone()
                return (folder[0] if folder else None) or row[1] or None
        monkeypatch.setattr(module, 'project_path', project_path)


def legacy_methods(module):
    def _side(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.executescript(module._SCHEMA)
        have = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
        for col, decl in module._COLUMNS:
            if col not in have:
                try:
                    conn.execute(f"ALTER TABLE items ADD COLUMN {col} {decl}")
                except sqlite3.OperationalError as exc:  # a concurrent opener added it first
                    if "duplicate column" not in str(exc):
                        raise
        if "fix_commit" not in {r[1] for r in conn.execute("PRAGMA table_info(unmutes)")}:
            try:
                conn.execute("ALTER TABLE unmutes ADD COLUMN fix_commit TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):
                    raise
        if "pending_action_json" not in {r[1] for r in conn.execute("PRAGMA table_info(discussions)")}:
            try:
                conn.execute("ALTER TABLE discussions ADD COLUMN pending_action_json TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):
                    raise
        return conn

    @contextmanager
    def _atomic(self):
        with module._lock:
            side = self._side()
            side.close()
            db = self._sessions()
            conn = None
            entered = False
            holder = None
            orig_exec = None
            try:
                db_path = None if module._aurora(db) else module._state_db_path(db)
                conn = sqlite3.connect(":memory:" if db_path is None else str(db_path),
                                       timeout=30, isolation_level=None)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("ATTACH DATABASE ? AS inbox", (str(self.path),))
                conn.execute("BEGIN IMMEDIATE")
                if db_path is not None and module._uses_store_api(db) and callable(getattr(db, "_enter", None)):
                    db._enter()
                    entered = True
                    holder = module._sqlite_holder(db)
                    if holder is not None and hasattr(holder, "_execute_write"):
                        orig_exec = holder._execute_write
                        holder._execute_write = lambda fn, **kwargs: fn(conn)
                yield conn, db
                conn.commit()
            except BaseException:
                if conn is not None:
                    conn.rollback()
                raise
            finally:
                if holder is not None and orig_exec is not None:
                    holder._execute_write = orig_exec
                if entered:
                    db._leave()
                if conn is not None:
                    conn.close()
                self._close(db)

    return _side, _atomic
