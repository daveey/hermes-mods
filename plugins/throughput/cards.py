"""Cards created / done per minute and gateway, from the Board replicas ``kanban/sync-shadow/*.db``.

* created: ``tasks.created_at``, attributed to ``tasks.created_on``.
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
from typing import Callable, Iterable, Optional

from .sampler import ro_connect
from .store import RETENTION_S, _aurora_throughput_config, _cp_request, _read_env_file, batch_rows, minute_of

EPHEMERAL = "ephemeral"
UNATTRIBUTED = "unattributed"
CACHE_S = 30
BOOT_AGREEMENT = 0.8
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def _is_aurora_primary() -> bool:
    return os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower() in _TRUTHY


def _aurora_cards_config(root: Path) -> Optional[tuple[str, str]]:
    """Return ``(cp_url, token)`` when Aurora control-plane should supply card throughput."""
    cfg = _aurora_throughput_config(root / "cache" / "throughput" / "series.sqlite")
    if cfg is not None:
        return cfg[0], cfg[1]
    explicit_tp = os.environ.get("HERMES_AURORA_THROUGHPUT", "").strip().lower()
    if explicit_tp in _FALSY:
        return None
    if (
        not _is_aurora_primary()
        and os.environ.get("HERMES_AURORA_KANBAN", "").strip().lower() not in _TRUTHY
    ):
        return None
    cp_url = (
        os.environ.get("HERMES_AURORA_CP_URL", "").strip()
        or "http://127.0.0.1:8780"
    ).rstrip("/")
    token = (
        os.environ.get("HERMES_AURORA_CP_TOKEN", "").strip()
        or os.environ.get("HERMES_CP_API_TOKEN", "").strip()
        or os.environ.get("HERMES_CONTROL_PLANE_TOKEN", "").strip()
    )
    if not token:
        cp_env = _read_env_file(root / "aurora-cp.env")
        token = (
            cp_env.get("HERMES_AURORA_CP_TOKEN", "")
            or cp_env.get("HERMES_CP_API_TOKEN", "")
            or cp_env.get("HERMES_CONTROL_PLANE_TOKEN", "")
        )
    return cp_url, token


def _classify_aurora_gw(name: Optional[str]) -> str:
    if not name:
        return UNATTRIBUTED
    s = str(name).strip()
    if s.startswith("hermes-"):
        s = s[len("hermes-"):]
    return classify(s)


def replica_paths(root: Path) -> list[Path]:
    if _is_aurora_primary():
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


def classify(name: Optional[str], known: Optional[set[str]] = None) -> str:
    """A machine-ish name → gateway label."""
    if not name:
        return UNATTRIBUTED
    if name.startswith(("hwp-", "rec-")):
        return EPHEMERAL
    if name.startswith("boot-"):
        return UNATTRIBUTED
    if known is not None and name not in known:
        return UNATTRIBUTED
    return name


def attribute(holder: Optional[str], lock: Optional[str], boot_map: dict[str, str],
              known: Optional[set[str]] = None) -> str:
    """Gateway that completed a card, from its last claim."""
    if holder:
        return classify(holder)  # Board leases name the machine; trust them even if it left the registry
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
        created_out = [
            (float(ts), _classify_aurora_gw(gw))
            for ts, gw in (resp.get("created") or ())
            if ts is not None and float(ts) >= since
        ]
        done_out = [
            (float(ts), _classify_aurora_gw(gw))
            for ts, gw in (resp.get("done") or ())
            if ts is not None and float(ts) >= since
        ]
        self._advisory_known = None if known is None else frozenset(known)
        return {
            "created": created_out,
            "done": done_out,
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
                    if _is_aurora_primary():
                        raise
                    pass
        since = now - RETENTION_S
        created, done_raw, votes = [], [], []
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
                rows = batch_rows(c, "SELECT created_at, created_on FROM tasks WHERE created_at >= ?", 2, (since,))
                done = batch_rows(c, "SELECT id, completed_at, created_on FROM tasks WHERE completed_at >= ? "
                                     "AND status IN ('done','archived')", 3, (since,))
                fresh = _last_claims(c, [tid for tid, t, _ in done if (str(db), tid, float(t)) not in self._claims])
            except sqlite3.Error:
                continue
            finally:
                c.close()
            created.extend((t, on) for t, on in rows)
            for tid, t, on in done:
                key = (str(db), tid, float(t))
                claim = self._claims.get(key)
                if claim is None:
                    claim = self._claims[key] = parse_claim(fresh.get(tid))
                done_raw.append((t, claim))
                if boot_uuid(claim[1]) and not claim[0]:
                    votes.append((boot_uuid(claim[1]), on))
        self._claims = {k: v for k, v in self._claims.items() if k[2] >= since}  # drop cards out of the window
        bmap = learn_boot_map(votes, known)
        self._advisory_known = None if known is None else frozenset(known)
        return {
            "created": [(t, classify(on)) for t, on in created],
            "done": [(t, attribute(h, lk, bmap, known)) for t, (h, lk) in done_raw],
            "boot_map": bmap,
        }


def per_minute(events: Iterable[tuple[float, str]], since: int, until: int) -> dict[str, dict[int, int]]:
    out: dict[str, dict[int, int]] = defaultdict(dict)
    for t, gw in events:
        if since <= t < until:
            m = minute_of(t)
            out[gw][m] = out[gw].get(m, 0) + 1
    return out
