"""follow-through: keep "when card X finishes, do Y" promises alive outside the conversation.

Pure logic, no Hermes imports, so tests drive it with throwaway SQLite files and fake messaging tools.

Three failure points it watches (all seen in one real incident, see README):
1. A parent keeps a delivery for itself when it spawns/comments on a child card ("do NOT send it yourself, the
   parent session sends it"). Remembering it in chat context is not durable: notices can be lost and compaction
   tells the model not to act on summarized requests. -> steer to a dependent follow-up card (``parents=[child]``),
   which the dispatcher runs by itself when the child completes.
2. A child the session subscribed to completed with an explicitly undelivered handoff ("minted but NOT sent")
   and nothing has delivered it yet -> a per-turn reminder quoting the recorded authorization, until a follow-up
   card exists or a ``follow-through: SENT`` / ``DELIVERED`` marker comment is recorded on the child.
   Also covers a completion notice that never reached this chat at all (not one still in flight to it, nor one
   for a card it subscribed to only after completion).
3. A send tool returned success but the readback shows nothing -> the result says delivery is NOT verified.
"""
from __future__ import annotations
import os
import unicodedata

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


_board_db_files = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "kanban_inventory.py"))["board_db_files"]

# --- 1. obligation kept by the parent -------------------------------------------------------------------------
_KEEP = re.compile(
    r"(?:\bdo\s+not|\bdon'?t|\bnever)\s+(?:send|message|deliver|post|forward|share|whatsapp|text|email)\b[^.\n]{0,60}"
    r"\byourself\b"
    r"|\b(?:parent|coordinator|calling|this)\s+(?:session|chat|agent)\b[^.\n]{0,40}"
    r"\b(?:will\s+|'ll\s+)?(?:sends?|delivers?|messages?|posts?|forwards?|shares?)\b"
    r"|\bdo\s+not\s+send\s+it\b",
    re.I)


def _instruction_text(text: str) -> str:
    """Exclude quoted test data, not plain instructions or quoted delivery authority elsewhere."""
    chunks, pending, test_level = [], [], None

    def flush():
        block = "".join(pending)
        # Fences first; then inline/multiline quoted test strings.
        block = re.sub(r'```.*?```|~~~.*?~~~|`[^`]*`|"[^"]*"|“[^”]*”|(?<!\w)\'[^\']*\'(?!\w)',
                       " ", block, flags=re.S)
        chunks.append(block)
        pending.clear()

    for line in text.splitlines(keepends=True):
        heading = re.match(r"^\s*(#{1,6})\s+(.+)", line)
        if heading:
            level, title = len(heading[1]), heading[2]
            if test_level is not None and level <= test_level:
                flush()
                test_level = None
            if re.search(r"\b(?:tests?|acceptance)\b", title, re.I):
                test_level = level if test_level is None else test_level
        if test_level is not None:
            pending.append(line)
        elif re.search(r"\b(?:examples?|test strings)\b", line, re.I):
            pending.append(line)
            flush()
        else:
            chunks.append(line)
    flush()
    return "".join(chunks)


def kept_obligation(text: str) -> bool:
    """True when a card body/comment says the PARENT (not the worker) will deliver something later."""
    return bool(text and _KEEP.search(_instruction_text(text)))


# --- 2. undelivered handoff ---------------------------------------------------------------------------------
_UNDELIVERED = re.compile(
    r"\b(?:not|never)\s+(?:yet\s+)?(?:been\s+)?(?:sent|messaged|posted|forwarded|shared)\b"
    r"|\b(?:message|invite|link|email|artifact|file|report|document)\b[^.\n]{0,60}"
    r"\b(?:not|never)\s+(?:yet\s+)?(?:been\s+)?delivered\b"
    r"|\b(?:not|never)\s+(?:yet\s+)?(?:been\s+)?delivered\s+(?:the\s+)?"
    r"(?:message|invite|link|email|artifact|file|report|document)\b"
    r"|\bminted\s+but\s+not\b|\bparent\s+session\s+(?:sends|delivers|will)\b|\bdid\s+not\s+send\b",
    re.I)
_RESOLVED_MARKER = re.compile(r"follow-through:\s*(?:SENT|DELIVERED|DONE|CANCELLED)\b", re.I)
# Explicit successor references are ownership claims, never delivery authorization.
_SUCCESSOR = re.compile(
    r"\b(?:replacement|successor)\s+(?:owner\s+)?(?:card\s+)?(t_[a-zA-Z0-9]+)\b"
    r"|\bsuperseded\s+by\s+(?:card\s+)?(t_[a-zA-Z0-9]+)\b"
    r"|\bowner\s+(t_[a-zA-Z0-9]+)\s+retains\b", re.I)
FOLLOWUP_KEY_PREFIX = "followup:"
# A notice the notifier claimed for a chat stays unacked until the chat's running turn ends; core treats a live
# claim older than this as stuck (hermes_cli/kanban_db_notify.py NOTIFY_CLAIM_STALE_S). Until then it is in flight,
# not missed.
NOTICE_CLAIM_STALE_S = 15 * 60


def undelivered_handoff(summary: str) -> bool:
    return bool(summary and _UNDELIVERED.search(summary))


def kanban_dbs(home: Path) -> list[Path]:
    out = [home / "kanban.db"] + _board_db_files(home / "kanban" / "boards")
    return [p for p in out if p.is_file()]


def _ro_connect(path, timeout=10):
    """Read-only open. mode=ro fails on a WAL db while its -wal/-shm is absent (writers delete them on last close),
    so fall back to mode=rw + query_only, which reads the same data and never writes rows."""
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
        c.execute("select 1 from sqlite_master limit 1")
        return c
    except sqlite3.OperationalError:
        c = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=timeout)
        c.execute("PRAGMA query_only=ON")
        return c


def _ro(path: Path) -> sqlite3.Connection:
    conn = _ro_connect(path, timeout=2)
    conn.row_factory = sqlite3.Row
    return conn


def _table_cols(conn, table) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def _is_default_home(home: Optional[Path]) -> bool:
    if home is None:
        return True
    try:
        return Path(home).expanduser().resolve() == _hermes_home().expanduser().resolve()
    except Exception:
        return False


def _is_default_state_db(state_db: Optional[Path]) -> bool:
    if state_db is None:
        return True
    try:
        return Path(state_db).expanduser().resolve() == (_hermes_home() / "state.db").expanduser().resolve()
    except Exception:
        return False


def _use_aurora_sessions(state_db: Optional[Path]) -> bool:
    if not _is_default_state_db(state_db):
        return False
    try:
        from hermes_cli import aurora_sessions as _as  # type: ignore
        return bool(_as.is_aurora_primary_enabled())
    except Exception:
        return os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower() in ("1", "true", "yes", "on")


def _use_aurora_kanban(home: Optional[Path]) -> bool:
    if not _is_default_home(home):
        return False
    try:
        from hermes_cli import aurora_kanban as _ak  # type: ignore
        return bool(_ak.is_primary() or _ak.is_enabled())
    except Exception:
        return os.environ.get("HERMES_AURORA_PRIMARY", "").strip().lower() in ("1", "true", "yes", "on")


# No new HTTP work after this shared deadline. Each request also gets the remaining
# timeout; fixed call/detail limits bound work even on a very fast server.
AURORA_SCAN_SECONDS = 2.0
AURORA_SCAN_CALLS = 24
AURORA_SCAN_DETAILS = 12


class _ScanBudget:
    def __init__(self):
        self.deadline = time.monotonic() + AURORA_SCAN_SECONDS
        self.calls = 0

    def take(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or self.calls >= AURORA_SCAN_CALLS:
            raise TimeoutError("follow-through scan budget exhausted")
        self.calls += 1
        return remaining

    def expired(self):
        return time.monotonic() >= self.deadline or self.calls >= AURORA_SCAN_CALLS


def _session_json(path, params, budget):
    # The public session wrappers have no per-call timeout argument. Use their
    # authenticated client without mutating its shared timeout or process env.
    from hermes_cli import aurora_sessions as _as
    response = _as._get_client().get(path, params=params, timeout=budget.take())
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("invalid session response")
    return data


def session_keys(state_db: Optional[Path], session_id: str, _budget=None) -> set[str]:
    """The ids a chat's kanban subscriptions may carry: its own id, its stored session_key and its ancestors
    (compression can rotate the agent session id under one chat)."""
    keys = {session_id} if session_id else set()
    if not session_id:
        return keys
    if _use_aurora_sessions(state_db):
        try:
            from hermes_cli import aurora_sessions as _as  # type: ignore
            cur: Optional[str] = session_id
            seen = 0
            while cur and seen < 20:
                seen += 1
                if _budget is None:
                    row = _as.get_session(cur)
                else:
                    data = _session_json(f"/v1/sessions/{cur}", {}, _budget)
                    row = data.get("session")
                    if isinstance(row, dict):
                        # Match get_session's metadata projection while keeping the
                        # request-scoped timeout (no extra HTTP/conversion reads).
                        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
                        row = dict(row, session_key=meta.get("session_key") or row.get("session_key"),
                                   parent_session_id=row.get("parent_session_id") or meta.get("parent_session_id"),
                                   _lineage_ids=data.get("lineage_ids") or [])
                if not isinstance(row, dict):
                    break
                if row.get("session_key"):
                    keys.add(str(row["session_key"]))
                for lid in (row.get("_lineage_ids") or ()):
                    if lid:
                        keys.add(str(lid))
                nxt = row.get("parent_session_id")
                cur = str(nxt) if nxt and str(nxt) != cur else None
                if cur:
                    keys.add(cur)
        except Exception:
            pass
        return keys
    if not state_db or not state_db.is_file():
        return keys
    try:
        with _ro(state_db) as conn:
            cols = _table_cols(conn, "sessions")
            cur, seen = session_id, 0
            while cur and seen < 20:
                seen += 1
                row = conn.execute("SELECT * FROM sessions WHERE id=?", (cur,)).fetchone()
                if not row:
                    break
                if "session_key" in cols and row["session_key"]:
                    keys.add(row["session_key"])
                cur = row["parent_session_id"] if "parent_session_id" in cols else None
                if cur:
                    keys.add(cur)
    except sqlite3.Error:
        pass
    return keys


def _seen_in_chat(state_db: Optional[Path], keys: Iterable[str], needle: str) -> bool:
    key_list = [k for k in keys if k]
    if not key_list:
        return True
    if _use_aurora_sessions(state_db):
        try:
            from hermes_cli import aurora_sessions as _as  # type: ignore
            for k in key_list:
                resp = _as.get_messages(k, limit=500, order="latest", channel="all", include_ancestors=True)
                if not isinstance(resp, dict):
                    continue
                for m in resp.get("messages") or ():
                    content = m.get("content")
                    if isinstance(content, str) and needle in content:
                        return True
            return False
        except Exception:
            return True  # can't tell: don't claim a notice was missed
    if not state_db or not state_db.is_file():
        return True  # can't tell: don't claim a notice was missed
    try:
        with _ro(state_db) as conn:
            q = "SELECT 1 FROM messages WHERE session_id IN (%s) AND content LIKE ? LIMIT 1" % ",".join("?" * len(key_list))
            return conn.execute(q, (*key_list, f"%{needle}%")).fetchone() is not None
    except sqlite3.Error:
        return True


def _completion_notices(tid: str) -> tuple[str, str]:
    """The two texts a completion reaches a chat as: the "✔ … Kanban <id> done" notice line, and the wake leg of a
    notify+wake subscription, "[kanban] Task <id> completed." Either one means the chat was told."""
    return f"Kanban {tid} done", f"[kanban] Task {tid} completed"


def _automation_descriptor(payload: dict) -> dict:
    """The automation descriptor of an admission payload (gateway/kanban_wake_fold.py ``_descriptor``)."""
    desc = payload.get("local_automation_v1") or (payload.get("native_text_v1") or {}).get("automation") or {}
    return desc if isinstance(desc, dict) else {}


def _match_admission_row(row: dict, tid: str, needles: tuple[str, str]) -> Optional[int]:
    raw_val = row.get("payload_json") if "payload_json" in row else row.get("payload")
    payload: Optional[dict] = None
    if isinstance(raw_val, dict):
        payload = raw_val
        try:
            raw = json.dumps(raw_val, ensure_ascii=False)
        except Exception:
            raw = str(raw_val)
    else:
        raw = str(raw_val or "")
    seq = row.get("seq")
    seq_val = int(seq) if isinstance(seq, int) or (isinstance(seq, str) and seq.isdigit()) else 0
    if any(text in raw for text in needles):
        return seq_val
    if payload is None:
        try:
            parsed = json.loads(raw)
            payload = parsed if isinstance(parsed, dict) else None
        except ValueError:
            payload = None
    if not isinstance(payload, dict):
        return None
    desc = _automation_descriptor(payload)
    if any(text in str(desc.get("display_text") or "") for text in needles):
        return seq_val
    cards = desc.get("kanban_cards")
    for card in cards if isinstance(cards, list) else []:
        if isinstance(card, dict) and card.get("task_id") == tid and "completed" in (card.get("kinds") or []):
            return seq_val
    return None


def _queued_admission(state_db: Optional[Path], keys: Iterable[str], tid: str) -> Optional[int]:
    """The seq of a still-queued admission for this chat that carries ``tid``'s completion: a Kanban wake (often a
    batch that later wakes folded into, gateway/kanban_wake_fold.py) waiting behind the running turn. Such a notice
    is in flight, not missed. A cancelled ``[folded into a later completion batch]`` row does not count by itself;
    the queued batch it folded into does. Fails open: no table (an older state.db) or an unreadable one returns
    None, i.e. no suppression."""
    key_list = [k for k in keys if k]
    if not key_list:
        return None
    needles = _completion_notices(tid)
    if _use_aurora_sessions(state_db):
        try:
            from hermes_cli import aurora_sessions as _as  # type: ignore
        except Exception:
            return None
        for k in key_list:
            try:
                rows = _as.list_admissions(k, pending_only=True, status="queued", limit=100)
            except Exception:
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                hit = _match_admission_row(row, tid, needles)
                if hit is not None:
                    return hit
        return None
    if not state_db or not state_db.is_file():
        return None
    try:
        with _ro(state_db) as conn:
            rows = conn.execute(
                "SELECT seq, payload_json FROM session_admissions WHERE status='queued' AND target_session_id IN (%s) "
                "ORDER BY seq" % ",".join("?" * len(key_list)), key_list).fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        hit = _match_admission_row(dict(row), tid, needles)
        if hit is not None:
            return hit
    return None


def _tui_subs(conn: sqlite3.Connection, keys: Iterable[str]) -> list:
    """This chat's TUI notice subscriptions, with the in-flight claim columns (NULL on a board from before them)."""
    keys = tuple(keys)
    if not keys:
        return []
    where = " FROM kanban_notify_subs WHERE lower(platform)='tui' AND chat_id IN (%s)" % ",".join("?" * len(keys))
    try:
        return conn.execute("SELECT task_id, last_event_id, created_at, inflight_from, inflight_at" + where,
                            keys).fetchall()
    except sqlite3.OperationalError:
        return conn.execute("SELECT task_id, last_event_id, created_at, NULL AS inflight_from, NULL AS inflight_at"
                            + where, keys).fetchall()


def _in_flight(sub, ev, now: float) -> bool:
    """The completion event sits in the sub's unacked claim ``(inflight_from, last_event_id]`` and that claim is
    younger than NOTICE_CLAIM_STALE_S (a claim from before ``inflight_at`` existed is dated by the event)."""
    start = sub["inflight_from"]
    if start is None or not int(start) < ev["id"] <= int(sub["last_event_id"] or 0):
        return False
    return now - float(sub["inflight_at"] or ev["created_at"] or 0) < NOTICE_CLAIM_STALE_S


class _NoticeWindow:
    """One shared set of reads; absence is proven only by a complete window."""
    def __init__(self, keys, budget, session_id=None):
        self.histories = []
        self.admissions = []
        self.admissions_complete = True
        self.complete = True
        # All discovery keys are ancestors or routing aliases of session_id.
        # include_ancestors covers those histories in one request; admissions
        # are addressed by each target key and must be read separately.
        for key in ([session_id] if session_id else sorted(keys)):
            try:
                data = _session_json(f"/v1/sessions/{key}/messages", dict(
                    limit=500, offset=0, order="latest", channel="all",
                    include_ancestors="true"), budget)
                rows = data.get("messages")
                if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                    raise ValueError("invalid messages")
                # The public wrapper converts IDs with int(raw["id"]);
                # malformed rows must not prove that a notice was absent.
                for row in rows:
                    int(row["id"])
                if data.get("session_found") is False:
                    raise ValueError("session history unavailable")
                self.histories.append(rows)
            except Exception:
                self.complete = False
        for key in sorted(keys):
            try:
                data = _session_json(f"/v1/sessions/{key}/admissions", dict(
                    pending_only="true", status="queued", limit=100), budget)
                rows = data.get("admissions")
                if (not isinstance(rows, list) or len(rows) >= 100 or
                        not all(isinstance(r, dict) and "seq" in r and
                                ("payload" in r or "payload_json" in r) for r in rows)):
                    raise ValueError("incomplete admissions")
                self.admissions.extend(rows)
            except Exception:
                self.admissions_complete = False
            if budget.expired():
                self.complete = False
                self.admissions_complete = False
                break

    def seen_or_unknown(self, tid, completed_at, parse_time):
        needles = _completion_notices(tid)
        if not self.complete or not self.admissions_complete:
            return True
        for rows in self.histories:
            if any(any(n in str(r.get("content") or "") for n in needles) for r in rows):
                return True
            if len(rows) >= 500:
                # No cursor/has_more is exposed by the public wrapper. A full
                # latest page cannot prove absence unless it reaches completion.
                stamps = [parse_time(r.get("timestamp") or r.get("created_at")) for r in rows]
                if not stamps or any(s is None for s in stamps) or min(stamps) > completed_at:
                    return True
        return False

    def queued(self, tid):
        for row in self.admissions:
            if isinstance(row, dict):
                hit = _match_admission_row(row, tid, _completion_notices(tid))
                if hit is not None:
                    return hit
        return None


def _open_followups_aurora(state_db: Optional[Path], keys: set[str], now: float, max_age_s: float,
                           _budget=None, _session_id=None) -> list[dict]:
    found: list[dict] = []
    budget = _budget or _ScanBudget()
    if not keys or budget.expired():
        return found
    try:
        from hermes_cli import aurora_kanban as _ak  # type: ignore
        client = _ak.AuroraKanbanClient(timeout_s=budget.take())
        cards = client.list_cards(include_terminal=True, limit=500)
    except Exception:
        return found
    # The current cards API has no offset/cursor. A saturated inventory is
    # unknown: an omitted successor/follow-up could suppress any reminder.
    # Never turn a partial board into a false absence claim.
    if not isinstance(cards, list) or len(cards) >= 500 or budget.expired():
        return found
    notices = None
    details = 0
    known_tasks = {str(c.get("id") or "") for c in cards if isinstance(c, dict) and c.get("id")}
    followup_parents: set[str] = set()
    for c in cards:
        if not isinstance(c, dict):
            continue
        idem = str(c.get("idempotency_key") or "")
        title_l = str(c.get("title") or "").lower()
        if not (idem.startswith(FOLLOWUP_KEY_PREFIX) or title_l.startswith("follow-up")):
            continue
        meta = c.get("metadata") if isinstance(c.get("metadata"), dict) else {}
        for dep in (*list(c.get("depends_on") or ()), *list(c.get("parents") or ()),
                    *list(meta.get("depends_on") or ()), *list(meta.get("parents") or ())):
            if isinstance(dep, str) and dep:
                followup_parents.add(dep)
            elif isinstance(dep, dict) and dep.get("id"):
                followup_parents.add(str(dep["id"]))
    for c in cards:
        if not isinstance(c, dict) or c.get("status") != "done":
            continue
        tid = str(c.get("id") or "")
        if not tid or tid in followup_parents:
            continue
        linked = set(_ak._card_linked_sessions(c))
        if not (linked & keys):
            continue
        completed_at = _ak._parse_iso_epoch_s(c.get("completed_at")) or _ak._parse_iso_epoch_s(c.get("updated_at"))
        if not completed_at or now - completed_at > max_age_s:
            continue
        if budget.expired() or details >= AURORA_SCAN_DETAILS:
            break
        if notices is None:
            notices = _NoticeWindow(keys, budget, _session_id)
        try:
            client.timeout_s = budget.take()
            details += 1
            raw_detail = client.get_card(tid)
        except Exception:
            continue  # unknown detail may contain a resolved marker
        if budget.expired():
            break
        # Missing/malformed detail may hide a resolution or obligation.
        if (not isinstance(raw_detail, dict) or not isinstance(raw_detail.get("card"), dict) or
                raw_detail["card"].get("id") != tid or
                not isinstance(raw_detail.get("comments"), list) or
                not all(isinstance(cm, dict) and isinstance(cm.get("body"), str)
                        for cm in raw_detail["comments"]) or
                not isinstance(raw_detail.get("runs"), list)):
            continue
        card_full = raw_detail["card"]
        runs_raw = (raw_detail.get("runs") if isinstance(raw_detail, dict) else None) or []
        comments_raw = (raw_detail.get("comments") if isinstance(raw_detail, dict) else None) or []
        completed_runs = [
            r for r in runs_raw
            if isinstance(r, dict) and (r.get("outcome") == "completed" or r.get("status") in ("done", "completed"))
        ]
        completed_runs.sort(
            key=lambda r: (_ak._parse_iso_epoch_s(r.get("ended_at") or r.get("started_at")) or 0, str(r.get("id") or ""))
        )
        run_summary = next((str(r.get("summary") or "") for r in reversed(completed_runs) if r.get("summary")), None)
        summary = run_summary or str(card_full.get("result") or "")
        body = str(card_full.get("body") or "")
        comments = [str(cm.get("body") or "") for cm in comments_raw if isinstance(cm, dict)]
        resolved = any(_RESOLVED_MARKER.search(cm) for cm in comments)
        followup = tid in followup_parents
        kept = kept_obligation(body) or any(kept_obligation(cm) for cm in comments)
        successors = {value for match in _SUCCESSOR.findall(summary) for value in match if value}
        successors.discard(tid)
        has_successor = bool(successors & known_tasks)
        unresolved_successor = bool(successors) and not has_successor and bool(
            re.search(r"\bsuperseded\b", summary, re.I) or undelivered_handoff(summary))
        undelivered = kept or (undelivered_handoff(summary) and not has_successor)
        created_at = _ak._parse_iso_epoch_s(card_full.get("created_at")) or 0
        meta = card_full.get("metadata") if isinstance(card_full.get("metadata"), dict) else {}
        linked_at = _ak._parse_iso_epoch_s(meta.get("linked_at"))
        owning_in_keys = str(card_full.get("owning_session_id") or "") in keys
        owed_notice = owning_in_keys or (linked_at is None and created_at <= completed_at) or (
            linked_at is not None and linked_at <= completed_at)
        missed = owed_notice and not notices.seen_or_unknown(tid, completed_at, _ak._parse_iso_epoch_s)
        queued = notices.queued(tid) if missed else None
        if queued is not None:
            missed = False
        if resolved or followup or not (undelivered or missed or unresolved_successor):
            continue
        authority = [s.strip() for s in [body, *comments] if kept_obligation(s or "")]
        lane = str(card_full.get("lane") or "default")
        found.append(dict(task_id=tid, title=str(card_full.get("title") or ""), completed_at=completed_at, event_id=0,
                          summary=summary, undelivered=undelivered, missed_notice=missed,
                          unresolved_successor=unresolved_successor, queued_admission=queued,
                          authority=[_excerpt(a) for a in authority[-2:]], db=f"aurora:{lane}"))
    found.sort(key=lambda r: -(r["completed_at"] or 0))
    return found


def open_followups(home: Path, state_db: Optional[Path], session_id: str, now: Optional[float] = None,
                   max_age_s: float = 7 * 86400) -> list[dict]:
    """Completed child cards this chat subscribed to whose handoff is explicitly undelivered and that nothing
    has delivered yet, plus completions whose notice never reached this chat (only when the chat was already
    subscribed at completion). Newest first."""
    now = time.time() if now is None else now
    if _use_aurora_kanban(home):
        budget = _ScanBudget()
        keys = session_keys(state_db, session_id, _budget=budget)
        return _open_followups_aurora(state_db, keys, now, max_age_s, _budget=budget, _session_id=session_id)
    keys = session_keys(state_db, session_id)
    found: list[dict] = []
    dbs = kanban_dbs(home)
    # Include every readable board, independent of subscriptions and task state.
    known_tasks = set()
    for db in dbs:
        try:
            owner_conn = _ro(db)
            try:
                known_tasks.update(row[0] for row in owner_conn.execute("SELECT id FROM tasks"))
            finally:
                owner_conn.close()
        except sqlite3.Error:
            pass  # Unreadable ownership must not suppress a reminder.
    for db in dbs:
        try:
            conn = _ro(db)
        except sqlite3.Error:
            continue
        with conn:
            try:
                subs = _tui_subs(conn, keys)
            except sqlite3.Error:
                continue
            for sub in subs:
                tid = sub["task_id"]
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                if not task or task["status"] != "done":
                    continue
                ev = conn.execute("SELECT id, payload, created_at FROM task_events WHERE task_id=? AND kind='completed' "
                                  "ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
                if not ev or now - (ev["created_at"] or 0) > max_age_s:
                    continue
                try:
                    payload = json.loads(ev["payload"] or "{}") or {}
                except ValueError:
                    payload = {}
                run = conn.execute("SELECT summary FROM task_runs WHERE task_id=? AND outcome='completed' "
                                   "ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
                summary = (run["summary"] if run and run["summary"] else None) or payload.get("summary") or \
                    (task["result"] if "result" in task.keys() else "") or ""
                comments = [r["body"] for r in conn.execute(
                    "SELECT body FROM task_comments WHERE task_id=? ORDER BY id", (tid,))]
                resolved = any(_RESOLVED_MARKER.search(c or "") for c in comments)
                followup = conn.execute(
                    "SELECT t.id, t.status FROM task_links l JOIN tasks t ON t.id=l.child_id WHERE l.parent_id=? "
                    "AND (t.idempotency_key LIKE ? OR lower(t.title) LIKE 'follow-up%')",
                    (tid, FOLLOWUP_KEY_PREFIX + "%")).fetchone() if "idempotency_key" in task.keys() else None
                kept = kept_obligation(task["body"] or "") or any(kept_obligation(c or "") for c in comments)
                successors = {value for match in _SUCCESSOR.findall(summary) for value in match if value}
                successors.discard(tid)  # A self-reference cannot transfer ownership.
                has_successor = bool(successors & known_tasks)
                unresolved_successor = bool(successors) and not has_successor and bool(
                    re.search(r"\bsuperseded\b", summary, re.I) or undelivered_handoff(summary))
                undelivered = kept or (undelivered_handoff(summary) and not has_successor)
                # Only a chat already subscribed when the card completed was owed its notice. A later subscription
                # (the chat commented on, or linked, the done card) starts past the completion event, so the
                # notifier never sends it one: that is not a missed notice.
                owed_notice = (sub["created_at"] or 0) <= (ev["created_at"] or 0)
                # A notice claimed for this chat and not yet acked is in flight: the backend delivers it when the
                # chat's current turn ends. It counts as missed only once that claim is stale.
                missed = owed_notice and not _in_flight(sub, ev, now) and \
                    not any(_seen_in_chat(state_db, keys, text) for text in _completion_notices(tid))
                # A notice delivered over the wake leg waits in the chat's FIFO as a queued admission (often a
                # batch later wakes folded into) until the running turn ends: in flight too, not missed.
                queued = _queued_admission(state_db, keys, tid) if missed else None
                if queued is not None:
                    missed = False
                if resolved or followup or not (undelivered or missed or unresolved_successor):
                    continue
                authority = [s.strip() for s in [task["body"] or "", *comments] if kept_obligation(s or "")]
                found.append(dict(task_id=tid, title=task["title"], completed_at=ev["created_at"], event_id=ev["id"],
                                  summary=summary, undelivered=undelivered, missed_notice=missed,
                                  unresolved_successor=unresolved_successor, queued_admission=queued,
                                  authority=[_excerpt(a) for a in authority[-2:]], db=str(db)))
    found.sort(key=lambda r: -(r["completed_at"] or 0))
    return found


def drop_announced(items: list[dict], user_message: str) -> list[dict]:
    """The completion notice that starts this turn may not be in state.db yet when pre_llm_call runs, so
    open_followups reports it as missed. It is arriving right now: drop a missed-only item, and keep an
    undelivered one without the missed flag."""
    if not user_message:
        return items
    out = []
    for it in items:
        if it["missed_notice"] and any(text in user_message for text in _completion_notices(it["task_id"])):
            if not it["undelivered"] and not it.get("unresolved_successor"):
                continue
            it = dict(it, missed_notice=False)
        out.append(it)
    return out


def _excerpt(text: str, limit: int = 600) -> str:
    """The sentences around the kept-obligation match (the recorded instruction), trimmed."""
    text = _instruction_text(text)
    m = _KEEP.search(text)
    if not m:
        return text[:limit]
    start = max(0, text.rfind("\n", 0, max(0, m.start() - 300)) + 1)
    return re.sub(r"\s+", " ", text[start:start + limit]).strip()


def _redact_capabilities(text: str) -> str:
    """Never echo capability URLs into the prompt-injected note; the agent reads them from the card itself."""
    return re.sub(r"https?://\S+/(?:person|invite|pair|join)/\S+", "<link in the card handoff>", text)


def render_followups(items: list[dict]) -> str:
    lines = ["[follow-through] Unfinished follow-ups from child cards this chat is responsible for:"]
    for it in items:
        why = []
        if it.get("unresolved_successor"):
            why.append("its named successor owner could not be found; verify the ownership handoff")
        if it["missed_notice"]:
            why.append("its completion notice never reached this chat")
        elif it.get("queued_admission") is not None:
            why.append(f"its completion notice is queued behind the running turn (admission {it['queued_admission']})")
        if it["undelivered"]:
            why.append("its handoff is explicitly NOT delivered yet")
        lines.append(f"- {it['task_id']} ({it['title'][:90]}) completed: " + "; ".join(why) + ".")
        lines.append("  Handoff: " + _redact_capabilities(re.sub(r"\s+", " ", it["summary"] or "")[:500]))
        for a in it["authority"]:
            lines.append("  Recorded instruction: " + _redact_capabilities(a))
    if not any(it["undelivered"] for it in items):
        lines.append("Read each handoff (kanban_show) and act on anything this chat still owes for it; if nothing "
                     "is owed, just take note.")
        return "\n".join(lines)
    lines.append(
        "For the undelivered ones, do it now, without waiting to be asked: read the card (kanban_show) for the exact "
        "artifact, check it is "
        "still valid, and perform exactly the recorded action (no wider than recorded; if no instruction is "
        "recorded, ask). Before sending, check the card's comments and the channel's history so you never send "
        "twice. After the action, record kanban_comment(task_id=<card>, body='follow-through: SENT via <channel> "
        "at <time>; delivery verified|not verified') and tell the user. A send tool's success with an empty "
        "readback is 'sent, delivery not verified', never 'delivered'.")
    return "\n".join(lines)


# --- question about a missed action ---------------------------------------------------------------------------
_MISSED_Q = re.compile(
    r"\b(?:did|have|has)\s+(?:you|u|it|bb|anyone)\b[^?\n]{0,60}\b(?:send|sent|deliver(?:ed)?|messag(?:e|ed)|post(?:ed)?|"
    r"forward(?:ed)?|share(?:d)?|do|done|did|finish(?:ed)?|text(?:ed)?|email(?:ed)?|tell|told|reply|replied)\b"
    r"|\bhow\s+am\s+i\s+supposed\s+to\b|\bwhy\s+(?:didn'?t|haven'?t|hasn'?t)\s+you\b|\byou\s+(?:forgot|never)\b",
    re.I)

MISSED_ACTION_NOTE = (
    "[follow-through] The user is asking about an action that may not have happened. If it is something you or a "
    "card were already asked/authorized to do and it is still undone, do it now (check current state first, stay "
    "within what was authorized, avoid duplicates), verify it, and then answer with what you did. An admission "
    "without the action is not an answer.")


def is_missed_action_question(message: str) -> bool:
    return bool(message and not runtime_notice(message) and _MISSED_Q.search(message[:500]))


_NOTICE_TAIL = re.compile(r"\ufe0f?\s*\[")
_BRACKET_NOTICE = re.compile(r"^\[(?:kanban\b|IMPORTANT:|System note:|chat-closeout\b|owner-wake\b)", re.I)


def runtime_notice(text: str) -> bool:
    s = (text or "").lstrip()
    return bool(_BRACKET_NOTICE.match(s) or (s and
        (unicodedata.category(s[0]) == "So" or s[0] == "ℹ") and _NOTICE_TAIL.match(s, 1)))


# --- obligation steer at kanban_create / kanban_comment ----------------------------------------------------------
def obligation_hint(tool_name: str, args: dict, result_text: str) -> Optional[str]:
    """Hint appended to a kanban_create/kanban_comment result that records a delivery the parent keeps."""
    args = args or {}
    try:
        parsed = json.loads(result_text) if result_text else {}
    except (TypeError, ValueError):
        parsed = {}
    if not isinstance(parsed, dict) or parsed.get("error") or parsed.get("ok") is False:
        return None  # nothing was recorded, so nothing to schedule
    if tool_name == "kanban_create":
        text = args.get("body") or ""
        try:
            child = (json.loads(result_text) or {}).get("task_id") or ""
        except (TypeError, ValueError):
            child = ""
    elif tool_name == "kanban_comment":
        text, child = args.get("body") or "", args.get("task_id") or ""
    else:
        return None
    if not child or not kept_obligation(text):
        return None
    if str(args.get("idempotency_key") or "").startswith(FOLLOWUP_KEY_PREFIX):
        return None  # this IS the follow-up card
    return (
        f"[follow-through] You are keeping a delivery for after {child} finishes. Chat memory is not durable "
        f"(completion notices can be lost; compaction says not to act on summarized requests). Schedule it now as a "
        f"dependent card: kanban_create(title='Follow-up: <action> after {child}', assignee=<your profile>, "
        f"parents=['{child}'], idempotency_key='{FOLLOWUP_KEY_PREFIX}{child}:<action-slug>', body=<the user's exact "
        f"instruction quoted, the recipient, where the artifact comes from (the parent's handoff), and: check this "
        f"card's comments and the channel history before sending so it never sends twice; after sending, "
        f"kanban_comment(task_id='{child}', body='follow-through: SENT via <channel> at <time>; delivery verified|"
        f"not verified'); empty readback = not verified>). The dispatcher runs it by itself when {child} completes, "
        f"even if this chat never sees the notice.")


# --- 3. send success + empty readback ---------------------------------------------------------------------------
_SEND_TOOL = re.compile(r"(?:^|__)(?:send_message|send_file|send_audio_message|send_text|send_sms|send_email)$")
_READ_TOOL = re.compile(r"(?:^|__)(?:list_messages|get_chat|get_last_interaction|get_message_context|read_messages|"
                        r"list_chats|search_messages)$")
_EMPTY = re.compile(r"no messages to display|\"messages\"\s*:\s*\[\s*\]|^\s*(?:\[\s*\]|\{\s*\}|null|)\s*$", re.I)
_OK = re.compile(r"\\?\"success\\?\"\s*:\s*true|\bmessage sent\b", re.I)

READBACK_NOTE = (
    "\n[follow-through] Readback is empty, so this send is NOT verified as delivered. Say 'sent (the send tool "
    "returned success); delivery not verified', not 'delivered'. Don't resend because of this alone: an empty "
    "readback is not a failed send.")


class SendTracker:
    """Per-session: last successful send time, so a following empty readback is flagged."""

    def __init__(self, window_s: float = 1800.0, clock: Callable[[], float] = time.time):
        self.window_s, self.clock, self.sent = window_s, clock, {}

    def observe(self, session_id: str, tool_name: str, result_text: str) -> Optional[str]:
        name = tool_name or ""
        if _SEND_TOOL.search(name):
            if _OK.search(result_text or ""):
                self.sent[session_id] = self.clock()
            return None
        if _READ_TOOL.search(name):
            at = self.sent.get(session_id)
            if at and self.clock() - at <= self.window_s and _EMPTY.search(_strip_wrapper(result_text or "")):
                if READBACK_NOTE.strip() not in (result_text or ""):
                    return READBACK_NOTE
        return None


def _strip_wrapper(text: str) -> str:
    """MCP results arrive wrapped in an untrusted-content envelope and/or a {"result": "..."} JSON object."""
    inner = re.sub(r"(?s)^.*?<untrusted_tool_result[^>]*>.*?(\{.*\}|\[.*\]).*?</untrusted_tool_result>.*$", r"\1", text)
    try:
        obj = json.loads(inner)
        if isinstance(obj, dict) and "result" in obj:
            return str(obj["result"])
    except (TypeError, ValueError):
        pass
    return inner


# --- throttle -------------------------------------------------------------------------------------------------
class Throttle:
    """Remind about each (session, card) at most once per ``every_s`` and at most ``max_times`` in all (state on
    disk, so a backend restart neither forgets nor re-floods)."""

    def __init__(self, path: Path, every_s: float = 1800.0, max_times: int = 6, clock: Callable[[], float] = time.time):
        self.path, self.every_s, self.max_times, self.clock = path, every_s, max_times, clock

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def due(self, session_id: str, task_ids: list[str]) -> list[str]:
        state, now = self._load(), self.clock()
        due = []
        for t in task_ids:
            last, count = state.get(f"{session_id}|{t}", [None, 0])
            if count < self.max_times and (last is None or now - float(last) >= self.every_s):
                due.append(t)
                state[f"{session_id}|{t}"] = [now, count + 1]
        if due:
            state = {k: v for k, v in state.items() if now - float(v[0]) < 14 * 86400}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            tmp.replace(self.path)
        return due
