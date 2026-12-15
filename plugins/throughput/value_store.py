"""Append-only Value Throughput ledger: ``<hermes root>/cache/throughput/value.sqlite``.

Tracks:
* ``value_items``: one row per scored/tracked Kanban card or interactive session (initial estimate,
  settled score, delivery factor, self-regression flag, rationale, retry backoff).
* ``value_events``: timestamped signed value deltas (``settled``, ``failure``, ``rework``,
  ``regression_clawback``, ``human_override``) with deterministic idempotent ``event_id`` keys.
* ``calibration_examples``: human overrides persisted as few-shot anchors for the scoring judge
  (never pruned by retention).
* ``value_meta``: small key/value bookkeeping.
"""
from __future__ import annotations

import contextlib
import copy
import math
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from .overhead import classify_card_category
from .store import _load_helper_vars

_PG = _load_helper_vars(Path(__file__).with_name('pg_bridge.py'))

RETENTION_S = 14 * 24 * 3600  # 14 days for time-series events (covers 7d charts + regression lookbacks)
ITEM_RETENTION_S = 90 * 24 * 3600  # 90 days for item metadata so past session values stay visible in Desktop
MAX_CALIBRATION_PROMPT = 12

VALID_ITEM_KINDS = frozenset({"card", "session"})
VALID_EVENT_KINDS = frozenset({"settled", "failure", "rework", "regression_clawback", "human_override"})
VALID_STATUSES = frozenset({"pending", "estimated", "settled", "skipped", "delegated"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS value_items (
    item_id            TEXT PRIMARY KEY,
    kind               TEXT NOT NULL,
    title              TEXT NOT NULL DEFAULT '',
    gateway            TEXT NOT NULL DEFAULT 'local',
    parent_id          TEXT,
    created_at         REAL NOT NULL,
    completed_at       REAL,
    est_value          REAL,
    settled_value      REAL,
    delivery_factor    REAL,
    is_self_regression INTEGER NOT NULL DEFAULT 0,
    caused_by          TEXT,
    rationale          TEXT NOT NULL DEFAULT '',
    status             TEXT NOT NULL DEFAULT 'pending',
    scorer_model       TEXT,
    retry_after        REAL NOT NULL DEFAULT 0,
    attempts           INTEGER NOT NULL DEFAULT 0,
    updated_at         REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS value_items_by_status ON value_items(status, retry_after, updated_at);
CREATE INDEX IF NOT EXISTS value_items_by_time ON value_items(created_at);

CREATE TABLE IF NOT EXISTS value_events (
    event_id    TEXT PRIMARY KEY,
    item_id     TEXT NOT NULL,
    item_kind   TEXT NOT NULL,
    event_kind  TEXT NOT NULL,
    delta       REAL NOT NULL,
    raw_score   REAL,
    gateway     TEXT NOT NULL DEFAULT 'local',
    title       TEXT NOT NULL DEFAULT '',
    rationale   TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS value_events_by_time ON value_events(created_at);
CREATE INDEX IF NOT EXISTS value_events_by_item ON value_events(item_id, created_at);

CREATE TABLE IF NOT EXISTS calibration_examples (
    item_id         TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    context_snippet TEXT NOT NULL DEFAULT '',
    old_score       REAL,
    new_score       REAL NOT NULL,
    reason          TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS value_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def value_path(root: Path) -> Path:
    return Path(root) / "cache" / "throughput" / "value.sqlite"


def clamp_score(value: Any) -> float:
    """Clamp a value rating into [0.0, 10.0], rounded to 1 decimal place."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"score must be a number in [0, 10], got {value!r}")
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"score must be finite, got {value!r}")
    return round(min(10.0, max(0.0, v)), 1)


def clamp_delivery(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 1.0
    v = float(value)
    if not math.isfinite(v):
        return 1.0
    return round(min(1.0, max(0.0, v)), 2)


def make_item_id(kind: str, raw_id: str) -> str:
    raw = str(raw_id).strip()
    if raw.startswith(("card:", "session:")):
        return raw
    return f"{kind}:{raw}"


class ValueStore:
    """Thread-safe Aurora store for Value Throughput items, events, and calibrations."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._efficiency_lock = threading.Lock()
        self._efficiency_cache: dict[int, tuple[float, Optional[dict[str, Any]]]] = {}
        with self._conn(single_shot=True) as c:
            c.execute("PRAGMA journal_mode=WAL").fetchone()
            c.executescript(SCHEMA)
            c.execute("SELECT 1").fetchone()

    @contextlib.contextmanager
    def _conn(self, *, read_only: bool = False, single_shot: bool = False) -> Iterator[Any]:
        c = _PG['open_store'](
            self.path,
            'cache/throughput/value.sqlite',
            'HERMES_AURORA_VALUE',
            'throughput_value',
            read_only=read_only,
            timeout=20,
        )
        if c is None:
            raise RuntimeError("Aurora value store configuration required")
        try:
            if read_only or single_shot:
                yield c
            else:
                with c:
                    yield c
        finally:
            c.close()

    @staticmethod
    def _exec_idempotent(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> Any:
        """Execute an idempotent single-shot write, enabling transient CP retry on ``CPPostgresConnection``."""
        try:
            return conn.execute(sql, params, idempotent=True)
        except TypeError:
            return conn.execute(sql, params)

    # --- items --------------------------------------------------------------------------------------

    def get_item(self, item_id: str) -> Optional[dict[str, Any]]:
        with self._conn(read_only=True) as c:
            row = c.execute("SELECT * FROM value_items WHERE item_id=?", (item_id,)).fetchone()
            return dict(row) if row is not None else None

    def get_items(self, item_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        ids = [str(i) for i in item_ids if i]
        if not ids:
            return {}
        out: dict[str, dict[str, Any]] = {}
        with self._conn(read_only=True) as c:
            for i in range(0, len(ids), 400):
                part = ids[i:i + 400]
                marks = ",".join("?" * len(part))
                for row in c.execute(f"SELECT * FROM value_items WHERE item_id IN ({marks})", part):
                    d = dict(row)
                    out[d["item_id"]] = d
        return out

    def upsert_item(
        self,
        item_id: str,
        *,
        kind: str,
        title: str,
        gateway: str,
        created_at: float,
        completed_at: Optional[float] = None,
        parent_id: Optional[str] = None,
        est_value: Optional[float] = None,
        settled_value: Optional[float] = None,
        delivery_factor: Optional[float] = None,
        is_self_regression: bool = False,
        caused_by: Optional[str] = None,
        rationale: str = "",
        status: str = "pending",
        scorer_model: Optional[str] = None,
        retry_after: float = 0.0,
        attempts: int = 0,
        now: Optional[float] = None,
    ) -> None:
        if kind not in VALID_ITEM_KINDS:
            raise ValueError(f"invalid item kind: {kind!r}")
        if status not in VALID_STATUSES:
            raise ValueError(f"invalid status: {status!r}")
        ts = time.time() if now is None else float(now)
        est = None if est_value is None else clamp_score(est_value)
        settled = None if settled_value is None else clamp_score(settled_value)
        df = None if delivery_factor is None else clamp_delivery(delivery_factor)
        with self._lock, self._conn(single_shot=True) as c:
            self._exec_idempotent(
                c,
                """INSERT INTO value_items (
                    item_id, kind, title, gateway, parent_id, created_at, completed_at,
                    est_value, settled_value, delivery_factor, is_self_regression, caused_by,
                    rationale, status, scorer_model, retry_after, attempts, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(item_id) DO UPDATE SET
                    title = COALESCE(NULLIF(excluded.title, ''), value_items.title),
                    gateway = COALESCE(NULLIF(excluded.gateway, ''), value_items.gateway),
                    parent_id = COALESCE(excluded.parent_id, value_items.parent_id),
                    completed_at = COALESCE(excluded.completed_at, value_items.completed_at),
                    est_value = COALESCE(excluded.est_value, value_items.est_value),
                    settled_value = COALESCE(excluded.settled_value, value_items.settled_value),
                    delivery_factor = COALESCE(excluded.delivery_factor, value_items.delivery_factor),
                    is_self_regression = CASE WHEN excluded.is_self_regression != 0
                                              THEN excluded.is_self_regression
                                              ELSE value_items.is_self_regression END,
                    caused_by = COALESCE(excluded.caused_by, value_items.caused_by),
                    rationale = CASE WHEN excluded.rationale != '' THEN excluded.rationale
                                     ELSE value_items.rationale END,
                    status = excluded.status,
                    scorer_model = COALESCE(excluded.scorer_model, value_items.scorer_model),
                    retry_after = excluded.retry_after,
                    attempts = excluded.attempts,
                    updated_at = excluded.updated_at
                """,
                (
                    item_id, kind, str(title or "")[:240], str(gateway or "local")[:128],
                    parent_id, float(created_at),
                    None if completed_at is None else float(completed_at),
                    est, settled, df, 1 if is_self_regression else 0, caused_by,
                    str(rationale or "")[:400], status, scorer_model,
                    float(retry_after), int(attempts), ts,
                ),
            )

    def preserve_verified_merges(self, shipping: dict[str, dict[str, Any]], *, verify) -> None:
        """Remember positive source verification; an outage/window miss is not an unmerge."""
        ids = list(shipping)
        if not ids:
            return
        with self._lock, self._conn() as c:
            for start in range(0, len(ids), 400):
                part = ids[start:start+400]
                keys = [f"verified_merge:card:{tid}" for tid in part]
                marks = ','.join('?' for _ in keys)
                known = {row[0] for row in c.execute(f"SELECT key FROM value_meta WHERE key IN ({marks})", keys)}
                for tid, key in zip(part, keys):
                    facts = shipping[tid]
                    if verify(facts) and key not in known:
                        c.execute("INSERT OR IGNORE INTO value_meta (key, value) VALUES (?, '1')", (key,))
                    if key in known:
                        facts['_cp_verified_merge'] = True
                        facts['merged_pr_count'] = max(1, int(facts.get('merged_pr_count') or 0))

    def delivery_display_deltas(self, item_ids: Iterable[str]) -> dict[str, float]:
        """Current reconciled item balances, not chart deltas over retained history.

        Current intrinsic score/factor replaces partial retained settlement adjustments.
        Retained quality losses still apply; pruned revert credit is never restored.
        Human overrides keep the existing display path and are not reconstructed here.
        """
        ids = list(dict.fromkeys(item_ids))
        out = {}
        with self._conn(read_only=True) as c:
            for start in range(0, len(ids), 400):
                part = ids[start:start+400]
                marks = ','.join('?' for _ in part)
                rows = c.execute(
                    "SELECT i.item_id, i.settled_value, i.delivery_factor, i.is_self_regression, "
                    "COALESCE(SUM(CASE WHEN e.event_kind IN ('failure','rework','regression_clawback') "
                    "THEN e.delta ELSE 0 END), 0) AS losses, "
                    "SUM(CASE WHEN e.event_kind='regression_clawback' THEN 1 ELSE 0 END) AS clawbacks "
                    "FROM value_items i JOIN value_meta m ON m.key='delivery_reconciled:' || i.item_id "
                    "LEFT JOIN value_events e ON e.item_id=i.item_id "
                    f"WHERE i.item_id IN ({marks}) AND i.status='settled' "
                    "AND COALESCE(i.scorer_model, '') != 'human' "
                    "GROUP BY i.item_id, i.settled_value, i.delivery_factor, i.is_self_regression", part)
                for row in rows:
                    credit = float(row['settled_value'] or 0) * (1 if row['delivery_factor'] is None else float(row['delivery_factor']))
                    if row['is_self_regression'] and not row['clawbacks']:
                        credit = 0
                    out[row['item_id']] = round(credit + float(row['losses']), 2)
        return out

    def reconcile_delivery(self, item_id: str, delivery: float, *, now: float) -> bool:
        """Atomically adjust delivered credit, preserving intrinsic score and human authority.

        CAS owns each transition even across independent stores. The appended delta
        and updated factor commit together; repeated reads create no duplicate credit.
        """
        target = clamp_delivery(delivery)
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM value_items WHERE item_id=?", (item_id,)).fetchone()
            if row is None or row['status'] != 'settled' or row['scorer_model'] == 'human':
                return False
            old = 1.0 if row['delivery_factor'] is None else float(row['delivery_factor'])
            if old == target:
                return False
            cur = c.execute(
                "UPDATE value_items SET delivery_factor=?, updated_at=? WHERE item_id=? "
                "AND COALESCE(delivery_factor, 1.0)=? AND COALESCE(scorer_model, '') != 'human'",
                (target, float(now), item_id, old),
            )
            if cur.rowcount != 1:
                return False
            c.execute("INSERT OR IGNORE INTO value_meta (key, value) VALUES (?, '1')",
                      (f"delivery_reconciled:{item_id}",))
            # Factors, unlike 14-day event history, survive retention. Adjust only
            # the incremental credit; never resurrect a pruned original settlement.
            delta = round(float(row['settled_value'] or 0) * (target - old), 3)
            c.execute(
                "INSERT INTO value_events (event_id, item_id, item_kind, event_kind, delta, raw_score, "
                "gateway, title, rationale, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (f"delivery:{item_id}:{uuid.uuid4().hex}", item_id, row['kind'], 'settled', delta,
                 row['settled_value'], row['gateway'], row['title'],
                 f"Objective delivery evidence updated factor {old} -> {target}", float(now)),
            )
            return True

    def mark_retry(self, item_id: str, *, kind: str, title: str, gateway: str, created_at: float,
                   completed_at: Optional[float], now: float, backoff_s: float = 120.0) -> None:
        existing = self.get_item(item_id)
        attempts = (existing["attempts"] if existing else 0) + 1
        delay = min(3600.0, backoff_s * (2 ** min(attempts - 1, 4)))
        status = existing["status"] if existing and existing["status"] in ("estimated", "settled") else "pending"
        self.upsert_item(
            item_id,
            kind=kind,
            title=title,
            gateway=gateway,
            created_at=created_at,
            completed_at=completed_at,
            status=status,
            retry_after=now + delay,
            attempts=attempts,
            now=now,
        )

    # --- events -------------------------------------------------------------------------------------

    def record_event(
        self,
        event_id: str,
        *,
        item_id: str,
        item_kind: str,
        event_kind: str,
        delta: float,
        raw_score: Optional[float],
        gateway: str,
        title: str,
        rationale: str,
        created_at: float,
        replace: bool = False,
    ) -> bool:
        """Insert a value event. Returns True when a new row was written (or replaced)."""
        if item_kind not in VALID_ITEM_KINDS:
            raise ValueError(f"invalid item_kind: {item_kind!r}")
        if event_kind not in VALID_EVENT_KINDS:
            raise ValueError(f"invalid event_kind: {event_kind!r}")
        d = round(float(delta), 3)
        if not math.isfinite(d):
            raise ValueError(f"delta must be finite, got {delta!r}")
        sql = (
            "INSERT OR REPLACE INTO value_events "
            if replace
            else "INSERT OR IGNORE INTO value_events "
        ) + (
            "(event_id, item_id, item_kind, event_kind, delta, raw_score, gateway, title, rationale, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)"
        )
        with self._lock, self._conn(single_shot=True) as c:
            cur = self._exec_idempotent(
                c,
                sql,
                (
                    str(event_id), str(item_id), item_kind, event_kind, d,
                    None if raw_score is None else round(float(raw_score), 2),
                    str(gateway or "local")[:128], str(title or "")[:240],
                    str(rationale or "")[:400], float(created_at),
                ),
            )
            return cur.rowcount > 0

    def record_clawback_once(self, event_id: str, **event: Any) -> bool:
        """Keep penalty idempotency for the item's lifetime, not chart retention."""
        if event.get('event_kind') != 'regression_clawback':
            raise ValueError('objective clawback event required')
        with self._lock, self._conn() as c:
            # Persist objective state with its penalty, so item-detail retention
            # cannot later restore credit for a reverted ship. Human overrides win.
            item = c.execute(
                "UPDATE value_items SET is_self_regression=1 WHERE item_id=? "
                "AND COALESCE(scorer_model, '') != 'human'",
                (event['item_id'],),
            )
            if item.rowcount != 1:
                return False
            marker = c.execute("INSERT OR IGNORE INTO value_meta (key, value) VALUES (?, '1')", (event_id,))
            if marker.rowcount != 1:
                return False
            cur = c.execute(
                "INSERT OR IGNORE INTO value_events (event_id, item_id, item_kind, event_kind, delta, "
                "raw_score, gateway, title, rationale, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (event_id, event['item_id'], event['item_kind'], event['event_kind'], event['delta'],
                 event['raw_score'], event['gateway'], event['title'], event['rationale'], event['created_at']),
            )
            return cur.rowcount == 1

    def existing_clawback_ids(self, event_ids: Iterable[str]) -> set[str]:
        ids = list(dict.fromkeys(event_ids))
        found: set[str] = set()
        with self._conn(read_only=True) as c:
            for start in range(0, len(ids), 400):
                part = ids[start:start+400]
                marks = ','.join('?' for _ in part)
                # Existing pre-v2 chart events are adopted by record_clawback_once;
                # do not skip that one-time durable marker merely because an event exists.
                rows = c.execute(f"SELECT key FROM value_meta WHERE key IN ({marks})", part)
                found.update(row[0] for row in rows)
        return found

    def existing_event_ids(self, event_ids: Iterable[str]) -> set[str]:
        ids = [str(e) for e in event_ids if e]
        if not ids:
            return set()
        found: set[str] = set()
        with self._conn(read_only=True) as c:
            for i in range(0, len(ids), 400):
                part = ids[i:i + 400]
                marks = ",".join("?" * len(part))
                for row in c.execute(f"SELECT event_id FROM value_events WHERE event_id IN ({marks})", part):
                    found.add(row[0])
        return found

    def events_in(self, since: float, until: float) -> list[dict[str, Any]]:
        with self._conn(read_only=True) as c:
            rows = c.execute(
                "SELECT event_id, item_id, item_kind, event_kind, delta, raw_score, gateway, title, rationale, created_at "
                "FROM value_events WHERE created_at >= ? AND created_at < ? ORDER BY created_at ASC, event_id ASC",
                (float(since), float(until)),
            ).fetchall()
            return [dict(r) for r in rows]

    def recent_events(self, limit: int = 30) -> list[dict[str, Any]]:
        lim = max(1, min(500, int(limit)))
        with self._conn(read_only=True) as c:
            rows = c.execute(
                "SELECT event_id, item_id, item_kind, event_kind, delta, raw_score, gateway, title, rationale, created_at "
                "FROM value_events ORDER BY created_at DESC, event_id DESC LIMIT ?",
                (lim,),
            ).fetchall()
            return [dict(r) for r in rows]

    def item_events(self, item_id: str, limit: int = 20) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        with self._conn(read_only=True) as c:
            rows = c.execute(
                "SELECT event_id, item_id, item_kind, event_kind, delta, raw_score, gateway, title, rationale, created_at "
                "FROM value_events WHERE item_id=? ORDER BY created_at DESC, event_id DESC LIMIT ?",
                (str(item_id), lim),
            ).fetchall()
            return [dict(r) for r in rows]

    def item_net_delta(self, item_id: str) -> float:
        with self._conn(read_only=True) as c:
            row = c.execute(
                "SELECT COALESCE(SUM(delta), 0.0) FROM value_events WHERE item_id=?",
                (item_id,),
            ).fetchone()
            return float(row[0] if row else 0.0)

    def items_net_deltas(self, item_ids: Iterable[str]) -> dict[str, float]:
        """Batch-fetch net event delta sums per ``item_id`` (only items with >=1 event are present)."""
        ids = list(dict.fromkeys(str(i) for i in item_ids if i))
        if not ids:
            return {}
        out: dict[str, float] = {}
        with self._conn(read_only=True) as c:
            for i in range(0, len(ids), 400):
                part = ids[i:i + 400]
                marks = ",".join("?" * len(part))
                for row in c.execute(
                    f"SELECT item_id, COALESCE(SUM(delta), 0.0) FROM value_events "
                    f"WHERE item_id IN ({marks}) GROUP BY item_id",
                    part,
                ):
                    out[str(row[0])] = float(row[1] or 0.0)
        return out

    def items_penalty_totals(self, item_ids: Iterable[str]) -> dict[str, float]:
        """Batch-fetch cumulative negative failure/rework magnitude (positive float) per ``item_id``."""
        ids = list(dict.fromkeys(str(i) for i in item_ids if i))
        if not ids:
            return {}
        out: dict[str, float] = {}
        with self._conn(read_only=True) as c:
            for i in range(0, len(ids), 400):
                part = ids[i:i + 400]
                marks = ",".join("?" * len(part))
                for row in c.execute(
                    f"SELECT item_id, COALESCE(SUM(ABS(delta)), 0.0) FROM value_events "
                    f"WHERE item_id IN ({marks}) AND event_kind IN ('failure', 'rework') AND delta < 0 "
                    f"GROUP BY item_id",
                    part,
                ):
                    out[str(row[0])] = float(row[1] or 0.0)
        return out

    def item_settled_delta(self, item_id: str) -> float:
        """Sum of settled + human_override deltas currently credited for ``item_id``."""
        with self._conn(read_only=True) as c:
            row = c.execute(
                "SELECT COALESCE(SUM(delta), 0.0) FROM value_events "
                "WHERE item_id=? AND event_kind IN ('settled', 'human_override')",
                (item_id,),
            ).fetchone()
            return float(row[0] if row else 0.0)

    # --- human override & calibration ---------------------------------------------------------------

    def apply_override(
        self,
        item_id: str,
        new_score: float,
        reason: str = "",
        *,
        title: Optional[str] = None,
        kind: Optional[str] = None,
        gateway: Optional[str] = None,
        context_snippet: str = "",
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """Record a human score override (`0..10`) as an adjustment event and save a calibration anchor."""
        score = clamp_score(new_score)
        ts = time.time() if now is None else float(now)
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM value_items WHERE item_id=?", (item_id,)).fetchone()
            existing = dict(row) if row is not None else None
            if existing is None:
                inferred_kind = kind or ("session" if item_id.startswith("session:") else "card")
                if inferred_kind not in VALID_ITEM_KINDS:
                    raise ValueError(f"invalid kind for unknown item: {inferred_kind!r}")
                item_title = str(title or item_id)[:240]
                item_gw = str(gateway or "local")[:128]
                old_score: Optional[float] = None
                current_credit = 0.0
                c.execute(
                    """INSERT INTO value_items (
                        item_id, kind, title, gateway, created_at, completed_at,
                        est_value, settled_value, delivery_factor, is_self_regression,
                        rationale, status, scorer_model, retry_after, attempts, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,0,?,'settled','human',0,0,?)""",
                    (
                        item_id, inferred_kind, item_title, item_gw, ts, ts,
                        score, score, 1.0, str(reason or "Human override")[:400], ts,
                    ),
                )
            else:
                inferred_kind = existing["kind"]
                item_title = str(title or existing["title"] or item_id)[:240]
                item_gw = str(gateway or existing["gateway"] or "local")[:128]
                old_score = existing["settled_value"] if existing["settled_value"] is not None else existing["est_value"]
                row_sum = c.execute(
                    "SELECT COALESCE(SUM(delta), 0.0) FROM value_events "
                    "WHERE item_id=? AND event_kind IN ('settled', 'human_override')",
                    (item_id,),
                ).fetchone()
                current_credit = float(row_sum[0] if row_sum else 0.0)
                c.execute(
                    """UPDATE value_items SET
                        settled_value=?, delivery_factor=1.0, status='settled',
                        scorer_model='human', rationale=?, updated_at=?
                    WHERE item_id=?""",
                    (
                        score,
                        str(reason or existing["rationale"] or "Human override")[:400],
                        ts,
                        item_id,
                    ),
                )

            delta = round(score - current_credit, 3)
            event_ts = ts
            event_id = f"override:{item_id}:{int(ts * 1000)}"
            note = f"Human override: {old_score if old_score is not None else '?'} -> {score}"
            if reason:
                note = f"{note} ({reason})"
            c.execute(
                """INSERT OR REPLACE INTO value_events (
                    event_id, item_id, item_kind, event_kind, delta, raw_score, gateway, title, rationale, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (event_id, item_id, inferred_kind, "human_override", delta, score, item_gw, item_title, note[:400], event_ts),
            )
            c.execute(
                """INSERT INTO calibration_examples (
                    item_id, kind, title, context_snippet, old_score, new_score, reason, created_at
                ) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(item_id) DO UPDATE SET
                    title=excluded.title,
                    context_snippet=CASE WHEN excluded.context_snippet != '' THEN excluded.context_snippet
                                         ELSE calibration_examples.context_snippet END,
                    old_score=excluded.old_score,
                    new_score=excluded.new_score,
                    reason=excluded.reason,
                    created_at=excluded.created_at
                """,
                (
                    item_id, inferred_kind, item_title, str(context_snippet or "")[:400],
                    old_score, score, str(reason or "")[:300], ts,
                ),
            )
            updated = dict(c.execute("SELECT * FROM value_items WHERE item_id=?", (item_id,)).fetchone())
        return {
            "item": updated,
            "event_id": event_id,
            "delta": delta,
            "old_score": old_score,
            "new_score": score,
        }

    def calibration_examples(self, limit: int = MAX_CALIBRATION_PROMPT) -> list[dict[str, Any]]:
        lim = max(0, min(50, int(limit)))
        if lim == 0:
            return []
        with self._conn(read_only=True) as c:
            rows = c.execute(
                "SELECT item_id, kind, title, context_snippet, old_score, new_score, reason, created_at "
                "FROM calibration_examples ORDER BY created_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- summary / maintenance ----------------------------------------------------------------------

    def stats(self, since: float) -> dict[str, Any]:
        with self._conn(read_only=True) as c:
            # One remote read: conditional aggregates retain the original time/status
            # predicates without paying five serial CP transport round trips.
            row = c.execute(
                "SELECT "
                "COUNT(CASE WHEN status IN ('pending', 'estimated') AND completed_at >= ? THEN 1 END), "
                "COUNT(CASE WHEN status='settled' AND settled_value IS NOT NULL "
                "AND COALESCE(scorer_model, '') != 'deterministic' AND COALESCE(completed_at, updated_at) >= ? THEN 1 END), "
                "COUNT(CASE WHEN ((kind='card' AND status='settled') OR "
                "(kind='session' AND status IN ('settled', 'skipped', 'delegated'))) "
                "AND scorer_model='deterministic' AND COALESCE(completed_at, updated_at) >= ? THEN 1 END), "
                "AVG(CASE WHEN status='settled' AND COALESCE(scorer_model, '') != 'deterministic' "
                "AND COALESCE(completed_at, updated_at) >= ? THEN settled_value END), "
                "COUNT(CASE WHEN status='estimated' AND completed_at IS NULL AND created_at >= ? THEN 1 END), "
                "SUM(CASE WHEN status='estimated' AND completed_at IS NULL AND created_at >= ? THEN est_value END), "
                "(SELECT COUNT(*) FROM calibration_examples) FROM value_items",
                (float(since),) * 6,
            ).fetchone()
            return {
                "pending_scores": int(row[0] or 0),
                "scored_items": int(row[1] or 0),
                "overhead_items": int(row[2] or 0),
                "avg_score": None if row[3] is None else round(float(row[3]), 2),
                "inflight_items": int(row[4] or 0),
                "inflight_value": round(float(row[5] or 0.0), 1),
                "calibration_count": int(row[6] or 0),
            }

    def set_card_categories(self, cards: Iterable[dict[str, Any]]) -> None:
        """Retain source taxonomy in existing metadata (no schema migration or score rewrite).

        Refresh even already-scored cards: old deterministic platform scores must not
        masquerade as ceremony just because v1 classified an entire lane as overhead.
        """
        rows = []
        for card in cards:
            meta = card.get("metadata") if isinstance(card.get("metadata"), dict) else {}
            category, _ = classify_card_category(
                str(card.get("title") or ""), str(card.get("body") or ""),
                lane=card.get("lane") or meta.get("lane"),
                tags=card.get("tags") or card.get("labels") or meta.get("tags") or meta.get("labels"),
                role=card.get("role") or meta.get("role") or meta.get("repopt_role"),
                non_blocking=card["non_blocking"] if isinstance(card.get("non_blocking"), bool) else meta.get("non_blocking"),
            )
            iid = card.get("item_id") or make_item_id("card", str(card["id"]))
            rows.append(("card_category:" + iid, category))
            lane = card.get("lane") or meta.get("lane")
            if lane:
                rows.append(("card_lane:" + iid, str(lane)))
        if not rows:
            return
        with self._lock, self._conn(single_shot=True) as c:
            for start in range(0, len(rows), 200):
                part = dict(rows[start:start + 200])
                marks = ",".join("?" for _ in part)
                existing = dict(c.execute(f"SELECT key, value FROM value_meta WHERE key IN ({marks})", tuple(part)).fetchall())
                changed = [(key, value) for key, value in part.items() if existing.get(key) != value]
                if changed:
                    self._exec_idempotent(
                        c, "INSERT INTO value_meta (key, value) VALUES " + ",".join("(?, ?)" for _ in changed) +
                        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        tuple(v for row in changed for v in row),
                    )

    def card_categories(self, item_ids: Iterable[str]) -> dict[str, str]:
        """Bulk-read persisted ``card_category:<item_id>`` values."""
        keys = sorted({f"card_category:{iid}" for iid in item_ids if iid})
        if not keys:
            return {}
        out: dict[str, str] = {}
        with self._conn(read_only=True) as c:
            for start in range(0, len(keys), 200):
                part = keys[start:start + 200]
                marks = ",".join("?" for _ in part)
                for key, val in c.execute(f"SELECT key, value FROM value_meta WHERE key IN ({marks})", tuple(part)).fetchall():
                    if val in ("product", "platform", "ceremony"):
                        out[key[len("card_category:"):]] = val
        return out

    def card_breakdown(self, since: float, until: Optional[float] = None) -> dict[str, Any]:
        """Count settled product, platform, and ceremony cards in ``[since, until)``."""
        with self._conn(read_only=True) as c:
            if until is None:
                rows = c.execute(
                    "SELECT item_id, title, status, settled_value, scorer_model, m.value AS category "
                    "FROM value_items LEFT JOIN value_meta m ON m.key = 'card_category:' || value_items.item_id "
                    "WHERE kind='card' AND status='settled' "
                    "AND COALESCE(completed_at, updated_at) >= ?",
                    (float(since),),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT item_id, title, status, settled_value, scorer_model, m.value AS category "
                    "FROM value_items LEFT JOIN value_meta m ON m.key = 'card_category:' || value_items.item_id "
                    "WHERE kind='card' AND status='settled' "
                    "AND COALESCE(completed_at, updated_at) >= ? AND COALESCE(completed_at, updated_at) < ?",
                    (float(since), float(until)),
                ).fetchall()
        counts = {"product": 0, "platform": 0, "ceremony": 0}
        for row in rows:
            category = row["category"]
            if category not in counts:
                # Preserve legacy human-positive overrides and deterministic-only rows
                # when the source metadata has not been refreshed yet.
                if row["scorer_model"] == "human" and float(row["settled_value"] or 0) > 0:
                    category = "product"
                elif row["scorer_model"] == "deterministic":
                    category = "ceremony"
                else:
                    category = classify_card_category(str(row["title"] or ""))[0]
            counts[category] += 1
        total = sum(counts.values())
        ratio = round(100.0 * counts["ceremony"] / total, 1) if total else None
        return {
            **{f"{category}_cards": count for category, count in counts.items()},
            "overhead_cards": counts["ceremony"],
            "total_cards": total,
            "ceremony_ratio_pct": ratio,
            "overhead_ratio_pct": ratio,
        }

    def efficiency_ledger(self, since_seconds: int = 86400, *, fetcher=None, clock=time.monotonic) -> Optional[dict[str, Any]]:
        """Bounded, single-flight 60s cache, including unavailable endpoints.

        CP usage is whole-run attribution, not prorated token samples. Never fall
        back to a different card source or label unavailable evidence as zero.
        """
        span = max(60, min(30 * 86400, int(since_seconds)))
        with self._efficiency_lock:
            now = clock()
            cached = self._efficiency_cache.get(span)
            if cached is not None and now - cached[0] < 60:
                return copy.deepcopy(cached[1])
            payload = None
            try:
                if fetcher is None:
                    cp = _load_helper_vars(Path(__file__).resolve().parents[1] / "aurora_cp.py")
                    root = self.path.parent.parent.parent
                    cfg = cp['config'](root, enable_keys=cp['THROUGHPUT_ENABLE_KEYS'], opt_out_env='HERMES_AURORA_VALUE')
                    if cfg is not None:
                        fetcher = lambda path, params: cp['get'](*cfg, path, params=params, timeout=3.0)
                if fetcher is not None:
                    result = fetcher('/v1/cards/efficiency-ledger', {'since_seconds': span, 'limit_sinks': 100})
                    if isinstance(result, dict) and isinstance(result.get('cards_by_id'), dict):
                        payload = result
            except Exception:
                pass  # Older CP, timeout, auth failure: additive fields remain unavailable.
            if len(self._efficiency_cache) >= 8:
                self._efficiency_cache.pop(min(self._efficiency_cache, key=lambda k: self._efficiency_cache[k][0]))
            self._efficiency_cache[span] = (clock(), payload)
            return copy.deepcopy(payload)

    def lane_net_deltas(self, since: float, until: float) -> dict[str, float]:
        with self._conn(read_only=True) as c:
            rows = c.execute(
                "SELECT m.value, SUM(e.delta) FROM value_events e JOIN value_meta m "
                "ON m.key = 'card_lane:' || e.item_id "
                "WHERE e.created_at >= ? AND e.created_at < ? GROUP BY m.value",
                (float(since), float(until)),
            ).fetchall()
        return {str(row[0]): float(row[1]) for row in rows}

    def get_meta(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._conn(read_only=True) as c:
            row = c.execute("SELECT value FROM value_meta WHERE key=?", (key,)).fetchone()
            return row[0] if row is not None else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn(single_shot=True) as c:
            self._exec_idempotent(
                c,
                "INSERT INTO value_meta(key, value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def prune(self, now: Optional[float] = None) -> None:
        ts = time.time() if now is None else float(now)
        event_cutoff = ts - RETENTION_S
        item_cutoff = ts - ITEM_RETENTION_S
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM value_events WHERE created_at < ?", (event_cutoff,))
            c.execute(
                "DELETE FROM value_meta WHERE SUBSTR(key, 1, ?) = ? AND NOT EXISTS "
                "(SELECT 1 FROM value_items WHERE value_meta.key = 'card_category:' || item_id "
                "AND COALESCE(completed_at, created_at) >= ?)",
                (len("card_category:"), "card_category:", item_cutoff),
            )
            c.execute(
                "DELETE FROM value_meta WHERE SUBSTR(key, 1, ?) = ? AND NOT EXISTS "
                "(SELECT 1 FROM value_items WHERE value_meta.key = 'card_lane:' || item_id "
                "AND COALESCE(completed_at, created_at) >= ?)",
                (len("card_lane:"), "card_lane:", item_cutoff),
            )
            c.execute(
                "DELETE FROM value_meta WHERE SUBSTR(key, 1, ?) = ? AND NOT EXISTS "
                "(SELECT 1 FROM value_items WHERE value_meta.key = 'clawback:' || item_id "
                "AND COALESCE(completed_at, created_at) >= ?)",
                (len("clawback:"), "clawback:", item_cutoff),
            )
            for prefix in ('verified_merge:', 'delivery_reconciled:'):
                c.execute(
                    "DELETE FROM value_meta WHERE SUBSTR(key, 1, ?) = ? AND NOT EXISTS "
                    "(SELECT 1 FROM value_items WHERE value_meta.key = ? || item_id "
                    "AND COALESCE(completed_at, created_at) >= ?)",
                    (len(prefix), prefix, prefix, item_cutoff),
                )
            c.execute("DELETE FROM value_items WHERE COALESCE(completed_at, created_at) < ?", (item_cutoff,))
