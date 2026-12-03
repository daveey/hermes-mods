"""Stdlib SQLite-shaped connection to the restricted merge_queues CP schema.

Only the canonical history path can select Aurora. Selection is evaluated on every
connection so an already-running collector honors an Aurora-primary cutover.
Transport/schema errors propagate: primary mode never falls back to SQLite.
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

TRUTHY = {'1', 'true', 'yes', 'on'}
TABLES = ('snapshots', 'latest', 'merged', 'queue_seen', 'jobs', 'meta')


def _env_file(path):
    result = {}
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return result
    for line in lines:
        text = line.strip()
        if text.startswith('export '):
            text = text[7:].strip()
        if not text or text.startswith('#') or '=' not in text:
            continue
        key, value = text.split('=', 1)
        result[key.strip()] = value.strip().strip('\"').strip("'")
    return result


def aurora_config(path):
    home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve()
    if Path(path).expanduser().resolve() != home / 'merge-queues' / 'history.sqlite':
        return None
    # Environment overrides .env, which overrides the Aurora CP service env file.
    values = _env_file(home / 'aurora-cp.env')
    values.update(_env_file(home / '.env'))
    values.update(os.environ)
    # This schema is a singleton, not a per-profile namespace. Admission must be
    # explicitly configured once for its owner root; Aurora-primary alone cannot
    # opt another active profile into the same latest/meta/history key space.
    owner = values.get('HERMES_MERGE_QUEUES_AURORA_HOME', '').strip()
    if not owner or not Path(owner).expanduser().is_absolute():
        return None
    if Path(owner).expanduser().resolve() != home:
        return None
    if values.get('HERMES_AURORA_PRIMARY', values.get('HERMES_AURORA_STORES', '')).strip().lower() not in TRUTHY:
        return None
    url = values.get('HERMES_AURORA_CP_URL') or 'http://127.0.0.1:8780'
    token = (values.get('HERMES_AURORA_CP_TOKEN') or values.get('HERMES_CP_API_TOKEN')
             or values.get('HERMES_CONTROL_PLANE_TOKEN') or '')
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
            raise sqlite3.ProgrammingError('connection is closed')
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        req = urllib.request.Request(self.url + '/v1/stores/pg-schema/merge_queues/' + suffix,
                                     data=json.dumps(body).encode(), headers=headers, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            # Do not include arbitrary server response bodies (or credentials) in errors.
            cls = sqlite3.IntegrityError if exc.code == 409 else sqlite3.OperationalError
            raise cls(f'merge-queues CP HTTP {exc.code}') from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise sqlite3.OperationalError(f'merge-queues CP request failed ({type(exc).__name__})') from None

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
                except sqlite3.Error:
                    pass  # preserve the original failure; server TTL aborts lost transactions
        finally:
            self.close()
