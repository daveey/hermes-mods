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
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .overhead import classify_card_category, normalize_lane
from .store import RETENTION_S, _aurora_guard, _aurora_throughput_config, _cp_request, minute_of


class CardEvent(tuple):
    """Backward-compatible ``(t, gw)`` tuple carrying taxonomy metadata."""

    category: str
    is_overhead: bool
    lane: Optional[str]
    overhead_reason: str

    def __new__(
        cls,
        t: float,
        gw: str,
        *,
        is_overhead: bool = False,
        lane: Optional[str] = None,
        overhead_reason: str = "",
        category: Optional[str] = None,
    ):
        obj = super().__new__(cls, (t, gw))
        obj.category = category if category in ("product", "platform", "ceremony") else (
            "ceremony" if is_overhead else classify_card_category(lane=lane)[0]
        )
        obj.is_overhead = obj.category == "ceremony"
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
            "category": self.category,
            "lane": self.lane,
            "overhead_reason": self.overhead_reason,
        }


def _meta_role_nb(meta: Any) -> tuple[Optional[str], Optional[bool]]:
    if not isinstance(meta, dict):
        return None, None
    role = meta.get("role")
    return (role if isinstance(role, str) else None), (True if meta.get("non_blocking") is True else None)


def _has_category_source(row: dict) -> bool:
    """Empty optional keys in legacy serialized events are not taxonomy evidence."""
    role, nb = _meta_role_nb(row.get("metadata"))
    return row.get("category") in ("product", "platform", "ceremony") or any(
        row.get(k) for k in ("title", "body", "lane", "tags", "labels", "role", "non_blocking")
    ) or bool(role or nb)


def event_category(ev: Any) -> str:
    """Read additive taxonomy, falling back to legacy boolean-only events."""
    if isinstance(ev, CardEvent):
        return ev.category
    if isinstance(ev, dict):
        if ev.get("category") in ("product", "platform", "ceremony"):
            return ev["category"]
        if _has_category_source(ev):
            role, nb = _meta_role_nb(ev.get("metadata"))
            return classify_card_category(
                str(ev.get("title") or ""), str(ev.get("body") or ""),
                lane=ev.get("lane"), tags=ev.get("tags") or ev.get("labels"),
                role=ev.get("role") or role, non_blocking=ev["non_blocking"] if isinstance(ev.get("non_blocking"), bool) else nb,
            )[0]
        return "ceremony" if ev.get("is_overhead") else "product"
    is_ov = bool(getattr(ev, "is_overhead", False))
    if len(ev) >= 3 and isinstance(ev[2], bool):
        is_ov = ev[2]
    return "ceremony" if is_ov else "product"


def _unpack_event(ev: Any) -> tuple[float, str, bool]:
    if isinstance(ev, dict):
        t = ev.get("t", ev.get("ts"))
        gw = ev.get("gw", ev.get("gateway", UNATTRIBUTED))
    else:
        t, gw = ev[:2]
    return float(t), str(gw), event_category(ev) == "ceremony"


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
        has_meta = any(k in row for k in ("category", "is_overhead", "lane", "title", "body", "tags", "labels", "metadata", "role", "non_blocking", "overhead_reason"))
        category = event_category(row)
        role, nb = _meta_role_nb(row.get("metadata"))
        eff_role = row.get("role") or role
        eff_nb = row["non_blocking"] if isinstance(row.get("non_blocking"), bool) else nb
        _, reason = classify_card_category(title, body, lane=lane, tags=tags, role=eff_role, non_blocking=eff_nb)
        reason = str(row.get("overhead_reason") or reason)
        return CardEvent(t, gw, category=category, lane=lane, overhead_reason=reason), has_meta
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
            role, nb = _meta_role_nb(row[5] if len(row) >= 6 else None)
            if isinstance(third, bool):
                category = event_category({"is_overhead": third, "lane": lane, "title": title,
                                           "metadata": row[5] if len(row) >= 6 else None}) if lane or title or role or nb else ("ceremony" if third else "product")
                reason = "Overhead/meta card" if category == "ceremony" else ""
            else:
                category, reason = classify_card_category(
                    title or str(third or ""), lane=lane, role=role, non_blocking=nb
                )
            return CardEvent(t, gw, category=category, lane=lane, overhead_reason=reason), True
        return CardEvent(t, gw, is_overhead=False), False
    return None, False


def _parse_presplit(prod_rows: Any, over_rows: Any, since: float, known: Optional[set]) -> list[CardEvent]:
    out: list[CardEvent] = []
    for is_ov, rows in ((False, prod_rows), (True, over_rows)):
        for row in (rows or ()):
            ev, had_meta = _parse_aurora_row(row, since, known)
            if isinstance(row, dict):
                had_meta = _has_category_source(row) or row.get("is_overhead") is not None
            if ev is not None:
                reason = (ev.overhead_reason or "Overhead/meta card") if is_ov else ""
                out.append(CardEvent(ev.t, ev.gw, category=ev.category if had_meta else ("ceremony" if is_ov else "product"), lane=ev.lane, overhead_reason=reason))
    return out

EPHEMERAL = "ephemeral"
UNATTRIBUTED = "unattributed"
CACHE_S = 30
BOOT_AGREEMENT = 0.8


def _is_aurora_primary(root: Optional[Path] = None) -> bool:
    return bool(_aurora_guard()["is_flag_enabled"](root, ("HERMES_AURORA_PRIMARY",)))


def _aurora_cards_config(root: Path) -> tuple[str, str]:
    """Aurora is mandatory, independent of retired opt-in/opt-out flags."""
    cfg = _aurora_throughput_config(root / "cache/throughput/series.sqlite")
    if cfg is None:
        raise RuntimeError("Aurora card configuration required")
    return cfg[0], cfg[1]


def _classify_aurora_gw(name: Optional[str], known: Optional[set[str]] = None) -> str:
    if not name:
        return UNATTRIBUTED
    s = str(name).strip()
    if s.startswith("hermes-"):
        s = s[len("hermes-"):]
    return classify(s, known)


def replica_paths(root: Path) -> list[Path]:
    """Compatibility census: local replicas are no longer a source."""
    return []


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
            created_out = _parse_presplit(resp.get("product_created"), resp.get("overhead_created"), since, known)
            created_had_meta = True
        if (isinstance(resp.get("product_done"), list) or isinstance(resp.get("overhead_done"), list)) and not done_had_meta:
            done_out = _parse_presplit(resp.get("product_done"), resp.get("overhead_done"), since, known)
            done_had_meta = True
        has_classification = bool(created_had_meta or done_had_meta)
        self._advisory_known = None if known is None else frozenset(known)
        out: dict[str, Any] = {
            "created": created_out,
            "done": done_out,
            "has_classification": has_classification,
            "boot_map": {},
        }
        if has_classification or not (created_out or done_out):
            out["product_created"] = [e for e in created_out if e.category == "product"]
            out["overhead_created"] = [e for e in created_out if e.is_overhead]
            out["product_done"] = [e for e in done_out if e.category == "product"]
            out["overhead_done"] = [e for e in done_out if e.is_overhead]
            for category in ("platform", "ceremony"):
                out[f"{category}_created"] = [e for e in created_out if e.category == category]
                out[f"{category}_done"] = [e for e in done_out if e.category == category]
        return out

    def _build(self, now: float) -> dict:
        if self.replica_dir is not None:
            raise RuntimeError("Local card replicas are retired; Aurora is required")
        aurora = _aurora_cards_config(self.root)
        if aurora is None:
            raise RuntimeError("Aurora card configuration required")
        return self._build_aurora(aurora[0], aurora[1], now, self.known())


def per_minute(
    events: Iterable[Any],
    since: int,
    until: int,
    *,
    overhead: Optional[bool] = None,
    category: Optional[str] = None,
) -> dict[str, dict[int, int]]:
    out: dict[str, dict[int, int]] = defaultdict(dict)
    for ev in events:
        t, gw, is_ov = _unpack_event(ev)
        if category is not None and event_category(ev) != category:
            continue
        if overhead is not None and is_ov is not overhead:
            continue
        if since <= t < until:
            m = minute_of(t)
            out[gw][m] = out[gw].get(m, 0) + 1
    return out
