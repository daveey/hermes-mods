"""Namespaced Inbox sidecar over the restricted Control Plane SQL bridge.

Only canonical root/profile homes are eligible. Missing Aurora configuration
and transport failures fail closed; there is no local database backend.
"""
from __future__ import annotations
import importlib.util
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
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
    import threading
    name = f"{name}_{path.stat().st_mtime_ns}"
    mod = sys.modules.get(name)
    if mod is None or getattr(mod, '_hermes_loading', False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(name)
            if mod is None or getattr(mod, '_hermes_loading', False):
                spec = importlib.util.spec_from_file_location(name, path)
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                prev = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if prev is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = prev
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
    return mod


_base = _load(Path(__file__).with_name('dbapi.py'), '_inbox_cp_dbapi')
_guard = _load(Path(__file__).resolve().parents[1] / 'aurora_cp.py', '_inbox_cp_guard')


def _root(home):
    return home.parent.parent if home.parent.name == 'profiles' else home


def config(home):
    home = Path(home).expanduser().resolve()
    canonical = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve()
    roots = {_root(canonical), (Path.home() / '.hermes').resolve()}
    if not any(home == r or (home.parent == r / 'profiles') for r in roots):
        raise storage.OperationalError('Aurora canonical home is required for the live Inbox store')
    root = _root(home)
    sources = [os.environ, _guard.read_root_env(home)]
    if root != home:
        sources.append(_guard.read_root_env(root))

    def value(*keys):
        return next((s[k].strip() for s in sources for k in keys if s.get(k, '').strip()), '')

    if value('HERMES_AURORA_PRIMARY').lower() not in TRUTHY:
        raise storage.OperationalError('Aurora primary is required for the live Inbox store')
    url = (value(*_guard.URL_KEYS) or _guard.DEFAULT_CP_URL).rstrip('/')
    token = value(*_guard.TOKEN_KEYS)
    if not token:
        raise storage.OperationalError('Aurora CP token is required for the live Inbox store')
    return url, token


def namespace(home):
    """Stable host + absolute home; override host label for unusual host renames."""
    host = os.environ.get('HERMES_INBOX_HOST', '').strip()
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
        super().__init__(url, token, schema='inbox', timeout=10)
        self.namespace = ns

    def _post(self, path, payload):
        # Belt-and-suspenders test isolation even if a fixture inherits PRIMARY
        # and production credentials. Only a disposable loopback endpoint passes.
        if _guard.pytest_live_aurora_blocked() and _guard.is_live_control_plane_url(self.base_url):
            raise storage.OperationalError('live Aurora access blocked under tests')
        result = super()._post(path, dict(payload, namespace=self.namespace))
        # The implicit partition key is not part of storage.Row / SELECT *.
        for item in result.get('results', [result]):
            for hidden in ('store_namespace', 'rowid'):
                cols = item.get('columns', [])
                if hidden in cols:
                    index = cols.index(hidden)
                    item['columns'] = cols[:index] + cols[index+1:]
                    item['rows'] = [row[:index] + row[index+1:] for row in item.get('rows', [])]
        return result

    def _get(self, path, **query):
        """Fresh typed reads only; never replace a transaction's SQL snapshot."""
        if self._closed or self.in_transaction:
            raise storage.ProgrammingError('typed Inbox read requires an open non-transactional connection')
        if _guard.pytest_live_aurora_blocked() and _guard.is_live_control_plane_url(self.base_url):
            raise storage.OperationalError('live Aurora access blocked under tests')
        query['namespace'] = self.namespace
        req = urllib.request.Request(
            self.base_url + path + '?' + urllib.parse.urlencode(query),
            headers={'Accept': 'application/json', 'Authorization': f'Bearer {self.token}'},
            method='GET',
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError('expected object')
            return result
        except urllib.error.HTTPError as exc:
            error = storage.OperationalError(f'Inbox typed read HTTP {exc.code}')
            error.http_status = exc.code
            raise error from None
        except (OSError, ValueError) as exc:
            raise storage.OperationalError('Inbox typed read failed') from exc

    def list_items(self, *, state='open'):
        """Fetch all pages, retaining the existing newest-first display ordering."""
        items, after = [], None
        while True:
            query = {'state': state, 'limit': 500}
            if after is not None:
                query['after'] = after
            page = self._get('/v1/stores/inbox/items', **query)
            rows, next_after = page.get('items'), page.get('next_after')
            if (not isinstance(rows, list) or 'next_after' not in page
                    or any(not isinstance(row, dict) or not isinstance(row.get('session_id'), str)
                           or not isinstance(row.get('updated_at'), (int, float)) for row in rows)):
                raise storage.OperationalError('invalid Inbox item page')
            ids = [row['session_id'] for row in rows]
            if (ids != sorted(set(ids)) or (ids and after is not None and ids[0] <= after)
                    or (next_after is not None and (not ids or next_after != ids[-1]))):
                raise storage.OperationalError('invalid Inbox pagination')
            items.extend(rows)
            if next_after is None:
                return sorted(items, key=lambda row: row['updated_at'], reverse=True)
            after = next_after

    def display_metadata(self):
        """One read-only SQL batch for display rows and tracking metadata.

        Never used by mutation/conditional reads or transaction snapshots.
        """
        if self._closed or self.in_transaction or not self.read_only:
            raise storage.ProgrammingError('display batch requires a read-only connection')
        result = self._post('/v1/stores/pg-schema/inbox/exec', {
            'read_only': True,
            'statements': [
                {'sql': "SELECT * FROM items WHERE state='open' ORDER BY updated_at DESC", 'params': []},
                {'sql': "SELECT target_key, session_id, updated_at FROM discussions "
                        "UNION ALL SELECT NULL AS target_key, session_id, updated_at FROM items "
                        "ORDER BY updated_at DESC", 'params': []},
            ],
        })
        parts = result.get('results', [])
        if len(parts) != 2:
            raise storage.OperationalError('invalid display metadata batch')
        return tuple(_base.PGCursor(p['columns'], p['rows'], p.get('rowcount', -1), True).fetchall()
                     for p in parts)

    def get_item(self, session_id):
        try:
            row = self._get('/v1/stores/inbox/items/' + urllib.parse.quote(session_id, safe=''))
        except storage.OperationalError as exc:
            if getattr(exc, 'http_status', None) == 404:
                return None
            raise
        if row.get('session_id') != session_id:
            raise storage.OperationalError('invalid Inbox item response')
        return row

    def observed_version(self):
        """A <=2s server-cached watermark, exclusively for background UI polls.

        API writes keep their immediate fresh /exec check; transactions and
        conditional reads never enter this method.
        """
        if self.in_transaction:
            raise storage.ProgrammingError('cannot observe inside a transaction')
        try:
            result = self._post('/v1/stores/pg-schema/inbox/observe', {})
        except storage.OperationalError as exc:
            if getattr(exc, 'http_status', None) != 404:
                raise
            return self.execute('SELECT version FROM change_version').fetchone()[0]
        try:
            version = result['results'][0]['rows'][0][0]
            if type(version) is not int or version < 0:
                raise ValueError('invalid observation version')
            return version
        except (KeyError, IndexError, TypeError, ValueError):
            raise storage.OperationalError('invalid Inbox change observation') from None

    def _segment_prefix(self):
        # Serialize the buffered write segment per namespace, like BEGIN IMMEDIATE did. The lock
        # lives only for the one atomic /exec request; reads before it are not covered, so
        # read-check-write callers must use guarded statements (WHERE state=... + rowcount).
        return [{"sql": "SELECT pg_advisory_xact_lock(hashtextextended('inbox:' || current_setting('hermes.store_namespace'), 0))", "params": []}]

    def execute(self, sql, parameters=()):
        # Attached SQLite references become this connection's CP search_path;
        # leave prompt/literal text byte-for-byte intact.
        parts = re.split(r"('(?:''|[^'])*')", sql)
        sql = ''.join(re.sub(r'\binbox\.', '', part) if i % 2 == 0 else part
                      for i, part in enumerate(parts))
        words = sql.lstrip().split(None, 1)
        # Inbox uses sqlite3's default implicit DML transaction, not autocommit.
        if words and words[0].upper() in ('INSERT', 'UPDATE', 'DELETE', 'REPLACE'):
            self.begin()
        return super().execute(sql, parameters)

    def executemany(self, sql, parameters):
        self.begin()
        return super().executemany(sql, parameters)


def read_connection(home, *, timeout=10):
    remote = open_connection(home)
    remote.read_only = True
    remote.timeout = timeout
    return remote


class ProjectsConnection(_base.CPPostgresConnection):
    """Read-only social/project routing over the already-migrated projects store."""
    def __init__(self, url, token, profile):
        super().__init__(url, token, schema='projects', read_only=True, timeout=5)
        self.profile = profile

    def _post(self, path, payload):
        if _guard.pytest_live_aurora_blocked() and _guard.is_live_control_plane_url(self.base_url):
            raise storage.OperationalError('live Aurora access blocked under tests')
        return super()._post(path, dict(payload, profile=self.profile))


def project_connection(home):
    cfg = config(home)
    home = Path(home)
    return ProjectsConnection(*cfg, home.name if home.parent.name == 'profiles' else 'default')


def open_connection(home):
    cfg = config(home)
    return Connection(*cfg, namespace(home))
