"""SQLite-compatible CP ledgers: compute registry and worker scaler only.

Explicit non-live paths remain SQLite fixtures. Primary live paths fail closed:
missing credentials and CP outages must never create a new local ledger.
"""
from __future__ import annotations
import os
import sqlite3
import urllib.request
from pathlib import Path

def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


_SHARED = _load_helper_vars(Path(__file__).resolve().parents[1] / "aurora_cp.py")
PATHS = {'compute_rentals': ('compute-rentals', 'registry.db'),
         'worker_scaler': ('state', 'worker-scaler.db')}


def ledger_config(path, schema):
    relative = PATHS[schema]
    home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve()
    # Profile ledgers are live too, even when accessed from the root process.
    # Shared CP credentials/primary authority belong to the root, not the profile.
    root = home.parent.parent if home.parent.name == 'profiles' else home
    roots = [root, (Path.home() / '.hermes').resolve()]
    path = Path(path).expanduser().resolve()
    matching = None
    for candidate in roots:
        if path == candidate.joinpath(*relative):
            matching = candidate
            break
        try:
            parts = path.relative_to(candidate / 'profiles').parts
        except ValueError:
            continue
        if len(parts) == 3 and parts[1:] == relative:
            matching = candidate
            break
    if matching is None:
        return None
    # Match configuration to the owning home and retain shared pytest isolation.
    primary_keys = ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES')
    if not _SHARED['is_flag_enabled'](matching, primary_keys):
        raise sqlite3.OperationalError('Live ledger requires Aurora primary; SQLite fallback refused')
    cfg = _SHARED['config'](matching, enable_keys=primary_keys)
    if cfg is None:
        raise sqlite3.OperationalError('Aurora primary ledger requires a CP token; SQLite fallback refused')
    return cfg


_BRIDGE = _load_helper_vars(Path(__file__).resolve().parents[1] / "pg_bridge.py")
PGRow = _BRIDGE['PGRow']
PGCursor = _BRIDGE['PGCursor']


class CPPostgresConnection(_BRIDGE['CPPostgresConnection']):
    """Ledger policies atop the shared transport, cursors, and savepoints."""

    def __init__(self, base_url, token, schema="compute_rentals", *, read_only=False, timeout=30.0):
        super().__init__(base_url, token, schema, read_only=read_only, timeout=timeout)
        self.row_factory = None

    def _post(self, path, payload, **kwargs):
        if _SHARED['is_real_urlopen'](urllib.request.urlopen):
            refusal = _SHARED['live_cp_refusal_message'](self.base_url)
            if refusal:
                raise sqlite3.OperationalError(refusal)
        return super()._post(path, payload, **kwargs)

    def execute(self, sql, parameters=()):
        result = super().execute(sql, parameters)
        if (_BRIDGE['_BEGIN_RE'].match(sql) and not self.read_only
                and self.schema == 'worker_scaler' and 'IMMEDIATE' in sql.upper()):
            self.execute("SELECT k FROM slot WHERE k='slot' FOR UPDATE")
        return result

    def executescript(self, script):
        # Only schema bootstrap scripts are supported. Never silently discard data writes.
        if not all(_BRIDGE['_DDL_NOOP_RE'].match(statement.strip())
                   for statement in script.split(';') if statement.strip()):
            raise sqlite3.OperationalError('only schema bootstrap scripts are supported by the ledger bridge')
        return PGCursor([], [], 0, self._use_row_factory())

    def commit(self):
        # Keep the transaction available for rollback if commit fails.
        if self._tx_id is not None:
            self._post(f"/v1/stores/pg-schema/{self.schema}/tx/{self._tx_id}/commit", {})
            self._tx_id = None

    def __enter__(self):
        self.begin()
        return self


class ClosingCPConnection(CPPostgresConnection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def open_ledger_pg(path, schema, *, read_only=False, timeout=5, closing=False):
    config = ledger_config(path, schema)
    if config is None:
        return None
    cls = ClosingCPConnection if closing else CPPostgresConnection
    return cls(*config, schema=schema, read_only=read_only, timeout=max(timeout, 5) if schema == "compute_rentals" else timeout)