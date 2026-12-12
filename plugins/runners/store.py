"""Validated runners records and health state through Aurora Control Plane only.

The path identifies the profile/namespace; it is never opened as a database.
Missing routing or credentials fail closed. Transactions stage detached records,
health, cache updates, and bounded retirements and flush one atomic CP batch;
nested scopes snapshot staging buffers for rollback. No local migrations,
backups, WAL files, or database fallback exist in the production client.

Retention, retirement protections, and last-put timestamps are enforced by the
canonical CP store. Tests exercise the client against an isolated protocol
reference reducer under tests/, not against a client-side SQLite backend.
"""
from contextlib import contextmanager
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import time
import urllib.parse

from .models import validate
from .pg_client import CPHTTPError, RunnersCPClient, aurora_runners_config

SCHEMA_VERSION = 2
DAY = 86400
# Indexed by runner_entity; queries must repeat this expression to use it.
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
    def __init__(self, path=None):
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
        aurora = aurora_runners_config(self.path)
        if aurora is None:
            raise StoreError('Aurora runners store is required; SQLite fallback retired')
        self.cp = RunnersCPClient(*aurora)
        self.is_aurora = True
        self.connection = None

    def active(self, kind):
        """Every active record of a kind, oldest put first; unbounded, unlike list()."""
        res = self.cp.request("GET", "/v1/stores/runners/records/active", params={"namespace": self.cp.namespace, "kind": kind})
        items = list(res.get("records", []))
        if self._tx_records:
            by_key = {doc.get("id"): (i, doc) for i, doc in enumerate(items) if isinstance(doc, dict) and "id" in doc}
            for (k, rkey), rec in self._tx_records.items():
                if k != kind:
                    continue
                if rec["active"]:
                    if rkey in by_key:
                        items[by_key[rkey][0]] = deepcopy(rec["payload"])
                    else:
                        items.append(deepcopy(rec["payload"]))
                elif rkey in by_key:
                    items[by_key[rkey][0]] = None
            items = [x for x in items if x is not None]
        if kind == "Runner":
            items = [r for r in items if r["id"] not in self._tx_retirements]
        return items

    def preload_health(self, runner_ids):
        """Prefetch health states in a single batch call (Aurora mode optimization)."""
        if not self.is_aurora:
            return
        ids = list(dict.fromkeys(runner_ids))
        if not ids:
            self._health_prefetch = {}
            return
        res = self.cp.request(
            "POST",
            "/v1/stores/runners/health/batch-get",
            payload={"namespace": self.cp.namespace, "runner_ids": ids},
        )
        states = res.get("states", {})
        self._health_prefetch = {rid: states.get(rid) for rid in ids}

    def save_health(self, runner_id, state):
        from dataclasses import asdict
        from .health import State
        validate('OpaqueID', runner_id)
        if not isinstance(state, State):
            raise StoreError('invalid_health_state')
        payload = json.loads(json.dumps(asdict(state), allow_nan=False))
        if self._depth > 0:
            self._tx_health[runner_id] = payload
        else:
            self.cp.request(
                "PUT",
                f"/v1/stores/runners/health/{urllib.parse.quote(runner_id, safe='')}",
                payload={"namespace": self.cp.namespace, "payload": payload},
            )
        if self._health_prefetch is not None:
            self._health_prefetch[runner_id] = payload
        return

    def load_health(self, runner_id):
        from .health import State
        if runner_id in self._tx_health:
            return State(**self._tx_health[runner_id])
        if self._health_prefetch is not None and runner_id in self._health_prefetch:
            val = self._health_prefetch[runner_id]
            return State(**val) if val else State()
        res = self.cp.request(
            "GET",
            f"/v1/stores/runners/health/{urllib.parse.quote(runner_id, safe='')}",
            params={"namespace": self.cp.namespace},
        )
        val = res.get("payload")
        if self._health_prefetch is not None:
            self._health_prefetch[runner_id] = val
        return State(**val) if val else State()

    def close(self):
        if self.connection is not None:
            self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _flush_aurora_tx(self):
        if not (self._tx_records or self._tx_health or self._tx_cache or self._tx_retirements):
            return
        payload = {
            "namespace": self.cp.namespace,
            "records": list(self._tx_records.values()),
            "health": [{"runner_id": rid, "payload": p} for rid, p in self._tx_health.items()],
            "cache": [{"key": k, "payload": v} for k, v in self._tx_cache.items()],
        }
        try:
            endpoint = "/v1/stores/runners/records/batch-commit"
            if self._tx_retirements:
                endpoint += "-retire"
                payload["retirements"] = list(self._tx_retirements.values())
            self.cp.request("POST", endpoint, payload=payload, timeout=60.0)
        except CPHTTPError as exc:
            if exc.status == 409 and exc.detail:
                raise StoreError(exc.detail) from exc
            raise
        self._tx_retirements.clear()
        self._tx_records.clear()
        self._tx_health.clear()
        self._tx_cache.clear()

    @contextmanager
    def transaction(self):
        """Stage an atomic CP batch; nested scopes roll back their own buffers."""
        outer = self._depth == 0
        snap_records = dict(self._tx_records)
        snap_health = dict(self._tx_health)
        snap_cache = dict(self._tx_cache)
        snap_retirements = dict(self._tx_retirements)
        snap_tombstones = deepcopy(self._tombstone_cache)
        snap_prefetch = deepcopy(self._health_prefetch)
        self._depth += 1
        try:
            yield self
            if outer:
                self._flush_aurora_tx()
        except BaseException:
            if outer:
                self._tx_records.clear()
                self._tx_health.clear()
                self._tx_cache.clear()
                self._tx_retirements.clear()
            else:
                self._tx_records = snap_records
                self._tx_health = snap_health
                self._tx_cache = snap_cache
                self._tx_retirements = snap_retirements
            self._tombstone_cache = snap_tombstones
            self._health_prefetch = snap_prefetch
            raise
        finally:
            self._depth -= 1
            if outer:
                self._health_prefetch = None
                self._tombstone_cache.clear()
        return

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
        serialized = json.loads(json.dumps(value, allow_nan=False))
        active_flag = bool(_active(kind, value))
        if self._depth > 0:
            if kind == 'Runner' and self.tombstone(key) is not None:
                raise StoreError('retired_identity')
            self._tx_records[(kind, key)] = {
                "kind": kind,
                "key": key,
                "payload": serialized,
                "updated_at": float(stamp),
                "active": active_flag,
            }
            return value
        try:
            self.cp.request(
                "POST",
                "/v1/stores/runners/records/put",
                payload={
                    "namespace": self.cp.namespace,
                    "kind": kind,
                    "key": key,
                    "payload": serialized,
                    "updated_at": float(stamp),
                    "active": active_flag,
                },
            )
        except CPHTTPError as exc:
            if exc.status == 409 and exc.detail:
                raise StoreError(exc.detail) from exc
            raise
        return value

    def get(self, kind, key):
        if kind == "Runner" and key in self._tx_retirements:
            return None
        if (kind, key) in self._tx_records:
            return deepcopy(self._tx_records[(kind, key)]["payload"])
        res = self.cp.request(
            "GET",
            "/v1/stores/runners/records/get",
            params={"namespace": self.cp.namespace, "kind": kind, "key": key},
        )
        return res.get("payload")

    def list(self, kind, *, limit=1000):
        if type(limit) is not int or not 0 <= limit <= 10000:
            raise StoreError('invalid_limit')
        res = self.cp.request(
            "GET",
            "/v1/stores/runners/records/list",
            params={"namespace": self.cp.namespace, "kind": kind, "limit": limit},
        )
        return list(res.get("records", []))

    def put_times(self, kind):
        res = self.cp.request(
            "GET",
            "/v1/stores/runners/records/put-times",
            params={"namespace": self.cp.namespace, "kind": kind},
        )
        times = dict(res.get("times", {}))
        for (k, rkey), rec in self._tx_records.items():
            if k == kind:
                times[rkey] = float(rec["updated_at"])
        return times

    def tombstone(self, runner_id):
        if self._depth > 0 and runner_id in self._tombstone_cache:
            return deepcopy(self._tombstone_cache[runner_id])
        res = self.cp.request(
            "GET",
            f"/v1/stores/runners/tombstones/{urllib.parse.quote(runner_id, safe='')}",
            params={"namespace": self.cp.namespace},
        )
        val = res.get("payload")
        if self._depth > 0:
            self._tombstone_cache[runner_id] = val
        return val

    def retire_runner(self, runner_id, *, at=None, expected_updated_at=None):
        stamp = _timestamp(at)
        if self._depth > 0:
            existing = self.tombstone(runner_id)
            if existing is not None:
                return existing
            runner = self.get('Runner', runner_id)
            if runner is None:
                raise StoreError('not_found')
            if runner_id not in self._tx_retirements and len(self._tx_retirements) >= 64:
                raise StoreError('retirement_batch_limit')
            if expected_updated_at is None:
                expected_updated_at = self.put_times('Runner').get(runner_id)
            if expected_updated_at is None:
                raise StoreError('missing_listing_timestamp')
            expected_updated_at = _timestamp(expected_updated_at)
            marker = {k: runner[k] for k in ('id', 'provider', 'endpoint', 'scope_id', 'provider_runner_id', 'lifecycle', 'replacement_of')}
            marker['retired_at'] = stamp
            self._tx_retirements[runner_id] = dict(runner_id=runner_id, at=float(stamp), expected_updated_at=float(expected_updated_at))
            self._tx_records.pop(('Runner', runner_id), None)
            self._tombstone_cache[runner_id] = marker
            return deepcopy(marker)
        try:
            res = self.cp.request(
                "POST",
                "/v1/stores/runners/retire",
                payload={"namespace": self.cp.namespace, "runner_id": runner_id, "at": float(stamp)},
            )
        except CPHTTPError as exc:
            if exc.status in (404, 409) and exc.detail:
                raise StoreError(exc.detail) from exc
            raise
        marker = res["marker"]
        self._tx_records.pop(('Runner', runner_id), None)
        if self._depth > 0:
            self._tombstone_cache[runner_id] = marker
        return marker

    def prune(self, *, now=None, observations_days=30, audit_days=90, retired_days=30,
              raw_observation_days=2, churn_days=1):
        # CP also retires unbound elastic registrations last seen >1 hour ago,
        # even when their scope has not received complete absence enumerations.
        # Fixed machines and active work/reservations are excluded server-side.
        stamp = _timestamp(now)
        for value in (observations_days, audit_days, retired_days, raw_observation_days, churn_days):
            if type(value) is not int or value < 1:
                raise StoreError('invalid_retention')
        if self._depth > 0:
            raise StoreError('aurora_transaction_prune_unsupported')
        res = self.cp.request(
            "POST",
            "/v1/stores/runners/prune",
            payload={
                "namespace": self.cp.namespace,
                "now": float(stamp),
                "observations_days": observations_days,
                "audit_days": audit_days,
                "retired_days": retired_days,
                "raw_observation_days": raw_observation_days,
                "churn_days": churn_days,
            },
            timeout=60.0,
        )
        return int(res.get("removed", 0))