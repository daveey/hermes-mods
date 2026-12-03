"""Change-proportional inputs of the sidebar waiting source and the close-out host pass (WAITING-INPUTS.md).

Design t_01a1d563324d7e8e §3 row C, review R11, condition C15. Read-only; keeps no state.db connection open
(IDLE-READS.md). It only decides WHEN ``pending_closeouts`` (or a host-pass row) must be redone:

* :class:`LineageWatch`: a per-lineage transcript watermark per state.db: the highest ``messages.id`` (any row and
  active rows), the sessions' ``transcript_revision``, ``end_reason`` and compression-child count. Index seeks, never
  the full ``transcript_key`` scan, and never the global state.db stat as a VALUE (R11: it moves in ~47% of 2 s
  windows); the stat only gates re-running the seeks in this process.
* :func:`row_key` / :class:`RowCache`: the inputs of ONE ledger row (its fields, its cards as read, its lineage
  watermark). A pass re-reconciles only rows whose key moved.

"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

logger = logging.getLogger("chat_closeout")

VERSION = 1
FLOOR_S = 600.0              # every key carries this bucket: a missed input is recomputed within 10 min (C9)


class Unportable(Exception):
    """A key part only this process can compare (a stat fallback holding a connection): no cross-process key."""


class Unvouched(Exception):
    """A state.db whose triggers cannot vouch for in-place message rewrites: no transcript watermark."""


def digest(value: Any) -> str:
    return hashlib.sha1(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def strict_digest(value: Any) -> str:
    """``digest`` of plain JSON data only: anything else raises (a cross-process key must not stringify objects)."""
    return hashlib.sha1(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_stat(path: Optional[Path]) -> Optional[tuple]:
    """(dev, ino, size, mtime_ns) of the file and its -wal: a process-local GATE only, never a key value."""
    if path is None:
        return None
    out = []
    for p in (Path(path), Path(str(path) + "-wal")):
        try:
            st = p.stat()
            out.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        except OSError:
            out.append(None)
    return tuple(out)


def portable(value: Any) -> Any:
    """``value`` as plain JSON data, by core's annotation-host rule (``kanban_annotation_host._portable``): a board
    content key's stat fallback keeps its stat and drops the connection/version only this process can read; an
    unreadable board's key (``("stat", stat, object())``) raises :class:`Unportable`."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (tuple, list)):
        if value[:1] in (("stat",), ["stat"]):
            if len(value) != 4:
                raise Unportable("unreadable board")
            return ["stat", portable(value[1])]
        return [portable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): portable(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, frozenset) or isinstance(value, set):
        return sorted(portable(v) for v in value)
    raise Unportable(type(value).__name__)


def portable_digest(value: Any, _memo: dict[int, tuple[Any, str]] = {}) -> str:  # noqa: B006 - process memo
    """``digest(portable(value))``, reused while ``value`` is the very same object (core's content keys are cached
    tuples: a board's key can be large and is rebuilt only when the board changed). Raises like ``portable``."""
    hit = _memo.get(id(value))
    if hit is not None and hit[0] is value:
        return hit[1]
    out = digest(portable(value))
    if len(_memo) > 256:
        _memo.clear()
    _memo[id(value)] = (value, out)
    return out


# ---- P1 accounting (core ``hermes_cli.loop_accounting``, card A); a no-op on older cores -------------------------
class _NoPass:
    def skip(self) -> None: ...
    def change(self, changed: bool = True) -> None: ...
    def fallback(self, fell_back: bool = True) -> None: ...
    def rows(self, n: int) -> None: ...


def accounting_pass(name: str):
    """``loop_accounting.pass_(name)`` when core has it, else a context yielding a no-op pass."""
    try:
        from hermes_cli import loop_accounting as la
        return la.pass_(name)
    except Exception:
        return contextlib.nullcontext(_NoPass())


# ---- local transcript watermarks ------------------------------------------------
class LineageWatch:
    """Per-session transcript watermarks per state.db. A db is re-queried only when its stat moved (a process-local
    gate) or new ids are asked for, on one short-lived connection (never retained, IDLE-READS.md).

    ``vouch(conn)`` (the plugin passes core's ``TRANSCRIPT_TRIGGERS`` check): False when the db's triggers cannot
    vouch that ``transcript_revision`` moves on an in-place rewrite; then, like core ``transcript_key``, there is
    no watermark (no reuse)."""

    def __init__(self, vouch: Optional[Callable[[sqlite3.Connection], bool]] = None) -> None:
        self.lock = threading.Lock()
        self.vouch = vouch
        self.dbs: dict[str, tuple[Optional[tuple], frozenset, dict[str, tuple]]] = {}  # path -> (stat, ids, rows)
        self.queries = 0

    def clear(self) -> None:
        with self.lock:
            self.dbs.clear()

    def _query(self, path: Path, ids: list[str], connect: Callable[[Path], Any]) -> dict[str, tuple]:
        """``connect(path)``: a context manager yielding a read-only connection (the plugin's ``_ro``: the running
        pass's pooled one, else a fresh one closed after use)."""
        with connect(path) as conn:
            return self._read(conn, ids)

    def _read(self, conn: sqlite3.Connection, ids: list[str]) -> dict[str, tuple]:
        mcols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        scols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        if "id" not in scols:
            return {}
        rev = "s.transcript_revision" if "transcript_revision" in scols else "NULL"
        end = "s.end_reason" if "end_reason" in scols else "NULL"
        kids = ("(SELECT COUNT(*) FROM sessions c WHERE c.parent_session_id = s.id)"
                if "parent_session_id" in scols else "NULL")
        if "session_id" in mcols:
            top = "(SELECT MAX(m.id) FROM messages m WHERE m.session_id = s.id)"
            if "active" in mcols:
                # Core ``transcript_key``'s terms per session, index-only (idx_messages_session_active): an active
                # flip or delete below the max moves the count and id sum, a timestamp repair (no trigger covers
                # ``timestamp``) the timestamp sum.
                act = ("(SELECT json_array(MAX(m.id), COUNT(*), TOTAL(m.id), TOTAL(m.timestamp)) FROM messages m "
                       "WHERE m.session_id = s.id AND m.active = 1)")
            else:
                act = "NULL"
        else:
            top = act = "NULL"
        out: dict[str, tuple] = {}
        began = not conn.in_transaction
        if began:
            conn.execute("BEGIN")  # one snapshot for every id
        try:
            if self.vouch is not None and ("transcript_revision" not in scols or not self.vouch(conn)):
                raise Unvouched("state.db cannot vouch for in-place message rewrites")
            for i in range(0, len(ids), 300):
                chunk = ids[i:i + 300]
                for r in conn.execute(f"SELECT s.id, {top}, {act}, {rev}, {end}, {kids} FROM sessions s "
                                      f"WHERE s.id IN ({','.join('?' for _ in chunk)})", chunk):
                    out[str(r[0])] = tuple(r[1:])
        finally:
            if began:
                conn.rollback()  # read-only: no transaction outlives this read
        self.queries += 1
        return out

    def watermarks(self, paths: Iterable[Path], ids: Iterable[str],
                   connect: Callable[[Path], Any]) -> Optional[dict[str, tuple]]:
        """``{session id: ((db name, watermark), ...)}`` for the ids found; None when a state.db can't be read."""
        want = frozenset(str(i) for i in ids if i)
        paths = [Path(p) for p in paths]
        found: dict[str, list] = {}
        with self.lock:
            for path in paths:
                key = str(path)
                st = file_stat(path)
                hit = self.dbs.get(key)
                if hit is not None and hit[0] == st and want <= hit[1]:
                    rows = hit[2]
                else:
                    try:
                        rows = self._query(path, sorted(want), connect) if want else {}
                    except (sqlite3.Error, OSError, Unvouched):
                        logger.debug("chat-closeout: lineage watermark of %s unavailable", path, exc_info=True)
                        self.dbs.pop(key, None)
                        return None
                    if file_stat(path) == st:
                        self.dbs[key] = (st, want, rows)
                    else:
                        self.dbs.pop(key, None)  # moved while read: labels nothing, read again next time
                name = path.parent.name if path.parent.parent.name == "profiles" else "default"
                for sid in want:
                    if sid in rows:
                        found.setdefault(sid, []).append([name, list(rows[sid])])
            live = {str(p) for p in paths}
            for key in [k for k in self.dbs if k not in live]:
                self.dbs.pop(key, None)
        return {sid: tuple(tuple(x) for x in v) for sid, v in found.items()}


def lineage_key(marks: Optional[dict[str, tuple]], ids: Iterable[str]) -> Optional[list]:
    """The watermark of one lineage (its ids in order), None when unreadable."""
    if marks is None:
        return None
    return [[i, [list(x) for x in marks.get(i, ())]] for i in dict.fromkeys(i for i in ids if i)]


# ---- per-row cache --------------------------------------------------------------------------------------------
def card_view(cards: Any, keys: Iterable[str], drop: Iterable[str] = ()) -> Any:
    """What a read says about ``keys``: each card as read (without the ``drop`` fields) plus the read's uncertainty
    about them."""
    keys = sorted(set(keys))
    drop = frozenset(drop)

    def seen(card: Any) -> Any:
        return {k: v for k, v in card.items() if k not in drop} if drop and isinstance(card, dict) else card

    return [[k, seen((cards or {}).get(k))] for k in keys] + [
        sorted(set(getattr(cards, "uncertain", ())) & set(keys)),
        sorted(set(getattr(cards, "absence_veto", ())) & set(keys)),
        bool(getattr(cards, "readable", True))]


def row_key(row: dict, cards: Any, lineage: Optional[list], fields: Optional[Iterable[str]] = None,
            extra: Any = None, drop: Iterable[str] = ()) -> Optional[str]:
    """Everything one row's settlement reads: its fields (``None``: the whole row), its batch and covered cards as
    read (without the ``drop`` card fields), and its lineage's transcript watermark. None (never reused) when the
    watermark is unknown."""
    if lineage is None:
        return None
    keys = set(row.get("batch") or []) | set(row.get("covered") or [])
    own = sorted(row.items()) if fields is None else [[f, row.get(f)] for f in fields]
    return digest([own, card_view(cards, keys, drop), lineage, extra])


class RowCache:
    """``{session id: (row key, result)}``: the last outcome of each row and the inputs it was computed from."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.rows: dict[str, tuple[str, Any]] = {}

    def clear(self) -> None:
        with self.lock:
            self.rows.clear()

    def get(self, sid: str, key: Optional[str]) -> Optional[tuple[str, Any]]:
        if key is None:
            return None
        with self.lock:
            hit = self.rows.get(sid)
        return hit if hit is not None and hit[0] == key else None

    def put(self, sid: str, key: Optional[str], result: Any) -> None:
        with self.lock:
            if key is None:
                self.rows.pop(sid, None)
            else:
                self.rows[sid] = (key, result)

    def keep(self, sids: Iterable[str]) -> None:
        keep = set(sids)
        with self.lock:
            for sid in [s for s in self.rows if s not in keep]:
                self.rows.pop(sid)
