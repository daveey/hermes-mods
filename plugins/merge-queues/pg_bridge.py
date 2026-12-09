"""Stdlib SQLite-shaped connection to the restricted merge_queues CP schema.

Only the canonical history path can select Aurora. Selection is evaluated on every
connection so an already-running collector honors an Aurora-primary cutover.
Transport/schema errors propagate: primary mode never falls back to SQLite.
"""
from __future__ import annotations

import json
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
import urllib.error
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
    """The Store's DB-API subset; context bodies are actual atomic transactions."""
    def __init__(self, url, token, timeout=10, *, read_only=False):
        self.url, self.token, self.timeout = url, token, timeout
        self.read_only = read_only
        self.tx_id = None
        self.closed = False

    def _post(self, suffix, body):
        if self.closed:
            raise storage.ProgrammingError('connection is closed')
        cp = _aurora_cp()
        try:
            return cp['request_json'](
                self.url,
                self.token,
                'POST',
                '/v1/stores/pg-schema/merge_queues/' + suffix,
                body=body,
                timeout=self.timeout,
                urlopen_fn=urllib.request.urlopen,
            )
        except RuntimeError as exc:
            raise storage.OperationalError(str(exc)) from None
        except urllib.error.HTTPError as exc:
            # Do not include arbitrary server response bodies (or credentials) in errors.
            cls = storage.IntegrityError if exc.code == 409 else storage.OperationalError
            raise cls(f'merge-queues CP HTTP {exc.code}') from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise storage.OperationalError(f'merge-queues CP request failed ({type(exc).__name__})') from None

    def execute(self, sql, parameters=()):
        statement = {'sql': sql, 'params': list(parameters)}
        if self.tx_id is not None:
            result = self._post(f'tx/{self.tx_id}/exec', statement)
        else:
            result = self._post('exec', {'read_only': self.read_only, 'statements': [statement]})['results'][0]
        return Cursor(result)

    def executemany(self, sql, parameters):
        statement = {'sql': sql, 'params_list': [list(row) for row in parameters]}
        if self.tx_id is not None:
            result = self._post(f'tx/{self.tx_id}/exec', statement)
        else:
            result = self._post('exec', {'read_only': self.read_only, 'statements': [statement]})['results'][0]
        return Cursor(result)

    def executescript(self, script):
        # CP migrations own DDL. Check every table instead of masking a missing deployment.
        self._post('exec', {'read_only': True, 'statements': [
            {'sql': f'SELECT 1 FROM {table} LIMIT 0'} for table in TABLES
        ]})
        return Cursor({})

    def commit(self):
        if self.tx_id is not None:
            tx_id = self.tx_id
            try:
                self._post(f'tx/{tx_id}/commit', {})
            finally:
                self.tx_id = None

    def rollback(self):
        if self.tx_id is not None:
            tx_id, self.tx_id = self.tx_id, None
            self._post(f'tx/{tx_id}/rollback', {})

    def close(self):
        try:
            self.rollback()
        finally:
            self.closed = True

    def __enter__(self):
        if self.tx_id is None:
            self.tx_id = self._post('tx/begin', {'read_only': self.read_only})['tx_id']
        return self

    def __exit__(self, kind, value, tb):
        try:
            if kind is None:
                self.commit()
            else:
                try:
                    self.rollback()
                except storage.Error:
                    pass  # preserve the original failure; server TTL aborts lost transactions
        finally:
            self.close()
