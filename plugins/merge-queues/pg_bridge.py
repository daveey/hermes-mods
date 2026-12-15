"""Stdlib SQLite-shaped connection to the restricted merge_queues CP schema.

Only the canonical history path can select Aurora. Selection is evaluated on every
connection so an already-running collector honors an Aurora-primary cutover.
Transport/schema errors propagate: primary mode never falls back to SQLite.
"""
from __future__ import annotations

import os
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).with_name("mods_db_errors.py")
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    if _storage_spec is None or _storage_spec.loader is None:
        raise ImportError("cannot load database error types")
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]
import urllib.request
from pathlib import Path
from typing import Any, Optional

TABLES = ('snapshots', 'latest', 'merged', 'queue_seen', 'jobs', 'meta')
_AURORA_CP_CACHE: Optional[dict[str, Any]] = None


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


def _aurora_cp() -> dict[str, Any]:
    global _AURORA_CP_CACHE
    if _AURORA_CP_CACHE is None:
        _AURORA_CP_CACHE = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "aurora_cp.py"))
    return _AURORA_CP_CACHE


def aurora_config(path):
    home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve()
    if Path(path).expanduser().resolve() != home / 'merge-queues' / 'history.sqlite':
        return None
    cp = _aurora_cp()
    # Environment overrides .env, which overrides the Aurora CP service env file.
    values = cp['read_root_env'](home, cp_overrides_dotenv=False)
    values.update(os.environ)
    # This schema is a singleton, not a per-profile namespace. Admission must be
    # explicitly configured once for its owner root; Aurora-primary alone cannot
    # opt another active profile into the same latest/meta/history key space.
    owner = values.get('HERMES_MERGE_QUEUES_AURORA_HOME', '').strip()
    if not owner or not Path(owner).expanduser().is_absolute():
        return None
    if Path(owner).expanduser().resolve() != home:
        return None
    if values.get('HERMES_AURORA_PRIMARY', values.get('HERMES_AURORA_STORES', '')).strip().lower() not in cp['TRUTHY']:
        return None
    url = next((values.get(k, '').strip() for k in cp['URL_KEYS'] if values.get(k, '').strip()), cp['DEFAULT_CP_URL'])
    token = next((values.get(k, '').strip() for k in cp['TOKEN_KEYS'] if values.get(k, '').strip()), '')
    if not token:
        raise storage.OperationalError('merge-queues Aurora CP token is required; SQLite fallback refused')
    return url.rstrip('/'), token


def _load_transport():
    import importlib.util
    import sys
    import uuid
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "pg_schema_transport.py"
    spec = importlib.util.spec_from_file_location("_pg_schema_transport_" + uuid.uuid4().hex, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load stateless PG transport")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


_transport = _load_transport()


class Cursor:
    def __init__(self, result):
        self.rows = iter(tuple(row) for row in result.get('rows', []))
        self.rowcount = result.get('rowcount', -1)
        self.description = [(name, None, None, None, None, None, None) for name in result.get('columns', [])] or None

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return self.rows


class CPConnection:
    """The Store's DB-API subset over stateless CP requests.

    A ``with`` body buffers its writes and sends them as ONE atomic ``exec`` batch on
    exit (the CP holds no transaction between requests). Reads run immediately, so a
    read after a buffered write inside one body is refused rather than served stale.
    """
    def __init__(self, url, token, timeout=10, *, read_only=False):
        self.url, self.token, self.timeout = url, token, timeout
        self.read_only = read_only
        self._pending = None  # None: single-shot mode; list: buffering a ``with`` body
        self.closed = False

    def _post(self, suffix, body):
        if self.closed:
            raise storage.ProgrammingError('connection is closed')
        cp = _aurora_cp()
        return _transport.post(
            self.url, self.token, '/v1/stores/pg-schema/merge_queues/' + suffix, body,
            timeout=self.timeout, urlopen=urllib.request.urlopen, expose_detail=False,
            operational_error=storage.OperationalError, integrity_error=storage.IntegrityError,
            refusal=cp['live_cp_refusal_message'] if cp['is_real_urlopen'](urllib.request.urlopen) else None,
        )

    def _send(self, statements, read_only):
        return self._post('exec', {'read_only': read_only, 'statements': statements})['results']

    def _run(self, statement):
        is_read = statement['sql'].lstrip().split(None, 1)[0].upper() in ('SELECT', 'WITH')
        if self._pending is not None and not self.read_only and not is_read:
            self._pending.append(statement)
            return Cursor({})
        if self._pending:
            raise storage.ProgrammingError('read after buffered write in one atomic batch')
        return Cursor(self._send([statement], self.read_only)[0])

    def execute(self, sql, parameters=()):
        return self._run({'sql': sql, 'params': list(parameters)})

    def executemany(self, sql, parameters):
        return self._run({'sql': sql, 'params_list': [list(row) for row in parameters]})

    def read_batch(self, statements):
        """Run status reads in one read-only request, without per-query round trips."""
        if self._pending:
            raise storage.ProgrammingError('read after buffered write in one atomic batch')
        return [Cursor(result).fetchall() for result in self._send(statements, True)]

    def executescript(self, script):
        # CP migrations own DDL. Check every table instead of masking a missing deployment.
        self._send([{'sql': f'SELECT 1 FROM {table} LIMIT 0'} for table in TABLES], True)
        return Cursor({})

    def commit(self):
        pending, self._pending = self._pending, None
        if pending:
            self._send(pending, False)

    def rollback(self):
        self._pending = None

    def close(self):
        self._pending = None
        self.closed = True

    def __enter__(self):
        if self._pending is None:
            self._pending = []
        return self

    def __exit__(self, kind, value, tb):
        try:
            if kind is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()
        return None
