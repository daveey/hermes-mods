"""Test-only SQL reference reducer for the fake runners Control Plane.

Kept independent from the CP client so domain/retention tests exercise the real
production request path against an isolated transactional reference backend.
Historical migration fixtures target this reducer explicitly, never Store.
No production module imports this file.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
import math
import os
import re
from pathlib import Path
import sqlite3
import time
import urllib.parse
import uuid
from plugins.runners.models import validate
SCHEMA_VERSION = 2
DAY = 86400
ENTITY = "json_extract(payload,'$.entity_id')"

class StoreError(RuntimeError):
    pass

def _timestamp(value):
    value = time.time() if value is None else value
    if type(value) not in (int, float) or not math.isfinite(value):
        raise StoreError('invalid_timestamp')
    return value

def _active(kind, value):
    if kind == 'Job':
        return value['status'] not in ('concluded', 'cancelled')
    if kind == 'Repair':
        return value['state'] not in ('closed', 'failed')
    if kind == 'Incident':
        return value['resolved_at'] is None
    return kind not in ('Observation', 'Transition')

class Store:

    def __init__(self, path=None, *, check_same_thread=True):
        self.path = Path(path) if path is not None else Path(os.environ.get('HERMES_HOME', Path.home() / '.hermes')) / 'runners' / 'state.sqlite'
        self.backup_path = None
        self._depth = 0
        self._serial = 0
        self._tx_records: dict[tuple[str, str], dict] = {}
        self._tx_health: dict[str, dict] = {}
        self._tx_cache: dict[str, str] = {}
        self._tx_retirements: dict[str, dict] = {}
        self._health_prefetch: dict[str, dict | None] | None = None
        self._tombstone_cache: dict[str, dict | None] = {}
        self.cp = None
        self.is_aurora = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = os.open(str(self.path) + '.migration.lock', os.O_CREAT | os.O_RDWR, 384)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            existed = self.path.exists() and self.path.stat().st_size > 0
            self.connection = sqlite3.connect(self.path, isolation_level=None, timeout=10, check_same_thread=check_same_thread)
            try:
                version = self.connection.execute('PRAGMA user_version').fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise StoreError('future_schema')
                os.chmod(self.path, 384)
                if version < SCHEMA_VERSION:
                    if existed:
                        self.backup_path = self.path.with_name(self.path.name + f'.pre-v{SCHEMA_VERSION}-' + uuid.uuid4().hex + '.bak')
                        fd = os.open(self.backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 384)
                        os.close(fd)
                        with sqlite3.connect(self.backup_path) as backup:
                            self.connection.backup(backup)
                        os.chmod(self.backup_path, 384)
                    self._migrate(version)
                self.connection.execute('PRAGMA journal_mode=WAL').fetchone()
                self.connection.execute('PRAGMA synchronous=FULL')
                self.connection.execute('PRAGMA foreign_keys=ON')
                os.chmod(self.path, 384)
            except BaseException:
                self.connection.close()
                raise
        finally:
            os.close(lock)

    def _migrate(self, version):
        if version not in (0, 1):
            raise StoreError('unsupported_schema')
        self.connection.execute('BEGIN IMMEDIATE')
        try:
            if version == 0:
                self.connection.execute('CREATE TABLE runner_records (\n                    kind TEXT NOT NULL, record_key TEXT NOT NULL, payload TEXT NOT NULL,\n                    updated_at REAL NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),\n                    PRIMARY KEY(kind,record_key))')
                self.connection.execute('CREATE INDEX runner_retention ON runner_records(kind,active,updated_at)')
                self.connection.execute('CREATE TABLE runner_tombstones (\n                    record_key TEXT PRIMARY KEY, payload TEXT NOT NULL, retired_at REAL NOT NULL)')
                self.connection.execute('CREATE TABLE health_states (runner_id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            self.connection.execute(f'CREATE INDEX IF NOT EXISTS runner_entity ON runner_records(kind,{ENTITY},updated_at)')
            if version == 1:
                self._resolve_duplicate_contexts(_timestamp(None))
            self.connection.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
            self.connection.execute('COMMIT')
        except BaseException:
            self.connection.execute('ROLLBACK')
            raise

    def _resolve_duplicate_contexts(self, stamp):
        """Schema-v1 collectors minted a new investigation context each tick once
        more than 1000 incidents existed (a capped list() lookup). Keep the newest
        open context per entity, plus any a repair names or that carries
        transitions; mark the other empty duplicates resolved (resolved_at=`stamp`).
        updated_at is kept: this is no put, so the existing resolved-incident
        retention (30 days from the last put) removes them, and the open context
        stays first in newest-first history. Nothing is deleted here."""
        referenced = set()
        if self.connection.execute("SELECT 1 FROM sqlite_master WHERE name='repair_domain_records'").fetchone():
            referenced = {r[0] for r in self.connection.execute("SELECT json_extract(payload,'$.incident_id') FROM repair_domain_records")}
        resolved_at = datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z')
        self.connection.execute('CREATE TEMP TABLE runner_keep (record_key TEXT PRIMARY KEY)')
        try:
            self.connection.executemany('INSERT OR IGNORE INTO runner_keep VALUES (?)', ((k,) for k in referenced if k))
            self.connection.execute(f"INSERT OR IGNORE INTO runner_keep\n                SELECT record_key FROM (SELECT record_key, row_number() OVER (\n                    PARTITION BY {ENTITY} ORDER BY updated_at DESC, record_key DESC) AS rank\n                    FROM runner_records WHERE kind='Incident' AND active=1\n                    AND json_extract(payload,'$.dimension')='investigation') WHERE rank=1")
            self.connection.execute("UPDATE runner_records\n                SET payload=json_set(payload,'$.resolved_at',?), active=0\n                WHERE kind='Incident' AND active=1\n                AND json_extract(payload,'$.dimension')='investigation'\n                AND json_array_length(payload,'$.transitions')=0\n                AND record_key NOT IN (SELECT record_key FROM runner_keep)", (resolved_at,))
        finally:
            self.connection.execute('DROP TABLE temp.runner_keep')

    def active(self, kind):
        """Every active record of a kind, oldest put first; unbounded, unlike list()."""
        return [json.loads(row[0]) for row in self.connection.execute('SELECT payload FROM runner_records WHERE kind=? AND active=1 ORDER BY updated_at, record_key', (kind,))]

    def save_health(self, runner_id, state):
        from dataclasses import asdict
        from plugins.runners.health import State
        validate('OpaqueID', runner_id)
        if not isinstance(state, State):
            raise StoreError('invalid_health_state')
        with self.transaction():
            self.connection.execute('INSERT INTO health_states VALUES (?,?) ON CONFLICT(runner_id) DO UPDATE SET payload=excluded.payload', (runner_id, json.dumps(asdict(state), allow_nan=False)))

    def load_health(self, runner_id):
        from plugins.runners.health import State
        row = self.connection.execute('SELECT payload FROM health_states WHERE runner_id=?', (runner_id,)).fetchone()
        return State(**json.loads(row[0])) if row else State()

    def close(self):
        if self.connection is not None:
            self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE outer write transaction; inner scopes are savepoints."""
        self._serial += 1
        savepoint = f'nested_{self._serial}'
        outer = self._depth == 0
        self.connection.execute('BEGIN IMMEDIATE' if outer else f'SAVEPOINT {savepoint}')
        self._depth += 1
        try:
            version = self.connection.execute('PRAGMA user_version').fetchone()[0]
            if version != SCHEMA_VERSION:
                raise StoreError('future_schema' if version > SCHEMA_VERSION else 'unsupported_schema')
            yield self
            self.connection.execute('COMMIT' if outer else f'RELEASE SAVEPOINT {savepoint}')
        except BaseException:
            if outer:
                self.connection.execute('ROLLBACK')
            else:
                self.connection.execute(f'ROLLBACK TO SAVEPOINT {savepoint}')
                self.connection.execute(f'RELEASE SAVEPOINT {savepoint}')
            raise
        finally:
            self._depth -= 1

    def put(self, kind, document, *, key=None, at=None):
        value = validate(kind, document)
        if not isinstance(value, dict):
            raise StoreError('record_requires_object')
        key = value.get('id') if key is None else key
        if key is None:
            raise StoreError('record_requires_key')
        if 'id' in value and key != value['id']:
            raise StoreError('identity_mismatch')
        if kind == 'Host':
            validate('Owner', dict(gateway_id=key, profile='validation', owner_epoch=1, config_revision=1))
        else:
            validate('OpaqueID', key)
        stamp = _timestamp(at)
        with self.transaction():
            if kind == 'Runner' and self.tombstone(key) is not None:
                raise StoreError('retired_identity')
            self.connection.execute('INSERT INTO runner_records VALUES (?,?,?,?,?)\n                ON CONFLICT(kind,record_key) DO UPDATE SET payload=excluded.payload,\n                updated_at=excluded.updated_at,active=excluded.active', (kind, key, json.dumps(value, allow_nan=False), stamp, int(_active(kind, value))))
        return value

    def get(self, kind, key):
        row = self.connection.execute('SELECT payload FROM runner_records WHERE kind=? AND record_key=?', (kind, key)).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, kind, *, limit=1000):
        if type(limit) is not int or not 0 <= limit <= 10000:
            raise StoreError('invalid_limit')
        return [json.loads(row[0]) for row in self.connection.execute('SELECT payload FROM runner_records WHERE kind=? ORDER BY record_key LIMIT ?', (kind, limit))]

    def put_times(self, kind):
        return dict(self.connection.execute('SELECT record_key, updated_at FROM runner_records WHERE kind=?', (kind,)))

    def tombstone(self, runner_id):
        row = self.connection.execute('SELECT payload FROM runner_tombstones WHERE record_key=?', (runner_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def retire_runner(self, runner_id, *, at=None, expected_updated_at=None):
        stamp = _timestamp(at)
        with self.transaction():
            runner = self.get('Runner', runner_id)
            if runner is None:
                if self.tombstone(runner_id) is not None:
                    return self.tombstone(runner_id)
                raise StoreError('not_found')
            for kind, payload in self.connection.execute("SELECT kind,payload FROM runner_records WHERE active=1 AND kind IN ('Job','Repair')"):
                value = json.loads(payload)
                if kind == 'Job' and value['assigned_runner_id'] == runner_id or (kind == 'Repair' and value['entity_id'] == runner_id):
                    raise StoreError('active_work')
            marker = {k: runner[k] for k in ('id', 'provider', 'endpoint', 'scope_id', 'provider_runner_id', 'lifecycle', 'replacement_of')}
            marker['retired_at'] = stamp
            self.connection.execute('INSERT INTO runner_tombstones VALUES (?,?,?)', (runner_id, json.dumps(marker), stamp))
            self.connection.execute("DELETE FROM runner_records WHERE kind='Runner' AND record_key=?", (runner_id,))
            if runner['lifecycle'] in ('ephemeral', 'jit'):
                ids = [row[0] for row in self.connection.execute(f"SELECT record_key FROM runner_records WHERE kind='Observation' AND {ENTITY}=?", (runner_id,))]
                transitions = []
                observation_ids = set(ids)
                for key, payload in self.connection.execute("SELECT record_key,payload FROM runner_records WHERE kind='Transition'") if ids else ():
                    if json.loads(payload)['observation_id'] in observation_ids:
                        transitions.append(key)
                self.connection.executemany("DELETE FROM runner_records WHERE kind='Observation' AND record_key=?", ((key,) for key in ids))
                self.connection.executemany("DELETE FROM runner_records WHERE kind='Transition' AND record_key=?", ((key,) for key in transitions))
            return marker

    def prune(self, *, now=None, observations_days=30, audit_days=90, retired_days=30, raw_observation_days=2, churn_days=1):
        stamp = _timestamp(now)
        for value in (observations_days, audit_days, retired_days, raw_observation_days, churn_days):
            if type(value) is not int or value < 1:
                raise StoreError('invalid_retention')
        with self.transaction():
            removed = 0
            # Protocol reference for CP's one-hour unbound elastic TTL. A health
            # processing timestamp is not a positive provider sighting.
            for row in self.active('Runner'):
                name = row.get('display_name', '').lower()
                if row.get('host_id') or row.get('lifecycle') == 'persistent' or not (name.startswith(('blacksmith', 'nsc-')) or re.fullmatch(r'.+[-_]i-[0-9a-f]{8,}(-.*)?', name)):
                    continue
                if self.connection.execute("SELECT 1 FROM sqlite_master WHERE name='repair_domain_records'").fetchone() and self.connection.execute(
                    "SELECT 1 FROM repair_domain_records WHERE active=1 AND scope=?",
                    ('runner:' + row['id'],),
                ).fetchone():
                    continue
                listed = self.put_times('Runner')[row['id']]
                state = self.load_health(row['id'])
                if listed >= stamp - 3600 or (state.at is not None and state.at >= stamp - 3600):
                    continue
                try:
                    self.retire_runner(row['id'], at=stamp)
                except StoreError as exc:
                    if str(exc) != 'active_work':
                        raise
                else:
                    removed += 1
            referenced = "SELECT json_extract(payload,'$.incident_id') AS k FROM runner_records WHERE kind='Repair'"
            if self.connection.execute("SELECT 1 FROM sqlite_master WHERE name='repair_domain_records'").fetchone():
                referenced += " UNION SELECT json_extract(payload,'$.incident_id') FROM repair_domain_records"
            referenced = f'SELECT k FROM ({referenced}) WHERE k IS NOT NULL'
            removed += self.connection.execute(f"DELETE FROM runner_records WHERE kind='Incident' AND active=0 AND updated_at < ?\n                AND json_extract(payload,'$.dimension')='investigation'\n                AND json_array_length(payload,'$.transitions')=0\n                AND record_key NOT IN ({referenced})", (stamp - churn_days * DAY,)).rowcount
            for kinds, days in [(('Observation',), min(raw_observation_days, observations_days)), (('Transition', 'Incident'), observations_days), (('Job', 'Repair'), audit_days)]:
                marks = ','.join(('?' for _ in kinds))
                removed += self.connection.execute(f'DELETE FROM runner_records WHERE active=0 AND kind IN ({marks}) AND updated_at < ?', (*kinds, stamp - days * DAY)).rowcount
            self.connection.execute('DELETE FROM health_states WHERE runner_id IN (SELECT record_key FROM runner_tombstones WHERE retired_at < ?)', (stamp - retired_days * DAY,))
            removed += self.connection.execute('DELETE FROM runner_tombstones WHERE retired_at < ?', (stamp - retired_days * DAY,)).rowcount
            return removed