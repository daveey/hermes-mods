"""Namespaced Slack workspace store over the restricted Control Plane SQL bridge.

Only canonical root/profile homes are eligible. Missing Aurora configuration
and transport failures fail closed; there is no local database backend.
"""
from __future__ import annotations
import importlib.util
import json
import os
import re
from pathlib import Path
import socket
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
    _storage_sys.modules[_storage_name] = storage
    try:
        _storage_spec.loader.exec_module(storage)
    except BaseException:
        _storage_sys.modules.pop(_storage_name, None)
        raise
else:
    storage = _storage_sys.modules[_storage_name]
import subprocess
import sys

TRUTHY = {'1', 'true', 'yes', 'on'}


def _load(path, name):
    name = f"{name}_{path.stat().st_mtime_ns}"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


_base = _load(Path(__file__).with_name('dbapi.py'), '_slack_workspace_cp_dbapi')
_guard = _load(Path(__file__).resolve().parents[1] / 'aurora_cp.py', '_slack_workspace_cp_guard')


def _root(home):
    return home.parent.parent if home.parent.name == 'profiles' else home


def config(home):
    home = Path(home).expanduser().resolve()
    canonical = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve()
    roots = {_root(canonical), (Path.home() / '.hermes').resolve()}
    if not any(home == r or (home.parent == r / 'profiles') for r in roots):
        raise storage.OperationalError('Aurora canonical home is required for the live Slack workspace store')
    root = _root(home)
    sources = [os.environ, _guard.read_root_env(home)]
    if root != home:
        sources.append(_guard.read_root_env(root))

    def value(*keys):
        return next((s[k].strip() for s in sources for k in keys if s.get(k, '').strip()), '')

    if value('HERMES_AURORA_PRIMARY').lower() not in TRUTHY:
        raise storage.OperationalError('Aurora primary is required for the live Slack workspace store')
    url = (value(*_guard.URL_KEYS) or _guard.DEFAULT_CP_URL).rstrip('/')
    token = value(*_guard.TOKEN_KEYS)
    if not token:
        raise storage.OperationalError('Aurora CP token is required for the live Slack workspace store')
    return url, token


def namespace(home):
    """Stable host + absolute home; override host label for unusual host renames."""
    host = os.environ.get('HERMES_SLACK_WORKSPACE_HOST', '').strip()
    if not host:
        if sys.platform == 'darwin':
            host = subprocess.run(['/usr/sbin/scutil', '--get', 'LocalHostName'],
                                  capture_output=True, text=True, timeout=2).stdout.strip()
        else:
            try:
                host = Path('/etc/machine-id').read_text().strip()
            except OSError:
                pass
    return json.dumps([host or socket.gethostname(), str(Path(home).expanduser().resolve())], separators=(',', ':'))


class Connection(_base.CPPostgresConnection):
    def __init__(self, url, token, ns):
        super().__init__(url, token, schema='slack_workspace', timeout=10)
        self.namespace = ns

    def _post(self, path, payload):
        # Belt-and-suspenders test isolation even if a fixture inherits PRIMARY
        # and production credentials. Only a disposable loopback endpoint passes.
        if _guard.pytest_live_aurora_blocked() and _guard.is_live_control_plane_url(self.base_url):
            raise storage.OperationalError('live Aurora access blocked under tests')
        result = super()._post(path, dict(payload, namespace=self.namespace))
        # The implicit partition key is not part of storage.Row / SELECT *.
        for item in result.get('results', [result]):
            for hidden in ('store_namespace',):
                cols = item.get('columns', [])
                if hidden in cols:
                    index = cols.index(hidden)
                    item['columns'] = cols[:index] + cols[index+1:]
                    item['rows'] = [row[:index] + row[index+1:] for row in item.get('rows', [])]
        return result

    def begin(self, *, read_only=None):
        if self.in_transaction:
            return
        super().begin(read_only=read_only)
        try:
            # Match BEGIN IMMEDIATE's cross-process serialization before any
            # conditional read, including when there is not yet a matching row.
            super().execute("SELECT pg_advisory_xact_lock(hashtextextended('slack_workspace:' || current_setting('hermes.store_namespace'), 0))")
        except BaseException:
            self.rollback()
            raise

    def execute(self, sql, parameters=()):
        parts = re.split(r"('(?:''|[^'])*'|\"(?:\"\"|[^\"])*\")", sql)
        def syntax(part):
            part = re.sub(r'\buser\b', '"user"', part, flags=re.I)
            return re.sub(r'\bAS\s+REAL\b', 'AS DOUBLE PRECISION', part, flags=re.I)
        sql = ''.join(syntax(part) if i % 2 == 0 else part for i, part in enumerate(parts))
        words = sql.lstrip().split(None, 1)
        # Slack uses sqlite3's default implicit DML transaction, not autocommit.
        if words and words[0].upper() in ('INSERT', 'UPDATE', 'DELETE', 'REPLACE'):
            self.begin()
        return super().execute(sql, parameters)

    def executemany(self, sql, parameters):
        self.begin()
        return super().executemany(sql, parameters)


def open_connection(home):
    cfg = config(home)
    return Connection(*cfg, namespace(home))
