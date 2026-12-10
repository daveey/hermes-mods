"""SQLite adapters for legacy unit fixtures only, injected by conftest.

Runtime contracts run in fresh subprocesses without this adapter. Selected Aurora
connections are never replaced after an I/O failure.
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path


# Retired sidecar DDL belongs only to the explicitly injected test backend.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  session_id    TEXT PRIMARY KEY,
  key           TEXT,
  title         TEXT NOT NULL,
  poster        TEXT,
  accept_prompt TEXT NOT NULL,
  created_at    REAL NOT NULL,
  updated_at    REAL NOT NULL,
  state         TEXT NOT NULL DEFAULT 'open'
);
CREATE INDEX IF NOT EXISTS items_key ON items(key);
CREATE TABLE IF NOT EXISTS unmutes (
  poster     TEXT PRIMARY KEY,
  unmuted_at REAL NOT NULL,
  fix_commit TEXT
);
CREATE TABLE IF NOT EXISTS junk_mutes (
  family TEXT NOT NULL,
  key_prefix TEXT NOT NULL,
  muted_at REAL NOT NULL,
  session_id TEXT NOT NULL,
  PRIMARY KEY(family, key_prefix)
);
CREATE TABLE IF NOT EXISTS key_releases (
  key         TEXT PRIMARY KEY,
  released_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS handled_archives (
  session_id TEXT PRIMARY KEY,
  key TEXT NOT NULL,
  poster TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome='vetoed'),
  handled_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS discussions (
  target_key          TEXT PRIMARY KEY,
  session_id          TEXT NOT NULL,
  title               TEXT,
  created_at          REAL NOT NULL,
  updated_at          REAL NOT NULL,
  pending_action_json TEXT
);
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""
# Added with card types; ALTERed into older sidecars on open (idempotent).
_COLUMNS = (("type", "TEXT"), ("fields_json", "TEXT"), ("actions_json", "TEXT"), ("outcome", "TEXT"),
            ("outcome_value", "TEXT"), ("resolved_at", "REAL"), ("resolved_by", "TEXT"), ("outcome_task", "TEXT"),
            ("cwd_explicit", "INTEGER"), ("ask_json", "TEXT"),
            # The chat that posted the card (tool call session or the terminal's HERMES_SESSION_ID). Consumers
            # use it to know which chat owns a reply-draft card. NULL = cron/no chat/legacy.
            ("origin_session", "TEXT"),  # NULL = legacy/unknown
            ("riff_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_riff_prompt", "TEXT"),
            ("last_riff_at", "REAL"),
            ("pending_riff", "INTEGER NOT NULL DEFAULT 0"))


def install_core_backend(monkeypatch):
    """Opt legacy unit tests into core's explicit, test-only parity backend."""
    try:
        import persistence_assembly
    except ImportError:
        return
    if hasattr(persistence_assembly, '_test_backend_loader'):
        from tests._fixtures.persistence_backend import load_sqlite_test_module
        monkeypatch.setattr(persistence_assembly, '_test_backend_loader', load_sqlite_test_module)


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
    if path == Path(__file__).resolve().parents[1] / 'dashboard/plugin_api.py':
        def signature(paths, *, cached=False):
            out = []
            for path in paths:
                for f in (Path(path), Path(str(path) + '-wal'), Path(str(path) + '-journal')):
                    try:
                        stat = f.stat()
                        out.append((str(f), stat.st_mtime_ns, stat.st_size))
                    except OSError:
                        out.append((str(f), None))
            if paths:
                asks_sig = module._asks_signature(Path(paths[0]).parent.parent, cached=cached)
                if asks_sig is not None:
                    out.append(('aurora_asks', asks_sig))
            return tuple(out)
        monkeypatch.setattr(module, '_signature', signature)
        return
    if path.parent != Path(__file__).resolve().parents[1]:
        return
    if path.name == 'store.py' and hasattr(module, 'Inbox'):
        cls = module.Inbox
        if getattr(cls, '_sqlite_fixture_installed', False):
            return
        monkeypatch.setattr(cls, '_sqlite_fixture_installed', True, raising=False)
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
        install_sessions(module, monkeypatch)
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
        conn.executescript(_SCHEMA)
        have = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
        for col, decl in _COLUMNS:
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
                db_path = None if module._aurora(db) else _state_db_path(db)
                conn = sqlite3.connect(":memory:" if db_path is None else str(db_path),
                                       timeout=30, isolation_level=None)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("ATTACH DATABASE ? AS inbox", (str(self.path),))
                conn.execute("BEGIN IMMEDIATE")
                if db_path is not None and callable(getattr(db, "_enter", None)):
                    db._enter()
                    entered = True
                    holder = _sqlite_holder(db)
                    if holder is not None and hasattr(holder, "_execute_write"):
                        orig_exec = holder._execute_write
                        holder._execute_write = lambda fn, **kwargs: fn(conn)
                yield conn, db if db_path is None else _transaction_view(db, conn)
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


def install_sessions(module, monkeypatch):
    cls = module.Inbox
    monkeypatch.setattr(module, '_state_db_path', _state_db_path, raising=False)
    monkeypatch.setattr(module, '_sqlite_holder', _sqlite_holder, raising=False)
    open_cp = module._open_cp_sessions
    def open_sessions(home, *, read_only=False):
        if not local_allowed(cls._pg_bridge(), home):
            return open_cp(home, read_only=read_only)
        from hermes_state import SessionDB
        # A new core read-only facade accepts the profile's explicit DB file.
        if Path(home) == module._home():
            return SessionDB(read_only=True) if read_only else SessionDB()
        return SessionDB(db_path=Path(home) / 'state.db', read_only=read_only)
    monkeypatch.setattr(module, '_open_cp_sessions', open_sessions)
    cp_selected = cls._can_read_sessions
    monkeypatch.setattr(cls, '_can_read_sessions', lambda self: cp_selected(self) or (
        local_allowed(self._pg_bridge(), self.home) and (self.home / 'state.db').is_file()
    ))


def _state_db_path(db):
    """Return the filesystem path of *db*'s SQLite state.db when SQLite-backed, else None."""
    db_path = getattr(db, "db_path", None)
    if db_path:
        return Path(db_path)
    if getattr(db, "_aurora_primary", False):
        return None
    target = getattr(db, "_target", None)
    if target is not None:
        try:
            from persistence_assembly import store_location

            loc = store_location(target)
            if loc is not None:
                return Path(loc)
        except Exception:
            pass
        profile_dir = getattr(target, "profile_dir", None)
        if profile_dir is not None:
            return Path(profile_dir) / "state.db"
        if isinstance(target, (str, Path)):
            p = Path(target)
            return p if p.suffix == ".db" else (p / "state.db")
    return None


def _sqlite_holder(db):
    """Return upstream v2 SQLiteStore ``holder`` when *db* wraps a local Persistence store, else None."""
    store = getattr(db, "_store", None)
    bound_fn = getattr(store, "_bound_store", None)
    if not callable(bound_fn):
        return None
    try:
        holder_attr = getattr(bound_fn(), "holder", None)
        return holder_attr() if callable(holder_attr) else holder_attr
    except Exception:
        return None


def _transaction_view(db, conn):
    """Keep legacy test writes on their SQLite transaction while exercising real Inbox logic."""
    import time

    def get_session(self, sid):
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is None:
            return None
        session = dict(row)
        try:
            lease = conn.execute(
                "SELECT 1 FROM session_turn_leases WHERE conversation_id=? AND expires_at>?",
                (sid, time.time()),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            lease = None
        session["active_turn_state"] = "leased" if lease is not None else "idle"
        return session

    def get_messages(self, sid):
        return [dict(row) for row in conn.execute(
            "SELECT * FROM messages WHERE session_id=? AND COALESCE(active,1)<>0 ORDER BY id", (sid,)
        )]

    # Subclass for old SessionDB mixins that use super(). New core repositories
    # already write on conn via the holder installed by _atomic.
    return type("_FixtureTransaction", (type(db),), {
        "__init__": lambda self: None,
        "__del__": lambda self: None,
        "__getattr__": lambda self, name: getattr(db, name),
        "_execute_write": lambda self, fn, **kwargs: fn(conn),
        "get_session": get_session,
        "get_messages": get_messages,
    })()


@contextmanager
def install_in_child(module):
    """Explicitly enable disposable fixture stores in core-backed CLI subprocess tests."""
    import importlib.machinery
    import sys
    from pytest import MonkeyPatch

    with MonkeyPatch.context() as patch:
        install_core_backend(patch)
        install(module, patch)
        for loaded in list(sys.modules.values()):
            install(loaded, patch)
        original = importlib.machinery.SourceFileLoader.exec_module
        def load(loader, child):
            original(loader, child)
            install(child, patch)
        patch.setattr(importlib.machinery.SourceFileLoader, "exec_module", load)
        yield
