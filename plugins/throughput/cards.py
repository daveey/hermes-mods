"""Cards created / done per minute and gateway, from the Board replicas ``kanban/sync-shadow/*.db``.

* created: ``tasks.created_at``, attributed to ``tasks.created_on`` only when it is a known gateway;
  actors/unknown creators share ``unattributed``. ``hub:gw:<name>`` normalizes to ``<name>``.
* done: ``tasks.completed_at`` with status done/archived, attributed to the holder of the task's last
  ``claimed`` event: payload ``holder`` (a Board lease, e.g. ``worker-4``) or ``lock`` (``hermes-worker-4:<pid>``
  → ``worker-4``).
* ``hwp-*`` / ``rec-*`` (short-lived pool/recovery workers) → ``ephemeral``.
* ``boot-<uuid>:<pid>`` locks are macOS claims (core ``kanban_host_identity``: the host's boot-session UUID,
  stable across hostname changes). Nothing on the Board records which machine a boot UUID belongs to, so it is
  learned from the replicas: a Mac only runs its own cards (pinned_only, no pickup), so the ``created_on`` of the
  cards claimed under one boot UUID names its machine. A UUID whose cards don't agree (< 80 %) or that has no
  known creator stays ``unattributed``.
* anything else (no claim, a hostname that isn't a known machine) → ``unattributed``.

The replica ``tasks`` tables have no index on created_at/completed_at; one scan of ~10k rows is ~20 ms and the
result is cached for 30 s. The per-card last-claim lookup uses ``idx_events_task (task_id, created_at)`` and is
memoized per completed card (a completed card's last claim never changes). Every read crosses into Python as one
``store.batch_rows`` row (the hub's 8-day window is ~5k created + ~5k done cards: per-row transfers cost seconds
of GIL waits inside the Desktop backend), and the claims of not-yet-memoized cards come in one batched statement
in the same read snapshot as the done rows.
"""
from __future__ import annotations

import glob
import json
import os
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .overhead import classify_overhead_card, normalize_lane
from .sampler import ro_connect
from .store import RETENTION_S, _aurora_guard, _aurora_throughput_config, _cp_request, _read_env_file, batch_rows, minute_of


class CardEvent(tuple):
    """Backward-compatible ``(t, gw)`` tuple carrying overhead classification metadata."""

    def __new__(
        cls,
        t: float,
        gw: str,
        *,
        is_overhead: bool = False,
        lane: Optional[str] = None,
        overhead_reason: str = "",
    ):
        obj = super().__new__(cls, (t, gw))
        obj.is_overhead = bool(is_overhead)
        obj.lane = normalize_lane(lane)
        obj.overhead_reason = str(overhead_reason or "")
        return obj

    @property
    def t(self) -> float:
        return self[0]

    @property
    def gw(self) -> str:
        return self[1]

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": self[0],
            "gw": self[1],
            "is_overhead": self.is_overhead,
            "lane": self.lane,
            "overhead_reason": self.overhead_reason,
        }


def _unpack_event(ev: Any) -> tuple[float, str, bool]:
    if isinstance(ev, CardEvent):
        return float(ev[0]), str(ev[1]), bool(ev.is_overhead)
    if isinstance(ev, dict):
        t = ev.get("t", ev.get("ts"))
        gw = ev.get("gw", ev.get("gateway", UNATTRIBUTED))
        if "is_overhead" in ev:
            is_ov = bool(ev["is_overhead"])
        else:
            is_ov, _ = classify_overhead_card(
                str(ev.get("title") or ""),
                str(ev.get("body") or ""),
                lane=ev.get("lane"),
                tags=ev.get("tags") or ev.get("labels"),
            )
        return float(t), str(gw), is_ov
    t, gw = ev[0], ev[1]
    is_ov = bool(getattr(ev, "is_overhead", False))
    if not is_ov and len(ev) >= 3 and isinstance(ev[2], bool):
        is_ov = ev[2]
    return float(t), str(gw), is_ov


def _parse_aurora_row(row: Any, since: float, known: Optional[set] = None) -> tuple[Optional[CardEvent], bool]:
    """Parse an Aurora ``/v1/cards/throughput`` row; returns ``(CardEvent | None, had_classification_metadata)``."""
    if isinstance(row, dict):
        ts = row.get("t", row.get("ts", row.get("created_at", row.get("completed_at"))))
        if ts is None:
            return None, False
        t = float(ts)
        if t < since:
            return None, False
        gw = _classify_aurora_gw(row.get("gw", row.get("gateway")), known)
        lane = row.get("lane")
        tags = row.get("tags") or row.get("labels")
        title = str(row.get("title") or "")
        body = str(row.get("body") or "")
        has_meta = any(k in row for k in ("is_overhead", "lane", "title", "tags", "labels", "overhead_reason"))
        if "is_overhead" in row and row["is_overhead"] is not None:
            is_ov = bool(row["is_overhead"])
            reason = str(row.get("overhead_reason") or ("Overhead/meta card" if is_ov else ""))
        else:
            is_ov, reason = classify_overhead_card(title, body, lane=lane, tags=tags)
        return CardEvent(t, gw, is_overhead=is_ov, lane=lane, overhead_reason=reason), has_meta
    if isinstance(row, (list, tuple)) and len(row) >= 2:
        ts, gw_raw = row[0], row[1]
        if ts is None:
            return None, False
        t = float(ts)
        if t < since:
            return None, False
        gw = _classify_aurora_gw(gw_raw, known)
        if len(row) >= 3:
            third = row[2]
            lane = row[3] if len(row) >= 4 else None
            title = str(row[4] or "") if len(row) >= 5 else ""
            if isinstance(third, bool):
                is_ov = third
                reason = "Overhead/meta card" if is_ov else ""
            else:
                is_ov, reason = classify_overhead_card(title or str(third or ""), lane=lane)
            return CardEvent(t, gw, is_overhead=is_ov, lane=lane, overhead_reason=reason), True
        return CardEvent(t, gw, is_overhead=False), False
    return None, False

EPHEMERAL = "ephemeral"
UNATTRIBUTED = "unattributed"
CACHE_S = 30
BOOT_AGREEMENT = 0.8
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def _read_aurora_cp_env(root: Optional[Path]) -> dict[str, str]:
    if root is None:
        return {}
    guard = _aurora_guard()
    allow_env = (
        guard["env_files_allowed_under_pytest"](root, filenames=("aurora-cp.env",))
        if guard["pytest_live_aurora_blocked"]()
        else True
    )
    if not allow_env:
        return {}
    return guard["read_env_file"](Path(root) / "aurora-cp.env")


def _is_aurora_primary(root: Optional[Path] = None) -> bool:
    explicit = os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower()
    if explicit in _FALSY:
        return False
    if explicit in _TRUTHY:
        return True
    cp_env = _read_aurora_cp_env(root)
    return cp_env.get("HERMES_AURORA_PRIMARY", "").strip().lower() in _TRUTHY


def _aurora_cards_config(root: Path) -> Optional[tuple[str, str]]:
    """Return ``(cp_url, token)`` when Aurora control-plane should supply card throughput."""
    cfg = _aurora_throughput_config(root / "cache" / "throughput" / "series.sqlite")
    if cfg is not None:
        return cfg[0], cfg[1]
    explicit_tp = os.environ.get("HERMES_AURORA_THROUGHPUT", "").strip().lower()
    if explicit_tp in _FALSY:
        return None
    cp_env = _read_aurora_cp_env(root)
    kanban_env = (
        os.environ.get("HERMES_AURORA_KANBAN", "").strip().lower()
        or cp_env.get("HERMES_AURORA_KANBAN", "").strip().lower()
    )
    if not _is_aurora_primary(root) and kanban_env not in _TRUTHY:
        return None
    cp_url = (
        os.environ.get("HERMES_AURORA_CP_URL", "").strip()
        or os.environ.get("HERMES_CONTROL_PLANE_URL", "").strip()
        or cp_env.get("HERMES_AURORA_CP_URL", "").strip()
        or cp_env.get("HERMES_CONTROL_PLANE_URL", "").strip()
        or "http://127.0.0.1:8780"
    ).rstrip("/")
    token = (
        os.environ.get("HERMES_AURORA_CP_TOKEN", "").strip()
        or os.environ.get("HERMES_CP_API_TOKEN", "").strip()
        or os.environ.get("HERMES_CONTROL_PLANE_TOKEN", "").strip()
        or cp_env.get("HERMES_AURORA_CP_TOKEN", "").strip()
        or cp_env.get("HERMES_CP_API_TOKEN", "").strip()
        or cp_env.get("HERMES_CONTROL_PLANE_TOKEN", "").strip()
    )
    return cp_url, token


def _classify_aurora_gw(name: Optional[str], known: Optional[set[str]] = None) -> str:
    if not name:
        return UNATTRIBUTED
    s = str(name).strip()
    if s.startswith("hermes-"):
        s = s[len("hermes-"):]
    return classify(s, known)


def replica_paths(root: Path) -> list[Path]:
    if _is_aurora_primary(root):
        return []
    try:
        from hermes_cli import kanban_db
        base = Path(kanban_db.kanban_home()) / "kanban"
    except Exception:
        base = Path(root) / "kanban"
    return [Path(p) for p in sorted(glob.glob(str(base / "sync-shadow" / "*.db")))]


def parse_claim(payload: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """``(holder, lock)`` from a ``claimed`` event payload."""
    if not payload:
        return None, None
    try:
        j = json.loads(payload)
    except (TypeError, ValueError):
        return None, None
    if not isinstance(j, dict):
        return None, None
    h, lk = j.get("holder"), j.get("lock")
    return (h if isinstance(h, str) and h else None), (lk if isinstance(lk, str) and lk else None)


def boot_uuid(lock: Optional[str]) -> Optional[str]:
    if lock and lock.startswith("boot-"):
        return lock.split(":", 1)[0][len("boot-"):] or None
    return None


def normalize_gateway(name: str) -> str:
    return name[len('hub:gw:'):] if name.startswith('hub:gw:') else name


def is_probe(name: str, entry=None) -> bool:
    entry = entry or {}
    return (entry.get('host_type') == 'probe' or name.startswith(('probe-', 'canary-'))
            or '-probe' in name or any(str(x).startswith(('probe:', 'canary:'))
                                      for x in entry.get('labels') or ()))


def classify(name: Optional[str], known: Optional[set[str]] = None) -> str:
    """Attribute to registry identities, never actor names, probes or card IDs."""
    if not name:
        return UNATTRIBUTED
    name = normalize_gateway(name.strip())
    if (is_probe(name) or name.startswith(('t_', 'boot-'))
            or name in {'agent', 'user', 'spin-out', 'askeve-desk-watch', 'bsky-cron'}):
        return UNATTRIBUTED
    if name in (EPHEMERAL, UNATTRIBUTED):
        return name
    if name.startswith(("hwp-", "rec-")):
        return EPHEMERAL
    if known is not None and name not in {normalize_gateway(n) for n in known}:
        return UNATTRIBUTED
    return name


def attribute(holder: Optional[str], lock: Optional[str], boot_map: dict[str, str],
              known: Optional[set[str]] = None) -> str:
    """Gateway that completed a card, from its last claim."""
    if holder:
        return classify(holder, known)
    if not lock:
        return UNATTRIBUTED
    uid = boot_uuid(lock)
    if uid is not None:
        return boot_map.get(uid, UNATTRIBUTED)
    host = lock.split(":", 1)[0]
    if host.startswith(("hwp-", "rec-")):
        return EPHEMERAL
    if host.startswith("hermes-"):
        host = host[len("hermes-"):]
    return classify(host, known)


def learn_boot_map(votes: Iterable[tuple[str, Optional[str]]], known: Optional[set[str]] = None) -> dict[str, str]:
    """``{boot_uuid: machine}`` from (boot_uuid, created_on) pairs of cards claimed under that UUID."""
    by: dict[str, Counter] = defaultdict(Counter)
    for uid, creator in votes:
        if uid and creator and not creator.startswith(("hwp-", "rec-", "boot-")) and (known is None or creator in known):
            by[uid][creator] += 1
    out = {}
    for uid, c in by.items():
        name, n = c.most_common(1)[0]
        if n / sum(c.values()) >= BOOT_AGREEMENT:
            out[uid] = name
    return out


_CLAIM_CHUNK = 500  # bound parameters per statement (old SQLite builds allow 999)


def _last_claims(conn: sqlite3.Connection, task_ids: list[str]) -> dict[str, Optional[str]]:
    """``{task_id: payload of its last 'claimed' event or None}`` for tasks of this replica, one batched statement
    per ``_CLAIM_CHUNK`` ids (a first build looks up every done card of the window: ~5k on the hub board)."""
    out: dict[str, Optional[str]] = {}
    for i in range(0, len(task_ids), _CLAIM_CHUNK):
        part = task_ids[i:i + _CLAIM_CHUNK]
        marks = ",".join("?" * len(part))
        out.update((tid, payload) for tid, payload in batch_rows(
            conn, "SELECT t.id, (SELECT payload FROM task_events WHERE task_id=t.id AND kind='claimed' "
                  f"ORDER BY created_at DESC, id DESC LIMIT 1) FROM tasks t WHERE t.id IN ({marks})", 2, part))
    return out


_BODY_PREFIX_SQL = "SUBSTR(COALESCE(body, ''), 1, 256)"

_TASK_META_VARIANTS: tuple[tuple[str, str, str, str, bool], ...] = (
    ("title", _BODY_PREFIX_SQL, "lane", "tags", True),
    ("title", _BODY_PREFIX_SQL, "lane", "labels", True),
    ("title", _BODY_PREFIX_SQL, "lane", "NULL", True),
    ("title", _BODY_PREFIX_SQL, "NULL", "NULL", True),
    ("title", "NULL", "NULL", "NULL", True),
    ("NULL", "NULL", "NULL", "NULL", False),
)


class Cards:
    """Per-minute created/done events for the retention window, cached for CACHE_S."""

    def __init__(self, root: Path, known: Optional[Callable[[], Optional[set[str]]]] = None, clock=time.time,
                 replica_dir: Optional[Path] = None):
        self.root = Path(root)
        self.replica_dir = Path(replica_dir) if replica_dir else None
        self.known = known or (lambda: None)
        self.clock = clock
        self._lock = threading.Lock()
        self._cache: Optional[tuple[float, dict]] = None
        self._advisory_known = None
        self._claims: dict[tuple[str, str, float], tuple[Optional[str], Optional[str]]] = {}
        self._schema_variant: dict[str, int] = {}

    def events(self) -> dict:
        """``{"created": [(t, gw)], "done": [(t, gw)], "boot_map": {...}}`` for the last RETENTION_S."""
        with self._lock:
            now = self.clock()
            if self._cache and now - self._cache[0] < CACHE_S:
                return self._cache[1]
            out = self._build(now)
            self._cache = (now, out)
            return out

    def advisory_snapshot(self):
        """Copy fresh boot attribution without waiting for (or starting) a series rebuild."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            hit = self._cache
            if hit is None or not 0 <= self.clock() - hit[0] < CACHE_S:
                return None
            return {"observed_at": hit[0], "boot_map": dict(hit[1]["boot_map"]),
                    "known": None if self._advisory_known is None else list(self._advisory_known)}
        finally:
            self._lock.release()

    def _build_aurora(self, base_url: str, token: str, now: float, known: Optional[set[str]]) -> dict:
        since = now - RETENTION_S
        resp = _cp_request(
            base_url,
            token,
            "GET",
            "/v1/cards/throughput",
            params={"since_seconds": int(RETENTION_S)},
            timeout=5.0,
        )
        created_out: list[CardEvent] = []
        done_out: list[CardEvent] = []
        created_had_meta = False
        done_had_meta = False
        for row in (resp.get("created") or ()):
            ev, had_meta = _parse_aurora_row(row, since, known)
            if ev is not None:
                created_out.append(ev)
                created_had_meta = created_had_meta or had_meta
        for row in (resp.get("done") or ()):
            ev, had_meta = _parse_aurora_row(row, since, known)
            if ev is not None:
                done_out.append(ev)
                done_had_meta = done_had_meta or had_meta
        # Honor explicit pre-split arrays whenever the Aurora CP exposes them and raw rows lacked classification.
        if (isinstance(resp.get("product_created"), list) or isinstance(resp.get("overhead_created"), list)) and not created_had_meta:
            split_created: list[CardEvent] = []
            for row in (resp.get("product_created") or ()):
                ev, _ = _parse_aurora_row(row, since, known)
                if ev is not None:
                    split_created.append(CardEvent(ev.t, ev.gw, is_overhead=False, lane=ev.lane))
            for row in (resp.get("overhead_created") or ()):
                ev, _ = _parse_aurora_row(row, since, known)
                if ev is not None:
                    split_created.append(CardEvent(ev.t, ev.gw, is_overhead=True, lane=ev.lane, overhead_reason=ev.overhead_reason or "Overhead/meta card"))
            created_out = split_created
            created_had_meta = True
        if (isinstance(resp.get("product_done"), list) or isinstance(resp.get("overhead_done"), list)) and not done_had_meta:
            split_done: list[CardEvent] = []
            for row in (resp.get("product_done") or ()):
                ev, _ = _parse_aurora_row(row, since, known)
                if ev is not None:
                    split_done.append(CardEvent(ev.t, ev.gw, is_overhead=False, lane=ev.lane))
            for row in (resp.get("overhead_done") or ()):
                ev, _ = _parse_aurora_row(row, since, known)
                if ev is not None:
                    split_done.append(CardEvent(ev.t, ev.gw, is_overhead=True, lane=ev.lane, overhead_reason=ev.overhead_reason or "Overhead/meta card"))
            done_out = split_done
            done_had_meta = True
        has_classification = bool(created_had_meta or done_had_meta)
        self._advisory_known = None if known is None else frozenset(known)
        return {
            "created": created_out,
            "done": done_out,
            "product_created": [e for e in created_out if not e.is_overhead],
            "overhead_created": [e for e in created_out if e.is_overhead],
            "product_done": [e for e in done_out if not e.is_overhead],
            "overhead_done": [e for e in done_out if e.is_overhead],
            "has_classification": has_classification,
            "boot_map": {},
        }

    def _build(self, now: float) -> dict:
        known = self.known()
        if self.replica_dir is None:
            aurora = _aurora_cards_config(self.root)
            if aurora is not None:
                try:
                    return self._build_aurora(aurora[0], aurora[1], now, known)
                except Exception:
                    if _is_aurora_primary(self.root):
                        raise
                    pass
        since = now - RETENTION_S
        created, done_raw, votes = [], [], []
        has_classification = False
        dbs = sorted(self.replica_dir.glob("*.db")) if self.replica_dir else replica_paths(self.root)
        for db in dbs:
            try:
                c = ro_connect(db)
            except sqlite3.Error:
                continue
            # All or nothing per replica: a read error anywhere below leaves this replica out of the build entirely
            # (its created rows, done rows and new claim memos), and the other replicas still count.
            try:
                c.execute("BEGIN")  # one read snapshot: the done rows and the claims looked up for them
                db_key = str(db)
                start_idx = self._schema_variant.get(db_key, 0)
                rows = None
                done = None
                for v_idx in range(start_idx, len(_TASK_META_VARIANTS)):
                    title_col, body_col, lane_col, tags_col, variant_classifies = _TASK_META_VARIANTS[v_idx]
                    try:
                        rows = batch_rows(
                            c,
                            f"SELECT created_at, created_on, {title_col}, {body_col}, {lane_col}, {tags_col} "
                            "FROM tasks WHERE created_at >= ?",
                            6,
                            (since,),
                        )
                        done = batch_rows(
                            c,
                            f"SELECT id, completed_at, created_on, {title_col}, {body_col}, {lane_col}, {tags_col} "
                            "FROM tasks WHERE completed_at >= ? AND status IN ('done','archived')",
                            7,
                            (since,),
                        )
                        self._schema_variant[db_key] = v_idx
                        if variant_classifies:
                            has_classification = True
                        break
                    except sqlite3.OperationalError as exc:
                        if "no such column" in str(exc).lower() and v_idx + 1 < len(_TASK_META_VARIANTS):
                            continue
                        raise
                if rows is None or done is None:
                    continue
                fresh = _last_claims(c, [tid for tid, t, *_ in done if (db_key, tid, float(t)) not in self._claims])
            except sqlite3.Error:
                continue
            finally:
                c.close()
            for t, on, title, body, lane, tags in rows:
                is_ov, reason = classify_overhead_card(str(title or ""), str(body or ""), lane=lane, tags=tags)
                created.append((t, on, is_ov, lane, reason))
            for tid, t, on, title, body, lane, tags in done:
                key = (str(db), tid, float(t))
                claim = self._claims.get(key)
                if claim is None:
                    claim = self._claims[key] = parse_claim(fresh.get(tid))
                is_ov, reason = classify_overhead_card(str(title or ""), str(body or ""), lane=lane, tags=tags)
                done_raw.append((t, claim, is_ov, lane, reason))
                if boot_uuid(claim[1]) and not claim[0]:
                    votes.append((boot_uuid(claim[1]), on))
        self._claims = {k: v for k, v in self._claims.items() if k[2] >= since}  # drop cards out of the window
        bmap = learn_boot_map(votes, known)
        self._advisory_known = None if known is None else frozenset(known)
        created_events = [
            CardEvent(t, classify(on, known), is_overhead=is_ov, lane=lane, overhead_reason=reason)
            for t, on, is_ov, lane, reason in created
        ]
        done_events = [
            CardEvent(t, attribute(h, lk, bmap, known), is_overhead=is_ov, lane=lane, overhead_reason=reason)
            for t, (h, lk), is_ov, lane, reason in done_raw
        ]
        return {
            "created": created_events,
            "done": done_events,
            "product_created": [e for e in created_events if not e.is_overhead],
            "overhead_created": [e for e in created_events if e.is_overhead],
            "product_done": [e for e in done_events if not e.is_overhead],
            "overhead_done": [e for e in done_events if e.is_overhead],
            "has_classification": has_classification,
            "boot_map": bmap,
        }


def per_minute(
    events: Iterable[Any],
    since: int,
    until: int,
    *,
    overhead: Optional[bool] = None,
) -> dict[str, dict[int, int]]:
    out: dict[str, dict[int, int]] = defaultdict(dict)
    for ev in events:
        t, gw, is_ov = _unpack_event(ev)
        if overhead is not None and is_ov is not overhead:
            continue
        if since <= t < until:
            m = minute_of(t)
            out[gw][m] = out[gw].get(m, 0) + 1
    return out
