"""Namespaced Slack workspace store over the restricted Control Plane SQL bridge.

Only canonical root/profile homes are eligible. Explicit fixture homes retain
SQLite, and a selected CP failure is never converted into a SQLite fallback.
"""
from __future__ import annotations
import importlib.util
import json
import os
import re
from pathlib import Path
import shlex
import socket
import sqlite3
import subprocess
import sys

TRUTHY = {'1', 'true', 'yes', 'on'}


def test_sqlite_allowed():
    # Some unittest fixtures deliberately clear os.environ while running under
    # pytest, so environment markers alone are not an accurate test boundary.
    return 'pytest' in sys.modules or _guard.pytest_live_aurora_blocked()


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


def _env(path):
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        line = line.strip()
        if line.startswith('export '):
            line = line[7:].lstrip()
        if '=' not in line or line.startswith('#'):
            continue
        key, value = line.split('=', 1)
        try:
            values = shlex.split(value, comments=True)
        except ValueError:
            continue
        if len(values) == 1:
            out[key.strip()] = values[0]
    return out


def _root(home):
    return home.parent.parent if home.parent.name == 'profiles' else home


def config(home):
    home = Path(home).expanduser().resolve()
    canonical = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve()
    roots = {_root(canonical), (Path.home() / '.hermes').resolve()}
    if not any(home == r or (home.parent == r / 'profiles') for r in roots):
        if test_sqlite_allowed():
            return None
        raise sqlite3.OperationalError('Aurora canonical home is required for the live Slack workspace store')
    root = _root(home)
    sources = [os.environ, _env(home / 'aurora-cp.env'), _env(home / '.env')]
    if root != home:
        sources += [_env(root / 'aurora-cp.env'), _env(root / '.env')]

    def value(*keys):
        return next((s[k].strip() for s in sources for k in keys if s.get(k, '').strip()), '')

    if value('HERMES_AURORA_PRIMARY').lower() not in TRUTHY:
        if test_sqlite_allowed():
            return None  # disposable test homes only; never a live runtime fallback
        raise sqlite3.OperationalError('Aurora primary is required for the live Slack workspace store')
    url = (value('HERMES_AURORA_CP_URL') or 'http://127.0.0.1:8780').rstrip('/')
    token = value('HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN')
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
            raise sqlite3.OperationalError('live Aurora access blocked under tests')
        result = super()._post(path, dict(payload, namespace=self.namespace))
        # The implicit partition key is not part of sqlite3.Row / SELECT *.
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
    return Connection(*cfg, namespace(home)) if cfg is not None else None
