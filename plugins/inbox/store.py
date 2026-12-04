"""Hermes Inbox store.

An inbox message IS a session: a ``source='desktop'`` row created ``hidden`` (so it stays out
of Recents) whose first message is Hermes's proposal (role=assistant). A sidecar SQLite file,
``<HERMES_HOME>/inbox/inbox.db``, records which sessions are inbox messages plus their metadata
(dedupe key, poster, the prompt "Do it" sends).

Lifecycle, all derived from the session row so other doors (sidebar archive, restore) agree:
  open      sidecar state 'open', session hidden, not archived  -> listed in the Inbox
  accepted  the user ran it (Do it / typed a reply): session un-hidden -> a normal chat in Recents
  archived  session archived (restorable from the archived view)
  resolved  a ``resolve`` action of the card's type ran: outcome recorded, session archived
Unread = the session's ``last_read_at`` watermark predates the message's last post.

Card types (card_types.py): each item snapshots its type's fields + actions (``actions_json``) at
post time. ``act()`` runs an action; ``outcome(key)`` reads the decision back for the poster. Rows
from before types have ``type`` NULL and behave as the built-in ``default`` type (Do it / Archive).
"""
from __future__ import annotations

import importlib.util
import hashlib
from contextlib import contextmanager
import json
import os
import sqlite3
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

MAX_OPEN = 20          # past this, the oldest READ open messages are archived
MAX_TITLE = 120
MAX_BODY = 20_000
MAX_PROMPT = 4_000
STALE_QUEUING_S = 300  # a task claim older than this had a crashed claimant; act() may retry it
# Noise breaker: a poster whose last MUTE_AFTER closed cards (within MUTE_WINDOW_S) were all archived
# with no action is refused, and one Kanban card is filed to fix that poster. David's Archive is the signal.
MUTE_AFTER = 2
# Accepted outcomes that are not a decision: the generic Do it, or a legacy accept with no action id.
GENERIC_ACCEPTS = frozenset({"", "do_it"})
MUTE_WINDOW_S = 7 * 86400
# Archive sticks: a re-post of a key whose newest card David archived (no action) inside this window is refused
# and filed as one Kanban card instead; `hermes inbox unarchive-key <key>` releases it early (bb-ce4c46ed94).
ARCHIVE_STICK_S = 14 * 86400
# Card-run posters are named "<source> · <card/chat title>": a new name per card, so the noise breaker never
# reached 3. These count as their source. "cron · <job>" is already one name per job and stays as is.
_GROUPED_SOURCES = ("kanban", "desktop", "oneshot")

_lock = threading.RLock()
_UNSET = object()  # explicit expected=None is invalid, never an unconditional fallback
_AURORA_CP_CACHE: Optional[dict[str, Any]] = None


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


def _aurora_cp() -> dict[str, Any]:
    global _AURORA_CP_CACHE
    if _AURORA_CP_CACHE is None:
        _AURORA_CP_CACHE = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "aurora_cp.py"))
    return _AURORA_CP_CACHE


def is_aurora_primary(home: Optional[Path] = None) -> bool:
    """Return True when sessions for *home* live in Aurora rather than local ``state.db``."""
    return bool(
        _aurora_cp()["is_flag_enabled"](
            home,
            ("HERMES_AURORA_PRIMARY", "HERMES_AURORA_SESSIONS"),
        )
    )


@contextmanager
def refusal_log_lock(path, *, drain=False):
    """Stable sidecar inode locks shared by every refusal writer and drainer.

    Drain ownership is nonblocking; append/publication ownership is short-lived.
    Never unlink these files: replacing a lock inode would split ownership.
    """
    import fcntl
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ('.drain.lock' if drain else '.append.lock'))
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if drain else 0))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class SettlementError(ValueError):
    """Stable machine-readable producer settlement refusal."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class PosterMuted(ValueError):
    """The poster's recent cards were all dismissed; its posts are refused until it is fixed + unmuted."""


class AgentOwnedPost(ValueError):
    """A refused Inbox post preserved for agents, never a human approval."""

    def __init__(self, reason, task=None):
        self.reason, self.task = reason, task
        super().__init__(f"refused: {reason}" + (f"; Kanban card {task} filed" if task else ""))


class AgentFixablePost(AgentOwnedPost):
    """An automated poster tried to put agent-fixable state in the Inbox (owner-only decisions)."""


class ArchivedKey(ValueError):
    """David archived the newest card with this key; a re-post is refused (it goes to Kanban instead)."""


class NoPoster(ValueError):
    """A post with no sender: nothing could mute it, so it is refused."""


class JunkPost(ValueError):
    """A test/probe/scratch post aimed at the real Inbox."""


def poster_group(poster: Optional[str]) -> Optional[str]:
    """The name the noise breaker counts: "kanban · <card title>" -> "kanban"; anything else unchanged."""
    if not poster:
        return poster
    head, sep, _ = poster.partition(" · ")
    return head if sep and head.strip().lower() in _GROUPED_SOURCES else poster


def key_poster(key: Optional[str]) -> Optional[str]:
    """Sender for a keyed post that named none: its key family (gh-actions-billing:2026-10 -> key · gh-actions-billing)."""
    fam = re.split(r"[:/]", key or "", maxsplit=1)[0].strip()[:60]
    return f"key · {fam}" if fam else None


# Test/probe/scratch cards (bb-ce4c46ed94: "TEST: approval binding", "e2e routing probe", "phase6 test A (safe to
# ignore)"...). Uppercase TEST only, so "wave-speed test" in a real title passes; "latest"/"contest" never match.
_JUNK_TITLE = re.compile(
    r"\bTEST\b|(?i:^\s*\[?test\]?\s*[:\]-]|\[probe\]|\b(?:e2e|routing|test|smoke)\s+probe\b|\bscratch\b"
    r"|\bsmoke\s*(?:test|check)|\bdo not post\b|\bnot for publication\b|\bsafe to ignore\b|\(ignore\)"
    r"|\barchive me\b|\bdelete me\b|\blive test\b|\binbox test\b)")
# Keys: an uppercase TEST/E2E/SCRATCH/PROBE/SMOKE segment (x-post:TEST3, bsky-reply:E2E-ROUTE-1), a family that
# names a probe (bsky-routing-probe:, x-reply-adapter-smoke:, keytest:) or an id starting test- (cron:test-wrapper).
# Lowercase "-tests-" inside a real key (organs-require-livingroom-tests-check) is left alone.
_JUNK_KEY = re.compile(r"(?:^|[:_./-])(?:TEST|E2E|SCRATCH|PROBE|SMOKE)(?:[:_./-]|\d|$)"
                       r"|(?i:^[^:]*(?:-probe|-smoke|keytest|selftest|tooltest|livetest)(?::|$)|:test[-_:])")


# Shared with ask_contract._TEST_HANDLE (kept identical; test_policy_layer_also_rejects_handle_markers covers both).
_TEST_HANDLE = re.compile(r"@(?:[\w.\-]*scratch|(?:[\w.\-]*[_.\-])?test\d*(?![A-Za-z]))", re.I)

_NON_INTERACTIVE_SOCIAL_SOURCES = frozenset({
    "cron",
    "kanban",
    "daemon",
    "webhook",
    "heartbeat",
    "system",
    "subagent",
    "background",
})
_SOCIAL_AUTOMATION_TITLE_RE = re.compile(
    r"^(?:bsky|bluesky|x|twitter)[-_](?:reply[-_]discovery|reply[-_]watch|daily[-_]post(?:-and-engage)?|engage|mention[-_]scan|weekly[-_]drafts)\b",
    re.I,
)
_SOCIAL_MAX_IDLE_SECONDS = 14 * 86400


def _ro_connect(path: Path, timeout: float = 5):
    """Read-only open of a live WAL db. mode=ro fails (Apple SQLite) once writers deleted -wal/-shm, so fall back
    to mode=rw + PRAGMA query_only: same data, never writes, and mode=rw never creates a missing db."""
    import sqlite3
    uri = Path(path).resolve().as_posix()
    con = None
    try:
        con = sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=timeout)
        con.execute("select 1 from sqlite_master limit 1")
        return con
    except sqlite3.OperationalError:
        if con is not None:
            con.close()
        con = sqlite3.connect(f"file:{uri}?mode=rw", uri=True, timeout=timeout)
        con.execute("PRAGMA query_only=ON")
        return con


def card_human_request(task_id: str):
    """The structured human_request of a Kanban card (dict), or None. Read-only; never raises."""
    import sqlite3
    try:
        from hermes_cli import kanban_db as kb
        path = os.environ.get("HERMES_KANBAN_DB") or str(kb.kanban_db_path())
    except Exception:
        path = os.environ.get("HERMES_KANBAN_DB") or str(Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes") / "kanban.db")
    try:
        conn = _ro_connect(Path(path), timeout=5)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute("SELECT human_request FROM tasks WHERE id=?", (task_id,)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not row or not row[0]:
        return None
    try:
        value = json.loads(row[0])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def junk_reason(title: str, key: Optional[str]) -> Optional[str]:
    """Why a post looks like a test/probe card, or None."""
    if _JUNK_TITLE.search(title or ""):
        return f"title {title[:60]!r} looks like a test/probe card"
    if key and _JUNK_KEY.search(key):
        return f"key {key[:60]!r} looks like a test/probe card"
    if _TEST_HANDLE.search(title or ""):
        return f"title {title[:60]!r} names a test/probe (scratch) account"
    return None


# Posters that report board state an agent can fix: never the Inbox, always a Kanban comment/card.
AGENT_FIXABLE_POSTERS = frozenset({"kanban-dispatcher"})
# A "Do it" that tells an agent to fix a Kanban card and unblock it is not a decision for David.
_AGENT_FIX_PROMPT = re.compile(r"kanban\s+card\b.*\bfix\b.*\bunblock", re.I | re.S)


def agent_fixable_reason(poster: Optional[str], accept_prompt: str) -> Optional[str]:
    """Why this post belongs on Kanban instead of the Inbox, or None when it may be posted."""
    if poster and poster.strip().lower() in AGENT_FIXABLE_POSTERS:
        return f"poster {poster!r} reports agent-fixable board state"
    if accept_prompt and _AGENT_FIX_PROMPT.search(accept_prompt):
        return "its 'Do it' asks an agent to fix and unblock a Kanban card"
    return None


# Self-heal (coach plugin) proposals and results: the rule "never in the Inbox while auto-approve is on" is
# enforced here, because fix cards keep the instructions they were filed with and older ones still say
# `hermes inbox post` (defect plugin-0001f0af0f). Only self-heal's manual mode re-opens the proposal gate.
SELFHEAL_POSTER = "self-heal"
SELFHEAL_TYPE = "selfheal"
SELFHEAL_RESULT_TYPE = "selfheal-result"  # legacy: results are stored in <coach>/selfheal-results/, never posted
_SELFHEAL_WHERE = ("self-heal results go to selfheal-results/<fp>.md via `self_heal.py event fixed --result`; "
                   "nothing goes to the Inbox")


def selfheal_auto_approve(home: Optional[Path] = None) -> bool:
    """Mirror of coach self_heal.auto_approve() (no cross-plugin import): env COACH_SELFHEAL_AUTO_APPROVE=0/1 wins,
    else `auto_approve` in <home>/coach/selfheal-config.json (then the root HERMES_HOME's), default on."""
    env = os.environ.get("COACH_SELFHEAL_AUTO_APPROVE", "").strip().lower()
    if env:
        return env not in ("0", "false", "off", "no")
    for root in dict.fromkeys(p for p in (home, _home()) if p):
        try:
            cfg = json.loads((Path(root) / "coach" / "selfheal-config.json").read_text())
        except Exception:
            continue
        if isinstance(cfg, dict) and "auto_approve" in cfg:
            return bool(cfg["auto_approve"])
    return True


def selfheal_reason(poster: Optional[str], type: Optional[str], home: Optional[Path] = None) -> Optional[str]:
    """Why a self-heal post is refused, or None. Results: always. Proposals/any self-heal post: unless manual mode."""
    t = (type or "").strip().lower()
    p = "-".join((poster or "").strip().lower().replace("_", " ").split())
    if t == SELFHEAL_RESULT_TYPE:
        return f"type {SELFHEAL_RESULT_TYPE!r} is retired: {_SELFHEAL_WHERE}"
    if (t == SELFHEAL_TYPE or p == SELFHEAL_POSTER) and selfheal_auto_approve(home):
        return f"self-heal auto-approves every proposal (auto_approve on), so {_SELFHEAL_WHERE}"
    return None


class TaskError(RuntimeError):
    """A ``task`` action could not queue its Kanban card (the inbox card stays open)."""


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


_AURORA_GUARD: Optional[dict[str, Any]] = None
_AURORA_TRUTHY = frozenset({"1", "true", "yes", "on"})
_AURORA_FALSY = frozenset({"0", "false", "no", "off"})
_AURORA_AFTER = "#after:"
_AURORA_DONE = frozenset({"done", "archived", "cancelled"})


def _aurora_guard() -> Optional[dict[str, Any]]:
    global _AURORA_GUARD
    if _AURORA_GUARD is None:
        cp_path = Path(__file__).resolve().parents[1] / "aurora_cp.py"
        if not cp_path.is_file():
            return None
        _AURORA_GUARD = _load_helper_vars(str(cp_path))
    return _AURORA_GUARD


def _aurora_kanban_selected() -> bool:
    """True when Aurora Kanban was explicitly enabled via env or ``<home>/aurora-cp.env`` / ``.env``."""
    explicit = (os.environ.get("HERMES_AURORA_KANBAN") or "").strip().lower()
    if explicit:
        return explicit in _AURORA_TRUTHY
    primary = (os.environ.get("HERMES_AURORA_PRIMARY") or "").strip().lower()
    if primary in _AURORA_TRUTHY:
        return True
    guard = _aurora_guard()
    if guard is None:
        return False
    pytest_blocked = guard["pytest_live_aurora_blocked"]()
    if pytest_blocked and not (os.environ.get("HERMES_HOME") or "").strip():
        return False
    home = _home()
    dirs = [home]
    if home.parent.name == "profiles":
        dirs.append(home.parent.parent)
    cp_env: dict[str, str] = {}
    dot_env: dict[str, str] = {}
    for d in reversed(dirs):
        if pytest_blocked and not guard["env_files_allowed_under_pytest"](d, filenames=(".env", "aurora-cp.env")):
            continue
        dot_env.update(guard["read_env_file_cached"](d / ".env"))
        cp_env.update(guard["read_env_file_cached"](d / "aurora-cp.env"))
    raw_kanban = (cp_env.get("HERMES_AURORA_KANBAN") or dot_env.get("HERMES_AURORA_KANBAN") or "").strip().lower()
    if raw_kanban:
        return raw_kanban in _AURORA_TRUTHY
    if primary in _AURORA_FALSY:
        return False
    raw_primary = (cp_env.get("HERMES_AURORA_PRIMARY") or dot_env.get("HERMES_AURORA_PRIMARY") or "").strip().lower()
    if raw_primary in _AURORA_TRUTHY:
        return True
    return any((cp_env.get(k) or "").strip() for k in guard["TOKEN_KEYS"])


def _aurora_client():
    """core's ``AuroraKanbanClient`` when Aurora is the card store here (``HERMES_AURORA_KANBAN``), else None.
    With Aurora on, a ``kb.create_task`` lands on a local SQLite board nobody reads: an invisible card."""
    try:
        from hermes_cli import aurora_kanban as ak
    except ImportError as exc:
        if _aurora_kanban_selected():
            raise TaskError(f"Aurora Kanban is enabled, but hermes_cli.aurora_kanban is unavailable: {exc}") from exc
        return None
    try:
        enabled = ak.is_enabled()
    except Exception as exc:
        raise TaskError(f"Aurora Kanban enablement check failed: {exc}") from exc
    if not enabled:
        return None
    try:
        return ak.AuroraKanbanClient()
    except Exception as exc:
        raise TaskError(f"Aurora Kanban client setup failed: {exc}") from exc


def _aurora_create(cli, *, title, body, assignee, board, skills, key):
    payload = {"title": title.strip(), "body": body or "", "lane": board or "default", "status": "ready",
               "priority": 0, "created_by": "inbox", "human_approved": True, "assignee": assignee,
               "required_capabilities": [], "skills": list(skills or []), "workspace_kind": "scratch",
               "owning_session_id": None, "depends_on": [], "idempotency_key": key, "metadata": {"aurora_native": True}}
    try:
        from hermes_cli.aurora_kanban_dispatch import _create_stamp
        payload["metadata"].update(_create_stamp("ready", []) or {})
    except Exception:
        pass
    try:
        res = cli.create_card(payload) or {}
    except Exception as exc:
        raise TaskError(f"Aurora card create failed: {exc}") from exc
    card = res.get("card") or {}
    if not card.get("id"):
        raise TaskError(f"Aurora card create returned no card: {res!r}")
    return res.get("created") is not False, card


def _aurora_task_creator(cli, *, title, body, assignee, board, skills, idempotency_key) -> str:
    """``kanban_task_creator`` on Aurora: create/comment through the control plane, never SQLite, and no
    SQLite fallback when it fails (the inbox card stays open and the drain retries). The CP returns the existing
    card for a repeated ``idempotency_key`` whatever its status and keys are immutable, so a refusal recurring
    after its card finished files under ``<key>#after:<finished id>`` (the legacy chain), walked from the base."""
    kw = dict(assignee=assignee, board=board, skills=skills)
    chained = bool(idempotency_key) and idempotency_key.startswith(("inbox-refused:", "inbox-junk:"))
    created, card = _aurora_create(cli, title=title, body=body, key=idempotency_key, **kw)
    if created or not chained:
        return card["id"]
    for _ in range(20):
        if card.get("status") not in _AURORA_DONE:
            # Repeats of one refusal collect on one card.
            try:
                cli.add_comment(card["id"], body, author="inbox")
            except Exception as exc:
                raise TaskError(f"Aurora comment on {card['id']} failed: {exc}") from exc
            return card["id"]
        old = card["id"]
        created, card = _aurora_create(
            cli, title=title, key=f"{idempotency_key}{_AURORA_AFTER}{old}",
            body=f"The earlier card {old} is done, yet this refusal recurred.\n\n{body}", **kw)
        if created:
            try:
                cli.add_comment(old, f"Refused again after this card was done; follow-up: {card['id']}",
                                author="inbox")
            except Exception as exc:
                raise TaskError(f"Aurora comment on {old} failed: {exc}") from exc
            return card["id"]
    raise TaskError(f"refusal {idempotency_key!r} has more than 20 finished cards in its chain")


def kanban_task_creator(*, title: str, body: str, assignee: str, board=None, skills=None,
                        idempotency_key=None) -> str:
    """Create a Kanban card through the core API (the one ``kanban_create`` uses); returns its id.
    The kanban home is shared by every profile, so a card posted on another profile's inbox lands
    on the same board; ``assignee`` names the profile that runs it. On an Aurora-enabled host the card is
    created through the control plane instead (``_aurora_task_creator``)."""
    cli = _aurora_client()
    if cli is not None:
        return _aurora_task_creator(cli, title=title, body=body, assignee=assignee, board=board, skills=skills,
                                    idempotency_key=idempotency_key)
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    if board and not kb.board_exists(board):
        raise TaskError(f"kanban board {board!r} does not exist")
    with kbc.connect_closing(board=board) as conn:
        # Repeats of one refusal collect on one card. Its successors carry "<key>#after:<done id>", so the newest
        # card in that chain is the one to use (cron-3299286b9a).
        existing = (conn.execute("SELECT id, status FROM tasks WHERE status!='archived' AND (idempotency_key=? OR "
                                 "substr(idempotency_key, 1, length(?) + 7) = ? || '#after:') "
                                 "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                                 (idempotency_key, idempotency_key, idempotency_key)).fetchone()
                    if idempotency_key and idempotency_key.startswith(("inbox-refused:", "inbox-junk:")) else None)
        if existing and existing["status"] != "done":
            kb.add_comment(conn, existing["id"], "inbox", body)
            return existing["id"]
        if existing:
            # A comment on a finished card is read by no one: the refusals kept coming after a worker closed it.
            # File a fresh card (the done one points at it) so a recurring refusal is worked again.
            fresh = kb.create_task(conn, title=title, body=f"The earlier card {existing['id']} is done, yet this "
                                   f"refusal recurred.\n\n{body}", assignee=assignee, board=board,
                                   skills=list(skills or []) or None,
                                   idempotency_key=f"{idempotency_key}#after:{existing['id']}", created_by="inbox")
            kb.add_comment(conn, existing["id"], "inbox", f"Refused again after this card was done; follow-up: {fresh}")
            return fresh
        return kb.create_task(conn, title=title, body=body, assignee=assignee, board=board,
                              skills=list(skills or []) or None, idempotency_key=idempotency_key,
                              created_by="inbox")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  session_id    TEXT PRIMARY KEY,
  key           TEXT,
  title         TEXT NOT NULL,
  poster        TEXT,
  accept_prompt TEXT NOT NULL,
  created_at    REAL NOT NULL,
  updated_at    REAL NOT NULL,
  state         TEXT NOT NULL DEFAULT 'open'
);
CREATE INDEX IF NOT EXISTS items_key ON items(key);
CREATE TABLE IF NOT EXISTS unmutes (
  poster     TEXT PRIMARY KEY,
  unmuted_at REAL NOT NULL,
  fix_commit TEXT
);
CREATE TABLE IF NOT EXISTS junk_mutes (
  family TEXT NOT NULL,
  key_prefix TEXT NOT NULL,
  muted_at REAL NOT NULL,
  session_id TEXT NOT NULL,
  PRIMARY KEY(family, key_prefix)
);
CREATE TABLE IF NOT EXISTS key_releases (
  key         TEXT PRIMARY KEY,
  released_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS handled_archives (
  session_id TEXT PRIMARY KEY,
  key TEXT NOT NULL,
  poster TEXT NOT NULL,
  outcome TEXT NOT NULL CHECK(outcome='vetoed'),
  handled_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS discussions (
  target_key          TEXT PRIMARY KEY,
  session_id          TEXT NOT NULL,
  title               TEXT,
  created_at          REAL NOT NULL,
  updated_at          REAL NOT NULL,
  pending_action_json TEXT
);
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""
DISCUSS_SEED_PREFIX = "<!-- hermes-inbox-discuss-seed -->"
MAX_DISCUSS_KEY = 240
# Added with card types; ALTERed into older sidecars on open (idempotent).
_COLUMNS = (("type", "TEXT"), ("fields_json", "TEXT"), ("actions_json", "TEXT"), ("outcome", "TEXT"),
            ("outcome_value", "TEXT"), ("resolved_at", "REAL"), ("resolved_by", "TEXT"), ("outcome_task", "TEXT"),
            ("cwd_explicit", "INTEGER"), ("ask_json", "TEXT"),
            # The chat that posted the card (tool call session or the terminal's HERMES_SESSION_ID). Consumers
            # use it to know which chat owns a reply-draft card. NULL = cron/no chat/legacy.
            ("origin_session", "TEXT"),  # NULL = legacy/unknown
            ("riff_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_riff_prompt", "TEXT"),
            ("last_riff_at", "REAL"),
            ("pending_riff", "INTEGER NOT NULL DEFAULT 0"))
# Not "types.py": a sibling named like the stdlib module shadows it whenever this dir is on sys.path.
_TYPES = Path(__file__).resolve().parent / "card_types.py"


_ROUTING = Path(__file__).resolve().parent / "routing.py"


def _new_session_id() -> str:
    try:
        from hermes_state_ids import new_session_id
        return new_session_id()
    except ImportError:
        from datetime import datetime
        import uuid
        return f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def routing_module():
    """routing.py loaded by path, like card_types.py."""
    key = f"_hermes_inbox_routing_{int(_ROUTING.stat().st_mtime_ns)}"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, _ROUTING)
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
    return mod


def types_module():
    """card_types.py loaded by path (this module itself is loaded without a package)."""
    key = f"_hermes_inbox_card_types_{int(_TYPES.stat().st_mtime_ns)}"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, _TYPES)
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
    return mod


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


_PROFILE_NAME = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")


def profile_homes(root: Path) -> list[tuple[str, Path]]:
    """('default', root) plus every named profile under ``root/profiles`` that has an inbox, so a
    gateway's one dashboard can list messages its profiles posted (Desktop reads root only)."""
    root = Path(root)
    out = [("default", root)]
    pdir = root / "profiles"
    if pdir.is_dir():
        for p in sorted(pdir.iterdir()):
            if p.is_dir() and _PROFILE_NAME.match(p.name) and (p / "inbox" / "inbox.db").exists():
                out.append((p.name, p))
    return out


def profile_home(root: Path, profile: Optional[str]) -> Path:
    if not profile or profile == "default":
        return Path(root)
    if not _PROFILE_NAME.match(profile):
        raise ValueError(f"bad profile name {profile!r}")
    return Path(root) / "profiles" / profile


def policy_module():
    path = Path(__file__).with_name("ask_contract.py")
    key = f"_hermes_inbox_policy_{path.stat().st_mtime_ns}"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, path)
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
    return mod


# Aurora-primary rows are dicts from the control plane; the revision token hashes only these stored
# fields (the API adds derived ones such as is_active that change with the clock).
_AURORA_SESSION_KEYS = ("id", "title", "archived", "hidden", "pinned", "last_read_at", "ended_at", "cwd")
_AURORA_MESSAGE_KEYS = ("id", "role", "content", "active")


def _aurora(db) -> bool:
    """True when *db* is an Aurora-primary SessionDB: no local sessions/messages tables exist, so
    every session read/write must use the SessionDB API instead of raw SQL on state.db."""
    if db is None:
        return False
    if getattr(db, "_aurora_primary", False) is True:
        return True
    store = getattr(db, "_store", None)
    if store is not None and type(store).__name__.startswith("Aurora"):
        return True
    target = getattr(db, "_target", None)
    if store is not None and target is not None and getattr(db, "db_path", None) is None:
        try:
            from persistence_assembly import store_location

            return store_location(target) is None
        except Exception:
            pass
    return False


def _state_db_path(db) -> Optional[Path]:
    """Return the filesystem path of *db*'s SQLite state.db when SQLite-backed, else None."""
    db_path = getattr(db, "db_path", None)
    if db_path:
        return Path(db_path)
    if _aurora(db):
        return None
    target = getattr(db, "_target", None)
    if target is not None:
        try:
            from persistence_assembly import store_location

            loc = store_location(target)
            if loc is not None:
                return Path(loc)
        except Exception:
            pass
        profile_dir = getattr(target, "profile_dir", None)
        if profile_dir is not None:
            return Path(profile_dir) / "state.db"
        if isinstance(target, (str, Path)):
            p = Path(target)
            return p if p.suffix == ".db" else (p / "state.db")
    return None


def _sqlite_holder(db):
    """Return upstream v2 SQLiteStore ``holder`` when *db* wraps a local Persistence store, else None."""
    store = getattr(db, "_store", None)
    bound_fn = getattr(store, "_bound_store", None)
    if not callable(bound_fn):
        return None
    try:
        holder_attr = getattr(bound_fn(), "holder", None)
        return holder_attr() if callable(holder_attr) else holder_attr
    except Exception:
        return None


def _uses_store_api(db) -> bool:
    """True when *db* is Aurora-primary OR upstream's PersistenceStore-backed SessionDB shim."""
    if _aurora(db):
        return True
    return bool(
        db is not None
        and getattr(db, "_store", None) is not None
        and callable(getattr(db, "_enter", None))
        and callable(getattr(db, "_leave", None))
    )


def _call_sessions_repo(db, method: str, *args, **kwargs):
    db._enter()
    try:
        return getattr(db._store.sessions, method)(*args, **kwargs)
    finally:
        db._leave()


def _set_session_hidden(db, sid: str, hidden: bool) -> Any:
    if hasattr(db, "set_session_hidden"):
        return db.set_session_hidden(sid, hidden)
    return _call_sessions_repo(db, "set_hidden", sid, hidden)


def _set_session_read(db, sid: str, read: bool = True) -> Any:
    if hasattr(db, "set_session_read"):
        return db.set_session_read(sid, read)
    return _call_sessions_repo(db, "set_read", sid, read)


def _set_session_archived(db, sid: str, archived: bool) -> Any:
    if hasattr(db, "set_session_archived"):
        return db.set_session_archived(sid, archived)
    return _call_sessions_repo(db, "set_archived", sid, archived)


def _update_session_cwd(db, sid: str, cwd: str) -> Any:
    if hasattr(db, "update_session_cwd"):
        return db.update_session_cwd(sid, cwd)
    return _call_sessions_repo(db, "update_cwd", sid, cwd)


class ActiveTurn(RuntimeError):
    """An agent turn is running in the session: the Inbox must not append to its transcript."""


def _aurora_refuse_active_turn(db, sid: str, session: Optional[dict] = None) -> None:
    """Aurora counterpart of core's reject_active_turn_lease write guard (control-plane turn state)."""
    session = session if session is not None else db.get_session(sid)
    state = (session or {}).get("active_turn_state") or "idle"
    if state != "idle":
        raise ActiveTurn(f"session {sid} has an active turn lease ({state}); not appending")


def _refuse_active_turn(conn, db, sid: str, session: Optional[dict] = None) -> None:
    """Reject appending while an active turn lease (or upstream SQLite write guard) protects *sid*."""
    if _aurora(db):
        _aurora_refuse_active_turn(db, sid, session)
        return
    if hasattr(db, "_check_transcript_write_guards"):
        db._check_transcript_write_guards(conn, sid, None, reject_active_turn_lease=True)
        return
    holder = _sqlite_holder(db)
    if holder is not None:
        try:
            from persistence.sqlite.conversation._store.messages import _check_transcript_write_guards

            _check_transcript_write_guards(holder, conn, sid, None, reject_active_turn_lease=True)
            return
        except ImportError:
            pass
    try:
        row = conn.execute(
            "SELECT holder, expires_at FROM session_turn_leases WHERE conversation_id = ? AND expires_at > ?",
            (sid, time.time()),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is not None:
        raise ActiveTurn(f"session {sid} has an active turn lease; not appending")


def _aurora_move_cwd(db, sid: str, seen: dict, target: str, include_archived: bool) -> int:
    """backfill_social's conditional cwd move without SQL: re-read and compare, then write."""
    now = db.get_session(sid) or {}
    if (now.get("ended_at") != seen.get("ended_at") or now.get("cwd") != seen.get("cwd")
            or (now.get("archived") and not include_archived)):
        return 0
    return 1 if _update_session_cwd(db, sid, target) else 0


def _txn_writer(db, conn, *, read_sessions: bool = False):
    """*db* with every write (and optionally session reads) bound to the caller's open transaction
    *conn*, so core's encoding, counters and guards run inside the Inbox's ``_atomic`` block.

    An instance of a subclass of ``type(db)``, not a plain proxy: core's mixin overrides call
    ``super().append_message(...)``, which needs a real instance. Instance state is delegated to *db*."""
    def get_session(self, sid):
        r = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return dict(r) if r else None

    ns = {"__init__": lambda self: None, "__del__": lambda self: None,  # db owns close(), never the view
          "__getattr__": lambda self, name: getattr(db, name),
          "_execute_write": lambda self, fn, **kwargs: fn(conn)}
    if read_sessions:
        ns["get_session"] = get_session
    return type("_InboxTxnWriter", (type(db),), ns)()


class Inbox:
    """``db_factory`` returns a SessionDB (injectable for tests); ``home`` holds the sidecar."""

    def __init__(self, home: Optional[Path] = None, db_factory: Optional[Callable[[], Any]] = None,
                 clock: Callable[[], float] = time.time, types: Any = None,
                 task_creator: Optional[Callable[..., str]] = None,
                 read_factory: Optional[Callable[[], Any]] = None):
        self.home = Path(home) if home else _home()
        self.path = self.home / "inbox" / "inbox.db"
        self._db_factory = db_factory
        self._read_factory = read_factory
        self.clock = clock
        self._types = types
        self._task_creator = task_creator

    @property
    def types(self):
        """The card-type Registry for this home (injectable for tests)."""
        if self._types is None:
            self._types = types_module().Registry(self.home)
        return self._types

    @classmethod
    def for_home(cls, home: Path, **kw) -> "Inbox":
        """An inbox bound to *home*'s own sidecar AND state.db (another profile's home)."""
        home = Path(home)

        def factory():
            from hermes_state import SessionDB
            return SessionDB(db_path=home / "state.db")

        def reader():
            from hermes_state import SessionDB
            return SessionDB(db_path=home / "state.db", read_only=True)
        kw.setdefault("read_factory", reader)
        return cls(home=home, db_factory=factory, **kw)

    # ── plumbing ────────────────────────────────────────────────────────────
    def _side(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        have = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
        for col, decl in _COLUMNS:
            if col not in have:
                try:
                    conn.execute(f"ALTER TABLE items ADD COLUMN {col} {decl}")
                except sqlite3.OperationalError as exc:  # a concurrent opener added it first
                    if "duplicate column" not in str(exc):
                        raise
        if "fix_commit" not in {r[1] for r in conn.execute("PRAGMA table_info(unmutes)")}:
            try:
                conn.execute("ALTER TABLE unmutes ADD COLUMN fix_commit TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):
                    raise
        if "pending_action_json" not in {r[1] for r in conn.execute("PRAGMA table_info(discussions)")}:
            try:
                conn.execute("ALTER TABLE discussions ADD COLUMN pending_action_json TEXT")
            except sqlite3.OperationalError as exc:
                if "duplicate column" not in str(exc):
                    raise
        return conn

    def _sessions(self):
        if self._db_factory:
            return self._db_factory()
        from hermes_state import SessionDB
        return SessionDB()

    def _reader(self):
        """state.db for list(), which Desktop polls once per profile: read-only, because a writable SessionDB()
        runs schema init plus a system-wide open-file scan (core/backend-writable-open-guard.md). An injected
        db_factory without a read_factory (tests, custom stores) is used as given."""
        if self._read_factory is not None:
            return self._read_factory()
        if self._db_factory is not None:
            return self._db_factory()
        from hermes_state import SessionDB
        return SessionDB(read_only=True)

    @staticmethod
    def _close(db) -> None:
        if not getattr(db, "_inbox_keep_open", False):
            try:
                db.close()
            except Exception:
                pass

    def exists(self) -> bool:
        return self.path.exists()

    # ── social routing backfill ─────────────────────────────────────────────
    def backfill_social(self, *, apply: bool = False, include_archived: bool = False) -> list[dict[str, Any]]:
        """Move clearly-social cards sitting in the generic fallback cwd (the home dir, or none) into
        this host's `pr` project folder, only with recorded non-explicit cwd provenance and an
        authoritative session ``ended_at``. Legacy unknown provenance and unended/missing sessions
        fail closed regardless of age or message count. Explicit home is a choice too. Other
        directories and archived cards (unless asked) stay put. Dry run unless ``apply``."""
        rt = routing_module()
        target = rt.project_path(self.home)
        out: list[dict[str, Any]] = []
        if not target or not self.exists():
            return out
        side, db = self._side(), self._sessions()
        try:
            rows = side.execute("SELECT session_id, key, title, poster, type, cwd_explicit FROM items").fetchall()
            for r in rows:
                if not rt.is_social(key=r["key"], type=r["type"], title=r["title"] or "", poster=r["poster"]):
                    continue
                s = db.get_session(r["session_id"]) or {}
                cwd = s.get("cwd") or ""
                rec = {"session_id": r["session_id"], "key": r["key"], "from": cwd, "to": target}
                if rt.within(cwd, target):
                    rec["action"] = "already"
                elif s.get("archived") and not include_archived:
                    rec["action"] = "skip:archived"
                elif r["cwd_explicit"] is None:
                    rec["action"] = "skip:unknown-cwd-provenance"
                elif r["cwd_explicit"] != 0:
                    rec["action"] = "skip:explicit-cwd"
                elif cwd and os.path.normpath(cwd) != os.path.normpath(str(Path.home())):
                    rec["action"] = "skip:explicit-cwd"
                elif s.get("ended_at") is None:
                    rec["action"] = "skip:active"
                else:
                    rec["action"] = "moved" if apply else "would-move"
                    if apply:
                        # Recheck lifecycle + cwd in the write transaction: a concurrent resume
                        # or cwd change must not be overwritten after the eligibility read.
                        if _aurora(db):
                            changed = _aurora_move_cwd(db, r["session_id"], s, target, include_archived)
                        else:
                            def _upd(c, sid=r["session_id"], ended_at=s["ended_at"], cur_cwd=s.get("cwd")):
                                return c.execute(
                                    "UPDATE sessions SET cwd=? WHERE id=? AND ended_at=? AND cwd IS ? "
                                    "AND (? OR COALESCE(archived, 0)=0)",
                                    (target, sid, ended_at, cur_cwd, include_archived),
                                ).rowcount
                            if hasattr(db, "_execute_write"):
                                changed = db._execute_write(_upd)
                            else:
                                db._enter()
                                try:
                                    holder = _sqlite_holder(db)
                                    changed = (holder._execute_write(_upd) if holder is not None
                                               else _aurora_move_cwd(db, r["session_id"], s, target, include_archived))
                                finally:
                                    db._leave()
                        if not changed:
                            rec["action"] = "skip:changed"
                out.append(rec)
            return out
        finally:
            side.close()
            self._close(db)

    # ── posting ─────────────────────────────────────────────────────────────
    def post(self, title: str, body: str, accept_prompt: str = "", *, key: Optional[str] = None,
             poster: Optional[str] = None, cwd: Optional[str] = None,
             model: Optional[str] = None, prompt_label: Optional[str] = None,
             type: Optional[str] = None, fields: Optional[dict] = None,
             inherited_cwd: Optional[str] = None, if_absent: bool = False,
             expected: Any = _UNSET, ask: Optional[dict] = None,
             origin_session: Optional[str] = None, missing_provenance: bool = False) -> dict[str, Any]:
        """``origin_session`` is the posting chat (default: the per-command ``HERMES_SESSION_ID`` a terminal
        command inherits); a refresh keeps the first one.
        ``cwd`` is an explicit caller choice and always wins; ``inherited_cwd`` is the posting
        session's own cwd, which social cards replace with this host's `pr` project folder.
        New cards persist cwd_explicit (including explicit home); reposts retain original provenance."""
        policy = policy_module()
        if policy.test_isolation(self.home):
            raise AgentOwnedPost("test_isolation")
        ct = types_module()
        title = " ".join(str(title or "").split())[:MAX_TITLE]
        prompt_label = " ".join(str(prompt_label or "").split())[:200] or None
        body = str(body or "").strip()[:MAX_BODY]
        accept_prompt = str(accept_prompt or "").strip()[:MAX_PROMPT]
        key = (str(key).strip() or None) if key else None
        poster = (" ".join(str(poster).split())[:80] or None) if poster else None
        if not title:
            raise ValueError("title is required")
        junk = junk_reason(title, key) or self._test_env_reason()
        if junk:
            raise JunkPost(f"refused: {junk}. Tests and probes never post to the real Inbox: use a temp "
                           f"HERMES_HOME (or check the card with the module's tests).")
        # Entry-point provenance must not bypass test/junk guards or normalization.
        if missing_provenance:
            self._refuse("poster_unknown", title, body, accept_prompt, poster, key)
        named = poster  # what the caller called itself: project routing keys on this, never a derived name
        poster = policy.effective_poster(self.home, poster or key_poster(key))
        sh = selfheal_reason(poster, type, self.home)
        why = sh or agent_fixable_reason(poster, accept_prompt)
        if why:
            self._refuse(why, title, body, accept_prompt, poster, key, AgentFixablePost)
        tdef = self.types.get(type or "default")
        fvals = ct.check_fields(tdef, fields)
        if not accept_prompt and ct.needs_accept_prompt(tdef):
            raise ValueError("accept_prompt is required (the instruction 'Do it' sends)")
        snap = ct.snapshot(tdef)
        from_hr = False
        task_id = os.environ.get("HERMES_KANBAN_TASK") or os.environ.get("HERMES_KANBAN_WORKER_TASK")
        if policy.family(poster) == "kanban" and task_id:
            # A blocked card's human_request IS the owner ask: no second hand-written copy to forget.
            hr_ask = policy.ask_from_human_request(card_human_request(task_id))
            if hr_ask and (not ask or ask == hr_ask):
                ask, from_hr = hr_ask, True
        refusal = policy.reason(home=self.home, poster=poster, ask=ask, actions=snap["actions"],
                                type_name=snap["name"], title=title, body=body, key=key, from_human_request=from_hr)
        if refusal:
            self._refuse(refusal, title, body, accept_prompt, poster, key, type_name=snap["name"])
        tname, fjson, ajson = snap["name"], json.dumps(fvals), json.dumps(snap)
        legacy = ct.is_builtin_default(snap)  # by content: a look-alike type can't borrow the legacy text
        # A type with resolve actions is a decision card: after the user acted on it, a re-post is a
        # new card with buttons, never a follow-up note in the old chat.
        decision = any(x["kind"] in ("resolve", "task") for x in snap["actions"])
        now = self.clock()
        origin = str(origin_session or os.environ.get("HERMES_SESSION_ID") or "").strip()[:200] or None
        if if_absent or expected is not _UNSET:
            if not key or (if_absent and expected is not _UNSET):
                raise ValueError("conditional post needs a key and exactly one condition")
            if expected is not _UNSET and (not isinstance(expected, dict) or
                    expected.get("key") != key or not expected.get("revision") or
                    not expected.get("session_id")):
                raise ValueError("expected must be an outcome snapshot with key, session_id and revision")
            return self._conditional_post(
                title=title, body=body, accept_prompt=accept_prompt, key=key, poster=poster, named=named,
                cwd=cwd, inherited_cwd=inherited_cwd, model=model, prompt_label=prompt_label,
                snap=snap, fvals=fvals, legacy=legacy, now=now,
                if_absent=if_absent, expected=expected, ask=ask, origin=origin)
        with _lock:
            side = None
            db = None
            try:
                side = self._side()
                db = self._sessions()
                self._check_junk_mute(side, poster, key, title, body)
                existing = self._open_by_key(side, db, key) if key else None
                if existing:
                    sid = existing
                    text = (_update_text(body, accept_prompt, now, prompt_label) if legacy
                            else _typed_update_text(body, snap, fvals, now, sid))
                    db.append_message(sid, "assistant", text)
                    side.execute("UPDATE items SET title=?, poster=COALESCE(?, poster), accept_prompt=?, "
                                 "updated_at=?, type=?, fields_json=?, actions_json=?, ask_json=?, "
                                 "origin_session=COALESCE(origin_session, ?) WHERE session_id=?",
                                 (title, poster, accept_prompt, now, tname, fjson, ajson,
                                  json.dumps(ask) if ask else None, origin, sid))
                    side.commit()
                    _set_title(db, sid, title)
                    _set_session_read(db, sid, False)
                    return {"session_id": sid, "updated": True}
                talking = self._accepted_by_key(side, db, key) if key and not decision else None
                if talking:  # the user replied to this card: the follow-up joins that conversation
                    db.append_message(talking, "assistant", _update_text(body, accept_prompt, now, prompt_label)
                                      if legacy else _typed_update_text(body, snap, fvals, now, talking))
                    side.execute("UPDATE items SET updated_at=? WHERE session_id=?", (now, talking))
                    side.commit()
                    _set_session_read(db, talking, False)
                    return {"session_id": talking, "updated": True, "conversation": True}
                archived_at = self._archived_key(side, db, key, now) if key else None
                if archived_at is not None:
                    self._file_card(
                        f"Inbox refused a re-post of an archived card: {key}",
                        (f"David archived the Hermes Inbox card with key `{key}` (poster `{poster}`) "
                         f"{(now - archived_at) / 3600:.0f} h ago with no action, and it was posted again. The "
                         f"inbox now refuses that key for {ARCHIVE_STICK_S // 86400} days. Find the poster and "
                         f"change it: what an agent can fix goes to a Kanban card, routine status goes nowhere, "
                         f"only a decision David alone can make goes to the Inbox, once. If this really is a new "
                         f"decision, run `hermes inbox unarchive-key '{key}'` on this gateway and re-post.\n\n"
                         f"Refused post:\n\n**{title}**\n\n{body[:3000]}"),
                        f"inbox-archived-key:{key}")
                    raise ArchivedKey(
                        f"refused: David archived the card with key {key!r} without acting on it; it stays "
                        f"archived for {ARCHIVE_STICK_S // 86400} days. Route this to Kanban (a card was filed: "
                        f"inbox-archived-key:{key}); if it is truly a new decision, `hermes inbox unarchive-key "
                        f"{key!r}` first.")
                self._check_mute(side, db, poster, named, title, body, now)
                sid = _new_session_id()
                rt = routing_module()
                cwd_explicit = int(cwd is not None)
                cwd = rt.route_cwd(self.home, explicit=cwd, inherited=inherited_cwd, social=rt.is_social(
                    key=key, type=type, title=title, body=body, poster=named), poster=named)
                db.create_session(sid, "desktop", model=model, cwd=cwd or str(Path.home()))
                _set_session_hidden(db, sid, True)
                text = (_post_text(title, body, accept_prompt, poster, prompt_label) if legacy
                        else _typed_post_text(title, body, poster, snap, fvals, sid))
                db.append_message(sid, "assistant", text)
                _set_title(db, sid, title)
                _set_session_read(db, sid, False)
                side.execute("INSERT INTO items(session_id,key,title,poster,accept_prompt,created_at,updated_at,state,"
                             "type,fields_json,actions_json,cwd_explicit,ask_json,origin_session) "
                             "VALUES (?,?,?,?,?,?,?, 'open',?,?,?,?,?,?)",
                             (sid, key, title, poster, accept_prompt, now, now, tname, fjson, ajson, cwd_explicit,
                              json.dumps(ask) if ask else None, origin))
                side.commit()
                self._enforce_cap(side, db)
                return {"session_id": sid, "updated": False}
            finally:
                if side is not None:
                    side.close()
                if db is not None:
                    self._close(db)

    def _refuse(self, reason, title, body, prompt, poster, key, error_class=AgentOwnedPost, type_name=None):
        pol = policy_module()
        family = pol.family(poster)
        event = {"at": self.clock(), "family": family, "poster": poster, "key": key,
                 "title": title, "body": body, "accept_prompt": prompt, "reason": reason}
        if reason in ("ask_missing", "ask_invalid"):
            reason = f"{reason}: {pol.RETRY_SHAPE}"
        elif reason == "ask_self_attested":
            reason = f"{reason}: {pol.SELF_ATTESTED_MSG}"
        elif reason == "poster_missing_keyed":
            reason = f"{reason}: {pol.missing_poster_hint(self.home, type_name)}"
        declared = pol.declared_label(poster)
        if declared:
            reason += (f"\n\nThe poster declared itself `{declared}` but this post came from a {family} run, so the "
                       f"`{family}` rules applied (effective poster `{poster}`).")
        task = None
        try:
            task = (self._task_creator or kanban_task_creator)(
                title=f"Inbox refused: {title}"[:120],
                body=f"Reason: {reason}\n\n{title}\n\n{body}\n\nRequested instruction: {prompt}",
                assignee="default", idempotency_key=f"inbox-refused:{family}:{key or title}")
            event["task"] = task
        except Exception as exc:
            event["routing_error"] = f"{type(exc).__name__}: {exc}"
        path = self.home / "inbox" / "refusals.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(event, ensure_ascii=True) + "\n").encode()
        with refusal_log_lock(path):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                pending = memoryview(data)
                while pending:
                    written = os.write(fd, pending)
                    if written <= 0:
                        raise OSError("refusal append made no progress")
                    pending = pending[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
        if "routing_error" in event:
            reason += f"; kanban routing failed: {event['routing_error']} (saved to {path})"
        raise error_class(reason, task)

    @contextmanager
    def _atomic(self):
        """Lock BOTH SQLite writers before reading either store (including core-only writers).

        ATTACH precedes BEGIN IMMEDIATE: this reserves both databases, not a second-read
        approximation or a process-local lock. WAL gives concurrency atomicity and exception
        rollback, but SQLite does NOT promise cross-file power-loss atomicity in WAL mode.
        Keep SessionDB open for its schema setup and WAL generation guard.

        Aurora-primary (``HERMES_AURORA_PRIMARY``; the SessionDB reports ``_aurora_primary``):
        there is no local sessions/messages table, so ``main`` is an empty in-memory database
        and only inbox.db is attached and reserved. Sessions and messages go through the
        SessionDB API (HTTP to the control plane), which no SQLite transaction can span:
        - BEGIN IMMEDIATE on inbox.db still serializes every Inbox read-check-write on this
          home (conditional post, settle, outcome) across processes, so two Inbox writers can
          never both pass the same revision check. Writers outside the Inbox (Desktop
          archive/unhide, a user turn) are not fenced: the revision check is read-then-write.
        - Control-plane writes happen inside the block and the sidecar commits last. A
          failure rolls the sidecar back; at worst a created session is left hidden with no
          item (never listed), or an appended Update is repeated by the retry.
        See README "Aurora-primary homes".
        """
        with _lock:
            side = self._side()
            side.close()
            db = self._sessions()
            conn = None
            entered = False
            holder = None
            orig_exec = None
            try:
                db_path = None if _aurora(db) else _state_db_path(db)
                conn = sqlite3.connect(":memory:" if db_path is None else str(db_path),
                                       timeout=30, isolation_level=None)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("ATTACH DATABASE ? AS inbox", (str(self.path),))
                conn.execute("BEGIN IMMEDIATE")
                if db_path is not None and _uses_store_api(db) and callable(getattr(db, "_enter", None)):
                    db._enter()
                    entered = True
                    holder = _sqlite_holder(db)
                    if holder is not None and hasattr(holder, "_execute_write"):
                        orig_exec = holder._execute_write
                        holder._execute_write = lambda fn, **kwargs: fn(conn)
                yield conn, db
                conn.commit()
            except BaseException:
                if conn is not None:
                    conn.rollback()
                raise
            finally:
                if holder is not None and orig_exec is not None:
                    holder._execute_write = orig_exec
                if entered:
                    db._leave()
                if conn is not None:
                    conn.close()
                self._close(db)

    @staticmethod
    def _session_row(conn, db, sid) -> Optional[dict[str, Any]]:
        """The session row inside an ``_atomic`` block: the attached state.db, or the SessionDB API
        when Aurora is primary (no local sessions table)."""
        if _aurora(db):
            return db.get_session(sid)
        row = conn.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return dict(row) if row else None

    @classmethod
    def _snapshot(cls, conn, key, db=None):
        row = conn.execute("SELECT * FROM inbox.items WHERE key=? ORDER BY updated_at DESC, "
                           "created_at DESC, rowid DESC LIMIT 1", (key,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        if _aurora(db):
            raw = db.get_session(item["session_id"])
            # Hash only stored fields: API rows also carry derived, clock-dependent ones (is_active).
            session = {k: raw.get(k) for k in _AURORA_SESSION_KEYS} if raw else None
            messages = [{k: m.get(k) for k in _AURORA_MESSAGE_KEYS}
                        for m in (db.get_messages(item["session_id"]) if raw else [])]
        else:
            session = cls._session_row(conn, db, item["session_id"])
            messages = [dict(r) for r in conn.execute(
                "SELECT * FROM messages WHERE session_id=? ORDER BY id", (item["session_id"],))]
        # Full content, not merely a count/timestamp: edits and deletes also invalidate the token.
        revision = hashlib.sha256(json.dumps([item, session, messages], sort_keys=True,
                                             default=repr).encode()).hexdigest()
        state, outcome = item["state"], item.get("outcome")
        if state == "queuing":
            state, outcome = "open", None
        elif state in ("open", "accepted"):
            if not session or session.get("archived"):
                state, outcome = "archived", outcome or "archived"
            elif state == "open" and not session.get("hidden"):
                state = "accepted"
        elif state == "archived":
            outcome = outcome or "archived"
        return {"key": item["key"], "session_id": item["session_id"], "state": state,
                "outcome": outcome, "value": None if item["state"] == "queuing" else item.get("outcome_value"),
                "fields": item_fields(item), "at": (item["updated_at"] if item["state"] == "queuing" else
                                                     item.get("resolved_at") or item["updated_at"]),
                "type": item.get("type") or "default", "title": item["title"],
                "task": None if item["state"] == "queuing" else item.get("outcome_task"), "revision": revision,
            "ask": item.get("ask_json"),
                "item_state": item["state"], "updated_at": item["updated_at"],
                "resolved_by": item.get("resolved_by"), "resolved_at": item.get("resolved_at"),
                "message_count": len(messages),
                "last_message_id": messages[-1]["id"] if messages else None}

    def _conditional_post(self, *, title, body, accept_prompt, key, poster, cwd, named=None,
                          inherited_cwd, model, prompt_label, snap, fvals, legacy, now,
                          if_absent, expected, ask, origin=None):
        with self._atomic() as (conn, db):
            self._check_junk_mute(conn, poster, key, title, body)
            current = self._snapshot(conn, key, db)
            conflict = (current is not None) if if_absent else (
                current is None or current["state"] != "open" or current["item_state"] != "open" or
                any(current[k] != expected[k] for k in ("key", "session_id", "revision")))
            if conflict:
                return {"applied": False, "reason": "exists" if if_absent else "changed",
                        "snapshot": current}
            if _uses_store_api(db):
                return self._conditional_apply_aurora(
                    conn, db, current, title=title, body=body, accept_prompt=accept_prompt, key=key,
                    poster=poster, named=named, cwd=cwd, inherited_cwd=inherited_cwd, model=model,
                    prompt_label=prompt_label, snap=snap, fvals=fvals, legacy=legacy, now=now, ask=ask,
                    origin=origin)
            # Reuse core message encoding/counters/guards on THIS transaction, never a nested
            # SessionDB commit. All helper calls receive conn explicitly.
            writer: Any = _txn_writer(db, conn, read_sessions=True)
            if current is None:
                self._check_mute(conn, writer, poster, named, title, body, now)
                sid = _new_session_id()
                rt = routing_module()
                routed = rt.route_cwd(self.home, explicit=cwd, inherited=inherited_cwd,
                                      social=rt.is_social(key=key, type=snap["name"], title=title,
                                                          body=body, poster=named),
                                      poster=named)
                type(db)._insert_session_row(writer, sid, "desktop", model=model,
                                             cwd=routed or str(Path.home()))
                conn.execute("UPDATE sessions SET hidden=1 WHERE id=?", (sid,))
                conn.execute("INSERT INTO inbox.items(session_id,key,title,poster,accept_prompt,"
                             "created_at,updated_at,state,type,fields_json,actions_json,cwd_explicit,ask_json,"
                             "origin_session) VALUES (?,?,?,?,?,?,?,'open',?,?,?,?,?,?)",
                             (sid, key, title, poster, accept_prompt, now, now, snap["name"],
                              json.dumps(fvals), json.dumps(snap), int(cwd is not None),
                              json.dumps(ask) if ask else None, origin))
                text = (_post_text(title, body, accept_prompt, poster, prompt_label) if legacy else
                        _typed_post_text(title, body, poster, snap, fvals, sid))
            else:
                sid = current["session_id"]
                conn.execute("UPDATE inbox.items SET title=?,poster=COALESCE(?,poster),accept_prompt=?,"
                             "updated_at=?,type=?,fields_json=?,actions_json=?,ask_json=?,"
                             "origin_session=COALESCE(origin_session,?) WHERE session_id=?",
                             (title, poster, accept_prompt, now, snap["name"], json.dumps(fvals),
                              json.dumps(snap), json.dumps(ask) if ask else None, origin, sid))
                text = (_update_text(body, accept_prompt, now, prompt_label) if legacy else
                        _typed_update_text(body, snap, fvals, now, sid))
            db._check_transcript_write_guards(conn, sid, None, reject_active_turn_lease=True)
            type(db).append_message(writer, sid, "assistant", text)
            # Match the legacy title collision fallback without reading outside the transaction.
            for n in range(1, 50):
                candidate = title if n == 1 else f"{title} ({n})"
                if not conn.execute("SELECT 1 FROM sessions WHERE title=? AND id<>?",
                                    (candidate, sid)).fetchone():
                    conn.execute("UPDATE sessions SET title=?,title_source='user' WHERE id=?",
                                 (candidate, sid))
                    break
            conn.execute("UPDATE sessions SET last_read_at=0 WHERE id=?", (sid,))
            if current is None:
                items = self._open_items(conn, writer)
                extra = max(0, len(items) - MAX_OPEN)
                read = sorted((i for i in items if not i["unread"]), key=lambda i: i["updated_at"])
                for item in read[:extra]:
                    conn.execute("UPDATE sessions SET archived=1 WHERE id=?", (item["session_id"],))
                    conn.execute("UPDATE inbox.items SET state='archived',outcome=COALESCE(outcome,'archived') "
                                 "WHERE session_id=?", (item["session_id"],))
            return {"applied": True, "session_id": sid, "updated": current is not None,
                    "snapshot": self._snapshot(conn, key, db)}

    def _conditional_apply_aurora(self, conn, db, current, *, title, body, accept_prompt, key, poster,
                                  named, cwd, inherited_cwd, model, prompt_label, snap, fvals, legacy,
                                  now, ask, origin):
        """The write half of a conditional post on an Aurora-primary home (see ``_atomic``):
        session/message writes through the SessionDB API, the sidecar row in ``conn`` (committed last)."""
        if current is None:
            self._check_mute(conn, db, poster, named, title, body, now)
            sid = _new_session_id()
            rt = routing_module()
            routed = rt.route_cwd(self.home, explicit=cwd, inherited=inherited_cwd,
                                  social=rt.is_social(key=key, type=snap["name"], title=title,
                                                      body=body, poster=named),
                                  poster=named)
            db.create_session(sid, "desktop", model=model, cwd=routed or str(Path.home()))
            _set_session_hidden(db, sid, True)
            conn.execute("INSERT INTO inbox.items(session_id,key,title,poster,accept_prompt,"
                         "created_at,updated_at,state,type,fields_json,actions_json,cwd_explicit,ask_json,"
                         "origin_session) VALUES (?,?,?,?,?,?,?,'open',?,?,?,?,?,?)",
                         (sid, key, title, poster, accept_prompt, now, now, snap["name"],
                          json.dumps(fvals), json.dumps(snap), int(cwd is not None),
                          json.dumps(ask) if ask else None, origin))
            text = (_post_text(title, body, accept_prompt, poster, prompt_label) if legacy else
                    _typed_post_text(title, body, poster, snap, fvals, sid))
        else:
            sid = current["session_id"]
            _refuse_active_turn(conn, db, sid)
            conn.execute("UPDATE inbox.items SET title=?,poster=COALESCE(?,poster),accept_prompt=?,"
                         "updated_at=?,type=?,fields_json=?,actions_json=?,ask_json=?,"
                         "origin_session=COALESCE(origin_session,?) WHERE session_id=?",
                         (title, poster, accept_prompt, now, snap["name"], json.dumps(fvals),
                          json.dumps(snap), json.dumps(ask) if ask else None, origin, sid))
            text = (_update_text(body, accept_prompt, now, prompt_label) if legacy else
                    _typed_update_text(body, snap, fvals, now, sid))
        db.append_message(sid, "assistant", text)
        _set_title(db, sid, title)
        _set_session_read(db, sid, False)
        if current is None:
            items = self._open_items(conn, db, use_conn_sessions=not _aurora(db))
            extra = max(0, len(items) - MAX_OPEN)
            read = sorted((i for i in items if not i["unread"]), key=lambda i: i["updated_at"])
            for item in read[:extra]:
                if _aurora(db):
                    _set_session_archived(db, item["session_id"], True)
                else:
                    conn.execute("UPDATE sessions SET archived=1 WHERE id=?", (item["session_id"],))
                conn.execute("UPDATE inbox.items SET state='archived',outcome=COALESCE(outcome,'archived') "
                             "WHERE session_id=?", (item["session_id"],))
        return {"applied": True, "session_id": sid, "updated": current is not None,
                "snapshot": self._snapshot(conn, key, db)}

    def _check_junk_mute(self, side, poster, key, title, body) -> None:
        """Refuse a Junk-muted family/prefix. Every mute refusal has an owner card (here the Junk card)."""
        if not self._junk_muted(side, poster, key):
            return
        family = policy_module().family(poster)
        prefix = (key or "").split(":", 1)[0]
        self._file_card(
            f"Inbox refused a post muted as Junk: {family} / {prefix}",
            (f"David marked a `{family}` card with key prefix `{prefix}` as Junk, and it posted again. Fix the "
             f"producer (what an agent can fix goes to Kanban), then clear the Junk mute.\n\n"
             f"Refused post:\n\n**{title}**\n\n{body[:3000]}"),
            f"inbox-junk:{family}:{prefix}")
        raise PosterMuted(f"poster family {family!r} key prefix is muted as Junk")

    def _check_mute(self, side, db, poster, named, title, body, now) -> None:
        """Noise breaker for every post path: file the inbox-muted:<family> owner card, then refuse.

        Only a self-named sender is muted. A key-family name ("key · x-dm") is attribution: those flows
        (one key per DM/post) are covered per key by the archive rule, where Archive = dismissed.
        """
        if not named:
            return
        ignored = self._ignored_streak(side, db, poster, now)
        if ignored < MUTE_AFTER:
            return
        family = policy_module().family(poster) or poster_group(poster)
        self._file_mute_card(family, title, body)
        raise PosterMuted(
            f"poster family {family!r} is muted: its last {ignored} inbox cards were archived with no "
            f"action, so its posts are noise to David. Route what it reports to a Kanban card "
            f"(an agent fixes it) and post to the Inbox only a decision David alone can make. "
            f"Unmute after fixing the poster: `hermes inbox unmute {family!r} --fix-commit <sha>`.")

    def _ignored_streak(self, side, db, poster: Optional[str], now: float) -> int:
        """Count archived-untouched by stable family, including unlabelled legacy rows.

        A generic 'Do it' on a repair is not a human decision. A resolved decision, or an
        accepted type-specific action (e.g. `post` on a draft), is one and resets the streak.
        So is a 'Do it' on an agent-owned family's (kanban/coach/cron) card that carries an ask:
        admission only lets those families carry an ask derived from their card's human_request
        (never self-attested), so accepting it is David answering an owner decision, not a repair.
        An unmute has an explicit fix receipt.
        """
        policy = policy_module()
        family = policy.family(poster)
        reg = policy.registry(self.home).get(family) or {}
        owner_asks = reg.get("owner") in policy.AGENT_OWNERS
        row = side.execute("SELECT unmuted_at FROM unmutes WHERE poster=? AND fix_commit IS NOT NULL", (family,)).fetchone()
        since = max(now - MUTE_WINDOW_S, float(row["unmuted_at"]) if row else 0.0)
        streak = 0
        for r in side.execute("SELECT session_id, key, state, poster, outcome, ask_json FROM items WHERE created_at>=? "
                              "ORDER BY created_at DESC, rowid DESC", (since,)):
            if policy.family(r["poster"]) != family:
                continue
            if r["state"] == "archived" and side.execute(
                "SELECT 1 FROM handled_archives WHERE session_id=? AND key=? AND poster=? AND outcome='vetoed'",
                (r["session_id"], r["key"], r["poster"]),
            ).fetchone():
                break  # Producer honored this typed veto; the immutable archive still belongs in strict audits.
            if r["state"] == "resolved":
                break
            if r["state"] == "accepted" and (r["outcome"] or "") not in GENERIC_ACCEPTS:
                break  # David picked a type-specific action (post, draft, send_1): a real decision
            if r["state"] == "accepted" and owner_asks and r["ask_json"]:
                break  # David accepted an agent-owned family's human_request-derived ask: a real decision
            if r["state"] in ("accepted", "queuing"):
                continue
            s = db.get_session(r["session_id"])
            if s and not s.get("archived") and not s.get("hidden"):
                continue
            if r["state"] == "archived" or not s or s.get("archived"):
                streak += 1
                if streak >= MUTE_AFTER:
                    break
        return streak

    def _archived_key(self, side, db, key: str, now: float) -> Optional[float]:
        """When the newest card with *key* was archived with no action inside ARCHIVE_STICK_S (and the key was
        not released with unarchive-key since), the time it was archived; else None."""
        row = side.execute("SELECT session_id, state, resolved_at, updated_at FROM items WHERE key=? "
                           "ORDER BY created_at DESC, rowid DESC LIMIT 1", (key,)).fetchone()
        if row is None or row["state"] not in ("open", "archived"):
            return None  # accepted / resolved / queuing: David acted on it
        s = db.get_session(row["session_id"])
        if s and not s.get("hidden"):
            return None  # un-hidden = accepted (Do it / a reply) before any archive: David engaged
        if row["state"] == "open" and s and not s.get("archived"):
            return None  # still open
        at = float(row["resolved_at"] or row["updated_at"] or 0)
        rel = side.execute("SELECT released_at FROM key_releases WHERE key=?", (key,)).fetchone()
        if now - at > ARCHIVE_STICK_S or (rel and float(rel["released_at"]) >= at):
            return None
        return at

    def unarchive_key(self, key: str) -> None:
        """Let *key* be posted again before ARCHIVE_STICK_S runs out (a genuinely new decision)."""
        with _lock:
            side = self._side()
            try:
                side.execute("INSERT INTO key_releases(key, released_at) VALUES (?, ?) ON CONFLICT(key) "
                             "DO UPDATE SET released_at=excluded.released_at", (key, self.clock()))
                side.commit()
            finally:
                side.close()

    def _test_env_reason(self) -> Optional[str]:
        """Under pytest (or HERMES_INBOX_TEST) a real Hermes home (~/.hermes, ~/.bb-hermes or one of their
        profiles) is refused; tests post to a temp HERMES_HOME."""
        if not (os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("HERMES_INBOX_TEST")):
            return None
        home = Path(self.home).expanduser().resolve()
        for root in (Path.home() / ".hermes", Path.home() / ".bb-hermes"):
            root = root.resolve()
            if home == root or home.parent == root / "profiles":
                return f"a test run (pytest / HERMES_INBOX_TEST) is posting to the real Inbox at {self.home}"
        return None

    def _file_mute_card(self, poster: Optional[str], title: str, body: str) -> None:
        """One Kanban card per muted poster (idempotent): an agent fixes the poster's signal."""
        self._file_card(
            f"Inbox poster muted as noise: {poster}",
            (f"David archived the last {MUTE_AFTER} Hermes Inbox cards from `{poster}` with no "
             f"action, so the inbox now refuses its posts. Find the code that posts as this poster "
             f"and change it: problems an agent can fix go to a Kanban card (assignee default), "
             f"routine status goes nowhere, and only a decision David alone can make goes to the "
             f"Inbox. Then run `hermes inbox unmute '{poster}' --fix-commit <sha>` on the gateway that refused it.\n\n"
             f"Refused post:\n\n**{title}**\n\n{body[:3000]}"),
            f"inbox-muted:{poster}")

    def _file_card(self, title: str, body: str, idem: str) -> None:
        """One Kanban card per refusal reason (idempotent). Best-effort, never silent."""
        try:
            (self._task_creator or kanban_task_creator)(
                title=title[:120], body=body, assignee="default", idempotency_key=idem)
        except Exception as exc:
            # The refusal itself is the guard; the card is best-effort but never silent: a Kanban worker's
            # terminal is fenced from board writes (HERMES_DELEGATED_CHILD_CONTEXT) and used to hide that here.
            msg = (f"inbox: refused a post but the Kanban fix card ({idem}) could "
                   f"NOT be filed: {type(exc).__name__}: {str(exc)[:200]}. File it from outside a worker "
                   f"fence (hub cron / kanban_create).")
            try:
                import logging
                logging.getLogger(__name__).warning(msg)
            except Exception:
                pass
            try:
                print(msg, file=sys.stderr)
            except Exception:
                pass

    def unmute(self, poster: str, *, fix_commit: Optional[str] = None) -> None:
        if not isinstance(fix_commit, str) or not re.fullmatch(
                r"(?:[a-fA-F0-9]{7,40}|https://github\.com/[^/]+/[^/]+/commit/[a-fA-F0-9]{7,40})", fix_commit):
            raise ValueError("unmute requires a linked fix commit (SHA or GitHub commit URL)")
        family = policy_module().family(poster)
        with _lock:
            side = self._side()
            try:
                side.execute("INSERT INTO unmutes(poster, unmuted_at, fix_commit) VALUES (?, ?, ?) ON CONFLICT(poster) "
                             "DO UPDATE SET unmuted_at=excluded.unmuted_at,fix_commit=excluded.fix_commit",
                             (family, self.clock(), fix_commit))
                side.execute("DELETE FROM junk_mutes WHERE family=?", (family,))
                side.commit()
            finally:
                side.close()

    def junk(self, session_id: str) -> Optional[dict]:
        item = self.get(session_id)
        if not item:
            return None
        family = policy_module().family(item.get("poster"))
        prefix = (item.get("key") or "").split(":", 1)[0]
        with _lock:
            side = self._side()
            try:
                side.execute("INSERT OR REPLACE INTO junk_mutes VALUES (?,?,?,?)",
                             (family, prefix, self.clock(), session_id))
                side.commit()
            finally:
                side.close()
        self.archive(session_id)
        task = (self._task_creator or kanban_task_creator)(
            title=f"Inbox Junk: fix poster family {family}"[:120],
            body=(f"Load five-whys and trace producer → post contract → user-visible card. "
                  f"The owner marked this card as Junk; family {family!r}, key prefix {prefix!r} is muted. "
                  f"Fix the producer and add a failing regression before changing code; unmute only with the fix commit.\n\n"
                  f"Original card attachment (metadata/action snapshot):\n{json.dumps(item, default=str)}"),
            assignee="default", idempotency_key=f"inbox-junk:{family}:{prefix}")
        return {"ok": True, "task": task, "family": family, "key_prefix": prefix}

    def _junk_muted(self, side, poster, key):
        family = policy_module().family(poster)
        prefix = (key or "").split(":", 1)[0]
        return side.execute("SELECT 1 FROM junk_mutes WHERE family=? AND key_prefix=?", (family, prefix)).fetchone() is not None

    def _open_by_key(self, side, db, key) -> Optional[str]:
        for row in side.execute("SELECT session_id FROM items WHERE key=? AND state='open' "
                                "ORDER BY updated_at DESC", (key,)):
            s = db.get_session(row["session_id"])
            if s and not s.get("archived") and s.get("hidden"):
                return row["session_id"]
        return None

    def _accepted_by_key(self, side, db, key) -> Optional[str]:
        for row in side.execute("SELECT session_id FROM items WHERE key=? AND state='accepted' "
                                "ORDER BY updated_at DESC", (key,)):
            s = db.get_session(row["session_id"])
            if s and not s.get("archived"):
                return row["session_id"]
        return None

    def _enforce_cap(self, side, db) -> None:
        items = self._open_items(side, db)
        extra = len(items) - MAX_OPEN
        if extra <= 0:
            return
        read = sorted((i for i in items if not i["unread"]), key=lambda i: i["updated_at"])
        for item in read[:extra]:
            _set_session_archived(db, item["session_id"], True)
            side.execute("UPDATE items SET state='archived', outcome=COALESCE(outcome, 'archived') "
                         "WHERE session_id=?", (item["session_id"],))
        side.commit()

    # ── reading ─────────────────────────────────────────────────────────────
    def _active_turn_lease_ids(self, side, db, *, use_conn_sessions: bool = False) -> set[str]:
        if _aurora(db):
            return set()
        now = self.clock()
        if use_conn_sessions and side is not None:
            try:
                return {
                    str(r[0])
                    for r in side.execute(
                        "SELECT conversation_id FROM session_turn_leases WHERE expires_at > ?",
                        (now,),
                    )
                    if r and r[0]
                }
            except Exception:
                return set()
        sp = _state_db_path(db)
        if sp is None or not sp.is_file():
            return set()
        con = None
        try:
            con = _ro_connect(sp, timeout=2)
            return {
                str(r[0])
                for r in con.execute(
                    "SELECT conversation_id FROM session_turn_leases WHERE expires_at > ?",
                    (now,),
                )
                if r and r[0]
            }
        except Exception:
            return set()
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    @staticmethod
    def _batch_session_previews(
        side,
        db,
        session_ids: list[str],
        *,
        use_conn_sessions: bool = False,
        for_card: bool = True,
        body_session_ids: Optional[set[str]] = None,
    ) -> dict[str, tuple[list[dict[str, str]], Optional[str], Optional[str]]]:
        """Batch-fetch bounded transcript tails in ONE SQLite query (zero N+1 / unbounded reads).

        On Aurora-primary stores without a local SQLite ``messages`` table, returns ``{}`` and defers
        transcript loading until the on-demand ``GET /peek`` drawer is opened.
        """
        sids = [str(s) for s in dict.fromkeys(session_ids) if s]
        if not sids or _aurora(db):
            return {}
        body_sids = body_session_ids or set()
        con = None
        close_con = False
        try:
            if use_conn_sessions and side is not None:
                con = side
            else:
                sp = _state_db_path(db)
                if sp is None or not sp.is_file():
                    return {}
                con = _ro_connect(sp, timeout=2)
                con.row_factory = sqlite3.Row
                close_con = True
            cols = {str(r[1]) for r in con.execute("PRAGMA table_info(messages)").fetchall()}
            if "session_id" not in cols or "content" not in cols:
                return {}
            active_clause = "AND COALESCE(active, 1) != 0" if "active" in cols else ""
            placeholders = ",".join("?" for _ in sids)
            max_sql_chars = 16000 if (for_card and body_sids) else 2000
            rows = con.execute(
                f"""
                WITH ranked AS (
                    SELECT session_id,
                           role,
                           substr(COALESCE(content, ''), 1, {max_sql_chars}) AS content,
                           id,
                           ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY id DESC) AS rn
                    FROM messages
                    WHERE session_id IN ({placeholders})
                      {active_clause}
                      AND role IN ('user', 'assistant')
                )
                SELECT session_id, role, content
                FROM ranked
                WHERE rn <= 6
                ORDER BY session_id ASC, id ASC
                """,
                tuple(sids),
            ).fetchall()
            grouped: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                grouped.setdefault(str(r["session_id"]), []).append(dict(r))
            out: dict[str, tuple[list[dict[str, str]], Optional[str], Optional[str]]] = {}
            min_len = 2 if for_card else 1
            for sid, msgs in grouped.items():
                peek = [
                    {
                        "role": str(m["role"]),
                        "content": plain_message_text(m.get("content") or "")[:600],
                    }
                    for m in msgs[-6:]
                ]
                latest_assistant: Optional[str] = None
                if len(msgs) >= min_len and msgs[-1].get("role") == "assistant":
                    txt = plain_message_text(msgs[-1].get("content") or "").strip()
                    latest_assistant = txt[:600] if txt else None
                card_body: Optional[str] = None
                if for_card and sid in body_sids:
                    for m in reversed(msgs):
                        if m.get("role") == "assistant":
                            full_txt = plain_message_text(m.get("content") or "").strip()
                            if full_txt:
                                card_body = full_txt[:12000]
                                break
                out[sid] = (peek, latest_assistant, card_body)
            return out
        except Exception:
            return {}
        finally:
            if close_con and con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    def _open_items(self, side, db, *, use_conn_sessions: bool = False) -> list[dict[str, Any]]:
        out = []
        rows = side.execute("SELECT * FROM items WHERE state='open' ORDER BY updated_at DESC").fetchall()
        if not rows:
            return out
        active_leases = self._active_turn_lease_ids(side, db, use_conn_sessions=use_conn_sessions)
        body_sids = {str(r["session_id"]) for r in rows if (r["type"] or "").strip() == "x-weekly-drafts"}
        previews_by_sid = self._batch_session_previews(
            side,
            db,
            [str(r["session_id"]) for r in rows],
            use_conn_sessions=use_conn_sessions,
            for_card=True,
            body_session_ids=body_sids,
        )
        for row in rows:
            sid = row["session_id"]
            s = self._session_row(side, db, sid) if use_conn_sessions else db.get_session(sid)
            if not s:
                continue
            if s.get("archived") or not s.get("hidden"):
                # Archived / un-hidden through another door: the inbox follows the session.
                continue
            last_read = s.get("last_read_at")
            item = dict(row)
            item["unread"] = float(last_read or 0) < float(row["updated_at"])
            item["session_title"] = s.get("title") or row["title"]
            ats = s.get("active_turn_state")
            item["drafting"] = bool(
                (ats is not None and str(ats).strip() not in ("", "idle"))
                or (sid in active_leases)
            )
            peek_msgs, latest_asst, card_body = previews_by_sid.get(str(sid), ([], None, None))
            item["peek_messages"] = peek_msgs
            item["latest_assistant_text"] = latest_asst
            if card_body:
                item["body"] = card_body
            out.append(item)
        return out

    def social_sessions(self) -> list[dict[str, Any]]:
        """Discover active non-inbox social drafting sessions inside this home's ``pr`` workspace."""
        rt = routing_module()
        pr_dir = rt.project_path(self.home, "pr")
        if not pr_dir:
            return []
        if self._read_factory is None and self._db_factory is None:
            aurora_env = is_aurora_primary(self.home)
            if not aurora_env and not (self.home / "state.db").is_file():
                return []
        tracked_ids: set[str] = set()
        if self.exists():
            con = None
            try:
                con = _ro_connect(self.path, timeout=2)
                tracked_ids = {str(r[0]) for r in con.execute("SELECT session_id FROM items") if r and r[0]}
                try:
                    tracked_ids |= {str(r[0]) for r in con.execute("SELECT session_id FROM discussions") if r and r[0]}
                except sqlite3.OperationalError:
                    pass
            except Exception:
                tracked_ids = set()
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass
        with _lock:
            try:
                db = self._reader()
            except Exception:
                return []
            try:
                if callable(getattr(db, "list_sessions_rich", None)):
                    cand = db.list_sessions_rich(
                        cwd_prefix=pr_dir,
                        limit=80,
                        order_by_last_active=True,
                        include_archived=False,
                        include_hidden=False,
                        include_pinned=True,
                    )
                elif callable(getattr(db, "list_sessions", None)):
                    cand = db.list_sessions(limit=80)
                elif isinstance(getattr(db, "sessions", None), dict):
                    cand = list(db.sessions.values())
                else:
                    sp = None if _aurora(db) else _state_db_path(db)
                    cand = []
                    if sp is not None and sp.is_file():
                        scon = None
                        try:
                            scon = _ro_connect(sp, timeout=2)
                            scon.row_factory = sqlite3.Row
                            cand = [
                                dict(r)
                                for r in scon.execute(
                                    "SELECT * FROM sessions WHERE COALESCE(archived, 0)=0 AND COALESCE(hidden, 0)=0"
                                )
                            ]
                        except Exception:
                            cand = []
                        finally:
                            if scon is not None:
                                scon.close()

                matched: list[tuple[float, dict[str, Any]]] = []
                now_ts = time.time()
                for s in cand or []:
                    if not isinstance(s, dict):
                        continue
                    sid = str(s.get("id") or s.get("session_id") or "").strip()
                    if not sid or sid in tracked_ids:
                        continue
                    if s.get("archived") or s.get("hidden"):
                        continue
                    source_kind = str(s.get("source") or "").strip().lower()
                    if source_kind in _NON_INTERACTIVE_SOCIAL_SOURCES:
                        continue
                    if s.get("cron_job_id") or s.get("parent_session_id"):
                        continue
                    s_cwd = str(s.get("cwd") or "")
                    if not rt.within(s_cwd, pr_dir):
                        continue
                    title = str(s.get("title") or "").strip()
                    if _SOCIAL_AUTOMATION_TITLE_RE.search(title):
                        continue
                    if not rt.is_social(title=title):
                        continue
                    updated_at = float(
                        s.get("updated_at")
                        or s.get("last_active")
                        or s.get("last_activity_at")
                        or s.get("started_at")
                        or 0.0
                    )
                    ats = s.get("active_turn_state")
                    is_drafting = bool(ats is not None and str(ats).strip() not in ("", "idle"))
                    if isinstance(s.get("unread"), bool):
                        is_unread = s["unread"]
                    elif s.get("last_read_at") is not None:
                        is_unread = float(s.get("last_read_at") or 0.0) < updated_at
                    else:
                        is_unread = False
                    msg_count = s.get("message_count")
                    if msg_count is not None and int(msg_count or 0) == 0 and not is_unread and not is_drafting:
                        continue
                    if (
                        updated_at > 1_000_000_000
                        and (now_ts - updated_at) > _SOCIAL_MAX_IDLE_SECONDS
                        and not is_unread
                        and not is_drafting
                    ):
                        continue
                    matched.append((updated_at, s))

                if not matched:
                    return []
                matched.sort(key=lambda pair: pair[0], reverse=True)
                top = matched[:15]
                active_leases = self._active_turn_lease_ids(None, db, use_conn_sessions=False)
                top_sids = [str(s.get("id") or s.get("session_id") or "").strip() for _, s in top]
                previews_by_sid = self._batch_session_previews(
                    None, db, top_sids, use_conn_sessions=False, for_card=False
                )
                out: list[dict[str, Any]] = []
                for updated_at, s in top:
                    sid = str(s.get("id") or s.get("session_id") or "").strip()
                    title = str(s.get("title") or "").strip()
                    ats = s.get("active_turn_state")
                    drafting = bool(
                        (ats is not None and str(ats).strip() not in ("", "idle"))
                        or (sid in active_leases)
                    )
                    if isinstance(s.get("unread"), bool):
                        unread = s["unread"]
                    elif s.get("last_read_at") is not None:
                        unread = float(s.get("last_read_at") or 0.0) < updated_at
                    else:
                        unread = False
                    peek_msgs, latest_asst, _ = previews_by_sid.get(sid, ([], None, None))
                    out.append({
                        "session_id": sid,
                        "source": "social_session",
                        "title": title,
                        "updated_at": updated_at,
                        "unread": bool(unread),
                        "drafting": drafting,
                        "latest_assistant_text": latest_asst,
                        "peek_messages": peek_msgs,
                        "recommended": {
                            "id": "open_or_riff",
                            "label": "Review latest draft in session",
                            "why": "Active social drafting session in your pr workspace.",
                        },
                    })
                return out
            except Exception:
                return []
            finally:
                self._close(db)

    def list(self) -> list[dict[str, Any]]:
        if not self.exists():
            return []
        with _lock:
            side = self._side()
            db = self._reader()
            try:
                return self._open_items(side, db)
            finally:
                if side is not None:
                    side.close()
                if db is not None:
                    self._close(db)

    def get(self, session_id: str) -> Optional[dict[str, Any]]:
        if not self.exists():
            return None
        side = self._side()
        try:
            row = side.execute("SELECT * FROM items WHERE session_id=?", (session_id,)).fetchone()
            return dict(row) if row else None
        finally:
            side.close()

    # ── actions ─────────────────────────────────────────────────────────────
    def accept(self, session_id: str) -> Optional[dict[str, Any]]:
        """Turn an open message into a normal chat (un-hide → Recents). Returns the item, or None
        when the id is not an open inbox message."""
        with _lock:
            item = self.get(session_id)
            if not item or item["state"] != "open":
                return None
            side = self._side()
            try:
                # Claim the transition in the sidecar first (state='open' guard): another process (the
                # dashboard, the CLI, an agent's accept hook) may be acting on the same card.
                won = side.execute("UPDATE items SET state='accepted' WHERE session_id=? AND state='open'",
                                   (session_id,)).rowcount == 1
                side.commit()
            finally:
                side.close()
            if not won:
                return None
            db = self._sessions()
            try:
                _set_session_hidden(db, session_id, False)
            finally:
                self._close(db)
            item["state"] = "accepted"
            return item

    def archive(self, session_id: str) -> bool:
        with _lock:
            item = self.get(session_id)
            if not item:
                return False
            db = self._sessions()
            side = self._side()
            try:
                _set_session_archived(db, session_id, True)
                # Archive = dismissed with no decision; an already-resolved card keeps its outcome.
                side.execute("UPDATE items SET state=CASE WHEN state IN ('resolved','queuing') THEN state ELSE 'archived' END, "
                             "outcome=COALESCE(outcome, 'archived'), resolved_at=COALESCE(resolved_at, ?) "
                             "WHERE session_id=?", (self.clock(), session_id))
                side.commit()
            finally:
                if side is not None:
                    side.close()
                if db is not None:
                    self._close(db)
            return True

    def act(self, session_id: str, action_id: Optional[str] = None, input: Optional[str] = None
            ) -> Optional[dict[str, Any]]:
        """Run one of the card's actions. ``action_id`` None = its first ``prompt`` action (the old
        Do it). Returns the item plus ``action``/``kind`` and, for prompt actions, the rendered
        ``prompt`` (also in ``accept_prompt``); None when *session_id* is not an open card.
        Raises ValueError for an unknown action or bad input."""
        ct = types_module()
        with _lock:
            item = self.get(session_id)
            if not item:
                return None
            stale_claim = (item["state"] == "queuing"
                           and self.clock() - float(item.get("resolved_at") or 0) > STALE_QUEUING_S)
            if item["state"] != "open" and not stale_claim:
                return None
            claim_from = ("state='queuing' AND resolved_at=?", item.get("resolved_at")) if stale_claim else (
                "state='open'", None)
            if action_id == "archive":
                self.archive(session_id)
                return dict(self.get(session_id) or item, action="archive", kind="archive")
            snap = item_type(item)
            actions = snap["actions"]
            if action_id is None:
                act = next((a for a in actions if a["kind"] == "prompt"), None)
                if not act:
                    raise ValueError(f"card type {snap['name']} has no prompt action to accept")
            else:
                act = next((a for a in actions if a["id"] == action_id), None)
                if not act:
                    raise ValueError(f"card type {snap['name']} has no action {action_id!r} "
                                     f"(actions: {', '.join([a['id'] for a in actions] + ['archive'])})")
            spec = act.get("input")
            value = None if input is None else str(input)
            if spec is None:
                value = None
            else:
                if spec.get("required", True) and not (value or "").strip():
                    raise ValueError(f"action {act['id']} needs an input value")
                mx = spec.get("max") or ct.MAX_FIELD_VALUE
                if value is not None and len(value) > mx:
                    raise ValueError(f"input is {len(value)} chars, over the max of {mx}")
            fields = item_fields(item)
            if spec and spec.get("field") and value is not None:
                fields[spec["field"]] = value
                ct.check_fields(dict(snap, fields=snap.get("fields")), fields)  # re-check max lengths
            now = self.clock()
            prompt = None
            if act["kind"] == "prompt":
                prompt = ct.render(act["prompt"], dict(fields, input=value or "", key=item.get("key") or "",
                                                       title=item.get("title") or "",
                                                       accept_prompt=item.get("accept_prompt") or ""))
                if len(prompt) > ct.MAX_RENDERED:
                    raise ValueError(f"rendered prompt is {len(prompt)} chars, over {ct.MAX_RENDERED}")
                if act.get("keep_in_inbox") is True:
                    if stale_claim:
                        return None
                    last_riff_prompt = value or prompt[:500]
                    fjson = json.dumps(fields)
                    side = self._side()
                    try:
                        won = side.execute(
                            "UPDATE items SET riff_count=COALESCE(riff_count, 0) + 1, "
                            "last_riff_prompt=?, last_riff_at=?, pending_riff=1, updated_at=?, fields_json=? "
                            "WHERE session_id=? AND state='open'",
                            (last_riff_prompt, now, now, fjson, session_id),
                        ).rowcount == 1
                        cnt_row = (
                            side.execute("SELECT riff_count FROM items WHERE session_id=?", (session_id,)).fetchone()
                            if won
                            else None
                        )
                        side.commit()
                    finally:
                        side.close()
                    if not won:
                        return None
                    new_count = int(cnt_row["riff_count"]) if cnt_row else int(item.get("riff_count") or 0) + 1
                    return dict(
                        item,
                        state="open",
                        updated_at=now,
                        fields_json=fjson,
                        action=act["id"],
                        kind="prompt",
                        keep_in_inbox=True,
                        prompt=prompt,
                        accept_prompt=prompt,
                        riff_count=new_count,
                        last_riff_prompt=last_riff_prompt,
                        last_riff_at=now,
                    )
            state = "accepted" if prompt is not None else "resolved"
            task_args = None
            if act["kind"] == "task":
                ctx = dict(fields, input=value or "", key=item.get("key") or "", title=item.get("title") or "",
                           accept_prompt=item.get("accept_prompt") or "")
                body = ct.render(act["prompt"], ctx)
                if len(body) > ct.MAX_RENDERED:
                    raise ValueError(f"rendered task prompt is {len(body)} chars, over {ct.MAX_RENDERED}")
                ttl = " ".join(ct.render(act["title"], ctx).split()) if act.get("title") else (
                    f"{snap.get('label') or snap['name']}: {act['label']} \u2014 {item.get('title') or ''}")
                task_args = dict(title=ttl[:ct.MAX_TITLE].strip() or act["label"], body=body,
                                 assignee=act.get("assignee") or "default", board=act.get("board"),
                                 skills=act.get("skills"), idempotency_key=f"inbox:{session_id}:{act['id']}")
            old_fields = item.get("fields_json")
            # A task action is claimed as 'queuing' (readers still see an open card, no decision) until
            # its Kanban card exists; only then does it become 'resolved'.
            claim_state = "queuing" if task_args is not None else state
            side = self._side()
            try:
                # Claim the transition first (state guard, atomic across processes), then touch the
                # session row only if this caller won.
                won = side.execute("UPDATE items SET state=?, outcome=?, outcome_value=?, fields_json=?, "
                                   f"resolved_at=? WHERE session_id=? AND {claim_from[0]}",
                                   (claim_state, act["id"], value, json.dumps(fields), now, session_id,
                                    *([claim_from[1]] if claim_from[1] is not None else []))).rowcount == 1
                side.commit()
            finally:
                side.close()
            if not won:
                return None
            if task_args is not None:
                # The decision is claimed; queue the work. If that fails, reopen the card so a decision
                # is never recorded for work that was not queued. The idempotency key makes a retry
                # (or a crash between create and record) reuse the card instead of duplicating it.
                try:
                    tid = (self._task_creator or kanban_task_creator)(**task_args)
                    if not tid:
                        raise TaskError("kanban returned no task id")
                except Exception as exc:
                    side = self._side()
                    try:  # only our own claim is reverted (state + stamp), never a later decision
                        side.execute("UPDATE items SET state='open', outcome=NULL, outcome_value=NULL, "
                                     "fields_json=?, resolved_at=NULL, outcome_task=NULL "
                                     "WHERE session_id=? AND state='queuing' AND resolved_at=?",
                                     (old_fields, session_id, now))
                        side.commit()
                    finally:
                        side.close()
                    if type(exc).__name__ == "TaskError":
                        raise
                    raise TaskError(f"could not queue the Kanban task: {type(exc).__name__}: {exc}") from exc
                # The work is queued: the decision stands even if recording the id fails (a stale
                # 'queuing' claim is retried with the same idempotency key and finds this card).
                for attempt in (1, 2):
                    try:
                        side = self._side()
                        try:
                            side.execute("UPDATE items SET state='resolved', outcome_task=? "
                                         "WHERE session_id=? AND state='queuing' AND resolved_at=?",
                                         (str(tid), session_id, now))
                            side.commit()
                        finally:
                            side.close()
                        break
                    except sqlite3.Error:
                        if attempt == 2:
                            import logging
                            logging.getLogger(__name__).warning("inbox: queued %s for %s but could not record it",
                                                                tid, session_id)
                item["outcome_task"] = str(tid)
            db = self._sessions()
            try:
                if prompt is not None:
                    _set_session_hidden(db, session_id, False)
                    item.update(prompt=prompt, accept_prompt=prompt)
                else:
                    _set_session_archived(db, session_id, True)
            finally:
                self._close(db)
            item.update(state=state, resolved_at=now)
            item.update(outcome=act["id"], outcome_value=value, fields_json=json.dumps(fields),
                        action=act["id"], kind=act["kind"])
            return item

    def riff(self, session_id: str, instruction: str) -> Optional[dict[str, Any]]:
        """Revise an open Inbox card in-place without un-hiding or accepting it."""
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("riff instruction must be a non-empty string")
        clean = instruction.strip()
        if len(clean) > MAX_PROMPT:
            raise ValueError(f"riff instruction is {len(clean)} chars, over the max of {MAX_PROMPT}")
        with _lock:
            item = self.get(session_id)
            if not item or item.get("state") != "open":
                return None
            db = self._reader()
            try:
                s = db.get_session(session_id)
            finally:
                self._close(db)
            if not s or s.get("archived") or not s.get("hidden"):
                return None
            now = self.clock()
            side = self._side()
            try:
                won = side.execute(
                    "UPDATE items SET riff_count=COALESCE(riff_count, 0) + 1, "
                    "last_riff_prompt=?, last_riff_at=?, pending_riff=1, updated_at=? "
                    "WHERE session_id=? AND state='open'",
                    (clean, now, now, session_id),
                ).rowcount == 1
                cnt_row = (
                    side.execute("SELECT riff_count FROM items WHERE session_id=?", (session_id,)).fetchone()
                    if won
                    else None
                )
                side.commit()
            finally:
                side.close()
            if not won:
                return None
            new_count = int(cnt_row["riff_count"]) if cnt_row else int(item.get("riff_count") or 0) + 1
            item_key = (item.get("key") or "").strip()
            item_type_name = (item.get("type") or "default").strip() or "default"
            item_title = (item.get("title") or "").strip()
            if item_key and item_type_name != "default":
                prompt = (
                    f"Revise Inbox card `{item_key}` (type `{item_type_name}`"
                    + (f", title: {item_title!r}" if item_title else "")
                    + f") in-place per this instruction:\n\n{clean}\n\n"
                    f"Revise the draft options/fields in-place and re-post/refresh the same Inbox key `{item_key}` "
                    f"so the card remains in the Inbox for review. Never publish externally yet."
                )
            else:
                prompt = (
                    f"Revise this proposal/draft in-place per this instruction:\n\n{clean}\n\n"
                    + (f"If tracked by Inbox key `{item_key}`, refresh that same key. " if item_key else "")
                    + "Keep the revised draft in review and never execute irreversible external actions yet."
                )
            return {
                "session_id": session_id,
                "state": "open",
                "kind": "riff",
                "keep_in_inbox": True,
                "prompt": prompt,
                "accept_prompt": prompt,
                "riff_count": new_count,
                "last_riff_prompt": clean,
                "last_riff_at": now,
            }

    def settle(self, session_id: str, *, key: str, poster: str, outcome: str,
               body: str) -> dict[str, Any]:
        """Record a producer result, never a user action or a new decision.

        The Update, lifecycle and attribution commit together using the same attached
        transaction as conditional posting. An interrupted transaction rolls back; a
        retry after commit returns the persisted result without appending again.
        Only failed -> vetoed may correct a previous terminal producer result.
        """
        if not isinstance(key, str) or not key.strip():
            raise SettlementError("invalid_key")
        if not isinstance(poster, str) or not poster.strip():
            raise SettlementError("invalid_poster")
        if outcome not in ("posted", "vetoed", "expired", "failed"):
            raise SettlementError("invalid_outcome")
        if not isinstance(body, str) or not body.strip() or len(body) > MAX_BODY:
            raise SettlementError("invalid_body")
        with self._atomic() as (conn, db):
            row = conn.execute("SELECT * FROM inbox.items WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                raise SettlementError("not_found")
            item = dict(row)
            if item["key"] != key:
                raise SettlementError("key_mismatch")
            if item["poster"] != poster:
                raise SettlementError("poster_mismatch")
            session = self._session_row(conn, db, session_id)
            if session is None:
                raise SettlementError("session_missing")
            actor = "producer:" + poster

            def result(status, state=None):
                return {"status": status, "session_id": session_id, "key": key,
                        "state": state or item["state"], "outcome": item.get("outcome"),
                        "resolved_by": item.get("resolved_by")}

            if item["state"] == "queuing":
                raise SettlementError("pending_action")
            producer_resolved = item["state"] == "resolved" and item.get("resolved_by") == actor
            if producer_resolved:
                if item["outcome"] == outcome:
                    return result("already-settled")
                if (item["outcome"], outcome) != ("failed", "vetoed"):
                    raise SettlementError("outcome_conflict")
                # A visible conversation archived after settlement is a user
                # disposition, unlike the hidden session retired by settle itself.
                if session["archived"] and not session["hidden"]:
                    return result("skipped")
            elif item["state"] not in ("open", "accepted") or session["archived"]:
                # A hidden typed review may define Archive as veto. Record that the producer
                # honored it separately: never rewrite history, resolve the archived item,
                # append a status message, release its key, or clear an explicit Junk mute.
                if (item["state"] == "archived" and item.get("outcome") == "archived"
                        and session["archived"] and session["hidden"] and outcome == "vetoed"
                        and any(a.get("id") == "veto" and a.get("kind") == "prompt"
                                for a in item_type(item)["actions"])):
                    conn.execute("INSERT OR IGNORE INTO inbox.handled_archives VALUES (?,?,?,?,?)",
                                 (session_id, key, poster, "vetoed", self.clock()))
                    return dict(result("skipped"), handled_archive=True)
                return result("skipped", "archived" if session["archived"] and
                              item["state"] in ("open", "accepted") else None)

            # Core transcript encoding, counters and mutation guards must run on our
            # transaction, not a separately committed SessionDB connection.
            _refuse_active_turn(conn, db, session_id, session)
            now = self.clock()
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
            text = f"**Update {stamp}**\n\n{body}"
            if _uses_store_api(db):
                db.append_message(session_id, "assistant", text)
            else:
                type(db).append_message(_txn_writer(db, conn), session_id, "assistant", text)
            # Preserve accepted/visible conversations. A hidden open decision can
            # retire its session; producer corrections preserve its current visibility.
            if not producer_resolved and item["state"] == "open" and session["hidden"]:
                if _aurora(db):
                    _set_session_archived(db, session_id, True)
                else:
                    conn.execute("UPDATE sessions SET archived=1 WHERE id=?", (session_id,))
            conn.execute("UPDATE inbox.items SET state='resolved',outcome=?,resolved_by=?,"
                         "resolved_at=?,updated_at=?,outcome_value=NULL,outcome_task=NULL WHERE session_id=?",
                         (outcome, actor, now, now, session_id))
            item.update(state="resolved", outcome=outcome, resolved_by=actor)
            return result("resolved")

    def outcome(self, key: str) -> Optional[dict[str, Any]]:
        """What happened to the newest card with *key*: {key, state, outcome, value, fields, at,
        session_id, type}. state is open / accepted / resolved / archived, derived from the session
        too (archived from the sidebar = archived). None when no card ever had that key."""
        if not key or not self.exists():
            return None
        with self._atomic() as (conn, db):
            return self._snapshot(conn, str(key), db)

    def _consume_pending_riff_turn(self, item: dict[str, Any], user_message: Optional[str] = None) -> bool:
        if not item.get("pending_riff"):
            return False
        sid = item["session_id"]
        riff_at = float(item.get("last_riff_at") or 0)
        last_riff = (item.get("last_riff_prompt") or "").strip()
        matched = False
        if riff_at > 0 and (self.clock() - riff_at) <= 120.0:
            if isinstance(user_message, str) and user_message.strip():
                matched = bool(last_riff and last_riff in user_message)
            else:
                try:
                    db = self._reader()
                    try:
                        msgs = db.get_messages(sid) or []
                    finally:
                        self._close(db)
                    user_msgs = [
                        m for m in msgs
                        if isinstance(m, dict)
                        and m.get("active", 1) not in (0, False)
                        and m.get("role") == "user"
                    ]
                    if user_msgs:
                        latest_user = str(user_msgs[-1].get("content") or "")
                        matched = bool(last_riff and last_riff in latest_user)
                    else:
                        matched = True
                except Exception:
                    matched = True
        side = self._side()
        try:
            side.execute("UPDATE items SET pending_riff=0 WHERE session_id=?", (sid,))
            side.commit()
        finally:
            side.close()
        return matched

    def on_user_turn(self, session_id: str, user_message: Optional[str] = None) -> bool:
        """A user turn started in *session_id*: if it is an open message (and not an in-place riff), accept it."""
        if not session_id or not self.exists():
            return False
        with _lock:
            item = self.get(session_id)
            if not item or item["state"] != "open":
                return False
            if self._consume_pending_riff_turn(item, user_message=user_message):
                return False
            return self.accept(session_id) is not None

    # ── inline per-card discussion sessions ─────────────────────────────────
    def touch_sidecar(self, note: str = "cli") -> None:
        """Advance inbox.db mtime so the dashboard _Watch pushes plugin.inbox.changed across Desktops."""
        now = self.clock()
        with _lock:
            side = self._side()
            try:
                side.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('last_cli_action_at', ?)",
                    (f"{note}:{now:.6f}",),
                )
                side.commit()
            finally:
                side.close()

    def list_discussions(self, limit: int = 200) -> dict[str, str]:
        """Read-only map {target_key: session_id} for recently active per-card discussion threads."""
        if not self.exists():
            return {}
        con = None
        try:
            con = _ro_connect(self.path, timeout=2)
            rows = con.execute(
                "SELECT target_key, session_id FROM discussions ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(int(limit or 200), 500)),),
            ).fetchall()
            return {
                str(r[0]): str(r[1])
                for r in rows
                if r and r[0] and r[1]
            }
        except sqlite3.OperationalError:
            return {}
        except Exception:
            return {}
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    def _can_open_local_sessions(self) -> bool:
        return bool(
            self._read_factory is not None
            or self._db_factory is not None
            or is_aurora_primary(self.home)
            or (self.home / "state.db").is_file()
        )

    def _format_discussion_messages_with_stats(
        self, raw_msgs: Any, limit: int = 40
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not isinstance(raw_msgs, list):
            return [], {"total_messages": 0, "assistant_count": 0, "last_assistant_id": None}
        all_out: list[dict[str, Any]] = []
        asst_count = 0
        last_asst_id: Any = None
        for idx, m in enumerate(raw_msgs):
            if not isinstance(m, dict):
                continue
            if m.get("active", 1) in (0, False):
                continue
            role = str(m.get("role") or "").strip().lower()
            if role not in ("user", "assistant"):
                continue
            raw_content = m.get("content") if m.get("content") is not None else m.get("text")
            clean = plain_message_text(str(raw_content or ""))
            if is_discuss_seed_message(clean):
                continue
            if not clean.strip():
                continue
            mid = m.get("id") if m.get("id") is not None else m.get("message_uid")
            stable_id = str(mid) if mid is not None else f"idx:{idx}"
            if role == "assistant":
                asst_count += 1
                last_asst_id = stable_id
            all_out.append({
                "id": stable_id,
                "role": role,
                "content": clean[:12_000],
                "created_at": m.get("created_at") if m.get("created_at") is not None else m.get("timestamp"),
            })
        stats = {
            "total_messages": len(all_out),
            "assistant_count": asst_count,
            "last_assistant_id": last_asst_id,
        }
        return all_out[-max(1, int(limit or 40)):], stats

    def _format_discussion_messages(self, raw_msgs: Any, limit: int = 40) -> list[dict[str, Any]]:
        msgs, _ = self._format_discussion_messages_with_stats(raw_msgs, limit=limit)
        return msgs

    @staticmethod
    def _parse_pending_action(raw_json: Any) -> Optional[dict[str, Any]]:
        if not isinstance(raw_json, str) or not raw_json.strip():
            return None
        try:
            obj = json.loads(raw_json)
            if isinstance(obj, dict) and obj.get("nonce") and obj.get("action"):
                return obj
        except ValueError:
            pass
        return None

    def queue_discussion_action(
        self, target_key: str, action: str, input_value: Optional[str] = None
    ) -> dict[str, Any]:
        """Queue a client-dispatched action (e.g. prompt action or in-place riff) on a discussion row."""
        import uuid as _uuid

        key = str(target_key or "").strip()
        act = str(action or "").strip()
        if not key or not act:
            raise ValueError("target_key and action are required")
        payload = {
            "nonce": str(_uuid.uuid4()),
            "action": act,
            "input": None if input_value is None else str(input_value),
            "queued_at": self.clock(),
        }
        now = self.clock()
        with _lock:
            side = self._side()
            try:
                updated = side.execute(
                    "UPDATE discussions SET pending_action_json = ?, updated_at = ? WHERE target_key = ?",
                    (json.dumps(payload), now, key),
                ).rowcount
                if not updated:
                    raise ValueError(f"no open discussion found for target_key {key!r}")
                side.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('last_cli_action_at', ?)",
                    (f"discuss-dispatch:{now:.6f}",),
                )
                side.commit()
            finally:
                side.close()
        return payload

    def ack_discussion_action(self, target_key: str, nonce: str) -> bool:
        """Clear pending_action_json once Desktop has claimed and dispatched it."""
        key = str(target_key or "").strip()
        n = str(nonce or "").strip()
        if not key or not n or not self.exists():
            return False
        with _lock:
            side = self._side()
            try:
                row = side.execute(
                    "SELECT pending_action_json FROM discussions WHERE target_key = ?",
                    (key,),
                ).fetchone()
                cur = self._parse_pending_action(row["pending_action_json"] if row else None)
                if not cur or str(cur.get("nonce")) != n:
                    return False
                side.execute(
                    "UPDATE discussions SET pending_action_json = NULL WHERE target_key = ?",
                    (key,),
                )
                side.commit()
                return True
            finally:
                side.close()

    def get_discussion(
        self,
        target_key: str,
        *,
        limit: int = 40,
        fallback_reader: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
    ) -> Optional[dict[str, Any]]:
        """Return existing per-card discussion thread metadata + messages, or None if not started."""
        key = str(target_key or "").strip()
        if not key or len(key) > MAX_DISCUSS_KEY or not self.exists():
            return None
        con = None
        row = None
        pending_raw = None
        try:
            con = _ro_connect(self.path, timeout=2)
            con.row_factory = sqlite3.Row
            cols = {r[1] for r in con.execute("PRAGMA table_info(discussions)")}
            sel_pending = ", pending_action_json" if "pending_action_json" in cols else ""
            row = con.execute(
                f"SELECT target_key, session_id, title, created_at, updated_at{sel_pending} FROM discussions WHERE target_key = ?",
                (key,),
            ).fetchone()
            if row and "pending_action_json" in row.keys():
                pending_raw = row["pending_action_json"]
        except sqlite3.OperationalError:
            return None
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
        if not row:
            return None
        sid = str(row["session_id"] or "").strip()
        if not sid:
            return None

        found_sess = False
        archived = False
        running = False
        messages: list[dict[str, Any]] = []
        stats: dict[str, Any] = {"total_messages": 0, "assistant_count": 0, "last_assistant_id": None}
        if self._can_open_local_sessions():
            db = None
            try:
                db = self._reader()
                sess = db.get_session(sid)
                if sess is not None:
                    found_sess = True
                    archived = bool(sess.get("archived"))
                    state_str = str(sess.get("active_turn_state") or "idle").strip().lower()
                    running = state_str not in ("", "idle")
                    if not archived:
                        messages, stats = self._format_discussion_messages_with_stats(db.get_messages(sid) or [], limit=limit)
            except Exception:
                pass
            finally:
                if db is not None:
                    self._close(db)

        if not found_sess and callable(fallback_reader):
            try:
                remote = fallback_reader(sid)
                if isinstance(remote, dict) and remote.get("exists") is not False:
                    found_sess = True
                    archived = bool(remote.get("archived"))
                    running = bool(remote.get("running"))
                    if not archived:
                        messages, stats = self._format_discussion_messages_with_stats(remote.get("messages") or [], limit=limit)
            except Exception:
                pass

        if archived:
            return None
        return {
            "target_key": key,
            "session_id": sid,
            "title": row["title"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "running": running,
            "messages": messages,
            "total_messages": stats["total_messages"],
            "assistant_count": stats["assistant_count"],
            "last_assistant_id": stats["last_assistant_id"],
            "pending_action": self._parse_pending_action(pending_raw),
        }

    def ensure_discussion(
        self,
        target_key: str,
        *,
        title: str = "",
        cwd: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[dict[str, Any]] = None,
        extra_peek_messages: Optional[list[dict[str, Any]]] = None,
        fallback_cwd_fn: Optional[Callable[[str], Optional[str]]] = None,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Return or lazily create a hidden per-card discussion session seeded with the item's context."""
        key = str(target_key or "").strip()
        if not key:
            raise ValueError("target_key is required")
        if len(key) > MAX_DISCUSS_KEY:
            raise ValueError(f"target_key is {len(key)} chars, over max {MAX_DISCUSS_KEY}")
        ctx = context if isinstance(context, dict) else {}
        clean_title = " ".join(str(title or ctx.get("title") or key).split())[:MAX_TITLE] or key
        now = self.clock()

        with _lock:
            side = None
            db = None
            try:
                side = self._side()
                db = self._sessions()
                row = side.execute(
                    "SELECT session_id, title, created_at, updated_at, pending_action_json FROM discussions WHERE target_key = ?",
                    (key,),
                ).fetchone()
                if row and row["session_id"]:
                    existing_sid = str(row["session_id"]).strip()
                    existing_sess = db.get_session(existing_sid)
                    if existing_sess is not None and not existing_sess.get("archived"):
                        side.execute("UPDATE discussions SET updated_at = ? WHERE target_key = ?", (now, key))
                        side.commit()
                        state_str = str(existing_sess.get("active_turn_state") or "idle").strip().lower()
                        running = state_str not in ("", "idle")
                        messages, stats = self._format_discussion_messages_with_stats(db.get_messages(existing_sid) or [], limit=limit)
                        return {
                            "ok": True,
                            "target_key": key,
                            "session_id": existing_sid,
                            "title": row["title"] or f"Discuss · {clean_title}"[:MAX_TITLE],
                            "cwd": existing_sess.get("cwd") or "",
                            "created": False,
                            "running": running,
                            "messages": messages,
                            "total_messages": stats["total_messages"],
                            "assistant_count": stats["assistant_count"],
                            "last_assistant_id": stats["last_assistant_id"],
                            "pending_action": self._parse_pending_action(row["pending_action_json"]),
                        }

                # Resolve working directory from explicit cwd, card/worker session cwd, or home.
                resolved_cwd = ""
                for candidate_cwd in (cwd, ctx.get("cwd"), ctx.get("session_cwd")):
                    c_str = str(candidate_cwd or "").strip()
                    if c_str and (self._db_factory is not None or Path(c_str).is_dir()):
                        resolved_cwd = c_str
                        break
                if not resolved_cwd:
                    for ref_key in ("worker_session_id", "peek_session_id", "inbox_session_id", "session_id"):
                        ref_sid = str(ctx.get(ref_key) or "").strip()
                        if not ref_sid:
                            continue
                        ref_sess = db.get_session(ref_sid)
                        ref_cwd = str((ref_sess or {}).get("cwd") or "").strip()
                        if not ref_cwd and callable(fallback_cwd_fn):
                            try:
                                ref_cwd = str(fallback_cwd_fn(ref_sid) or "").strip()
                            except Exception:
                                ref_cwd = ""
                        if ref_cwd and (self._db_factory is not None or Path(ref_cwd).is_dir()):
                            resolved_cwd = ref_cwd
                            break
                if not resolved_cwd:
                    resolved_cwd = str(Path.home())

                # Pull recent worker/peek messages if not supplied by caller.
                seed_peek = list(extra_peek_messages) if isinstance(extra_peek_messages, list) else []
                if not seed_peek and isinstance(ctx.get("peek_messages"), list):
                    seed_peek = list(ctx["peek_messages"])
                if not seed_peek:
                    for ref_key in ("peek_session_id", "worker_session_id", "inbox_session_id", "session_id"):
                        ref_sid = str(ctx.get(ref_key) or "").strip()
                        if not ref_sid:
                            continue
                        try:
                            raw_ref_msgs = db.get_messages(ref_sid) or []
                            seed_peek = self._format_discussion_messages(raw_ref_msgs, limit=6)
                            if seed_peek:
                                break
                        except Exception:
                            continue

                sid = _new_session_id()
                session_title = f"Discuss · {clean_title}"[:MAX_TITLE]
                db.create_session(sid, "desktop", model=model, cwd=resolved_cwd)
                _set_session_hidden(db, sid, True)
                seed_text = build_discussion_seed(
                    clean_title,
                    target_key=key,
                    context=ctx,
                    extra_peek_messages=seed_peek,
                )
                db.append_message(sid, "assistant", seed_text)
                _set_title(db, sid, session_title)
                _set_session_read(db, sid, True)
                side.execute(
                    "INSERT OR REPLACE INTO discussions(target_key, session_id, title, created_at, updated_at, pending_action_json) "
                    "VALUES (?, ?, ?, ?, ?, NULL)",
                    (key, sid, session_title, now, now),
                )
                side.commit()
                return {
                    "ok": True,
                    "target_key": key,
                    "session_id": sid,
                    "title": session_title,
                    "cwd": resolved_cwd,
                    "created": True,
                    "running": False,
                    "messages": [],
                    "total_messages": 0,
                    "assistant_count": 0,
                    "last_assistant_id": None,
                    "pending_action": None,
                }
            finally:
                if side is not None:
                    side.close()
                if db is not None:
                    self._close(db)


def is_discuss_seed_message(content: Optional[str]) -> bool:
    return str(content or "").lstrip().startswith(DISCUSS_SEED_PREFIX)


def build_discussion_seed(
    title: str,
    *,
    target_key: str = "",
    context: Optional[dict[str, Any]] = None,
    extra_peek_messages: Optional[list[dict[str, Any]]] = None,
) -> str:
    """Build the hidden seed brief giving the inline discussion agent full item context & exact CLI resolution commands."""
    import shlex

    ctx = context if isinstance(context, dict) else {}
    kind = str(ctx.get("kind") or "").strip() or "ask"
    category = str(ctx.get("category") or "").strip()
    archetype = str(ctx.get("archetype") or ctx.get("archetype_label") or "").strip()
    origin = str(ctx.get("origin") or "").strip()
    impact = str(ctx.get("impact") or "").strip()
    ask_id = str(ctx.get("ask_id") or "").strip()
    card_id = str(ctx.get("card_id") or "").strip()
    inbox_sid = str(ctx.get("inbox_session_id") or (ctx.get("session_id") if kind == "inbox" else "") or "").strip()
    session_id = str(ctx.get("session_id") or "").strip()
    worker_sid = str(ctx.get("worker_session_id") or "").strip()
    peek_sid = str(ctx.get("peek_session_id") or "").strip()

    lines: list[str] = [
        DISCUSS_SEED_PREFIX,
        f"# Attention Inbox Discussion · {title}",
        "",
        "You are embedded inline inside David's Attention Inbox to help him think through this item and, when he tells you what he decided, execute the resolution for him.",
        "",
        "## Operating Rules",
        "1. **Sounding board first**: Keep replies concise and direct. Inspect referenced PRs, commits, files, Kanban cards, or worker logs when helpful to answer David's questions or verify claims.",
        "2. **Never auto-resolve unprompted**: While David is asking questions, weighing trade-offs, or exploring alternatives, do **not** run any resolution command (`hermes inbox decide`, `hermes inbox card-action`, `hermes inbox act`, `hermes inbox archive`, `hermes inbox junk`).",
        "3. **Act when instructed**: When David explicitly tells you to execute a choice, approve/park/archive, unblock with nuance, or revise a draft, run the matching `hermes inbox ...` command below via your shell tool and briefly confirm what ran.",
        "",
        "## Item Summary",
        f"- **Title**: {title}",
    ]
    meta_bits = [b for b in (archetype, category, origin, impact) if b]
    if meta_bits:
        lines.append(f"- **Meta**: {' · '.join(meta_bits)}")
    if card_id:
        lines.append(f"- **Kanban Card ID**: `{card_id}`")
    if ask_id:
        lines.append(f"- **Aurora Ask ID**: `{ask_id}`")
    if inbox_sid:
        lines.append(f"- **Inbox Session ID**: `{inbox_sid}`")
    if worker_sid:
        lines.append(f"- **Worker Session ID**: `{worker_sid}`")
    elif session_id and session_id != inbox_sid:
        lines.append(f"- **Owning Session ID**: `{session_id}`")
    if peek_sid and peek_sid not in (worker_sid, session_id, inbox_sid):
        lines.append(f"- **Peek Session ID**: `{peek_sid}`")

    rec = ctx.get("recommended") if isinstance(ctx.get("recommended"), dict) else {}
    if rec.get("label"):
        lines.append(f"- **★ Recommended**: {rec['label']}")
        if rec.get("why"):
            lines.append(f"  - Why: {rec['why']}")

    steps = str(ctx.get("step_instructions") or ctx.get("action_question") or "").strip()
    if not steps and isinstance(ctx.get("step_list"), list) and ctx["step_list"]:
        steps = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(ctx["step_list"]) if str(s).strip())
    if steps:
        lines.extend(["", "## What's Needed", steps[:3000]])

    if ctx.get("command"):
        lines.extend(["", "## Command", f"```sh\n{str(ctx['command']).strip()}\n```"])

    for heading, field_name in (
        ("Situation", "situation"),
        ("What Hermes Already Tried", "tried"),
        ("If Skipped", "if_skipped"),
    ):
        val = str(ctx.get(field_name) or "").strip()
        if val:
            lines.extend(["", f"## {heading}", val[:4000]])

    vetter = ctx.get("vetter") if isinstance(ctx.get("vetter"), dict) else {}
    if vetter:
        vet_parts = []
        if vetter.get("passes"):
            vet_parts.append(f"passes={vetter['passes']}")
        if vetter.get("escalationCategory"):
            vet_parts.append(f"category={vetter['escalationCategory']}")
        if vetter.get("vettedBy"):
            vet_parts.append(f"by={vetter['vettedBy']}")
        lines.extend(["", f"## Auto-Vetter ({', '.join(vet_parts) or 'escalated'})"])
        if vetter.get("whyNotDecided"):
            lines.append(str(vetter["whyNotDecided"]).strip()[:3000])

    choices = ctx.get("choices") if isinstance(ctx.get("choices"), list) else []
    if choices:
        lines.extend(["", "## Available Choices"])
        for c in choices:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("choice_id") or c.get("id") or "").strip()
            clabel = str(c.get("label") or cid).strip()
            cact = str(c.get("action") or "").strip()
            cons = str(c.get("consequence") or "").strip()
            rec_tag = " *(Recommended)*" if c.get("recommended") else ""
            act_tag = f" [action={cact}]" if cact else ""
            lines.append(f"- `{cid}`: **{clabel}**{rec_tag}{act_tag}" + (f" — {cons}" if cons else ""))

    actions = ctx.get("actions") if isinstance(ctx.get("actions"), list) else []
    if actions:
        lines.extend(["", "## Card Actions"])
        for a in actions:
            if not isinstance(a, dict) or not a.get("id"):
                continue
            aid = str(a.get("id")).strip()
            alabel = str(a.get("label") or aid).strip()
            akind = str(a.get("kind") or "").strip()
            lines.append(f"- `{aid}` ({akind}): **{alabel}**")

    peek_msgs = extra_peek_messages if isinstance(extra_peek_messages, list) else []
    if peek_msgs:
        lines.extend(["", "## Recent Worker / Session Messages"])
        for m in peek_msgs[-6:]:
            if not isinstance(m, dict):
                continue
            mrole = str(m.get("role") or "assistant").upper()
            mcontent = str(m.get("content") or m.get("text") or "").strip()
            if mcontent:
                lines.append(f"**{mrole}**: {mcontent[:1200]}")

    # Build exact shell-safe resolution commands
    cmd_lines: list[str] = []
    if kind == "ask" and (ask_id or card_id):
        target_sess = session_id or (f"card:{card_id}" if card_id else "inbox")
        id_flags = []
        if ask_id:
            id_flags.append(f"--ask-id {shlex.quote(ask_id)}")
        if card_id:
            id_flags.append(f"--card-id {shlex.quote(card_id)}")
        base_decide = f"hermes inbox decide --session {shlex.quote(target_sess)} {' '.join(id_flags)}".strip()
        for c in choices:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("choice_id") or c.get("id") or "").strip()
            clabel = str(c.get("label") or cid).strip()
            cact = str(c.get("action") or "").strip()
            if not cid:
                continue
            act_flag = f" --choice-action {shlex.quote(cact)}" if cact else ""
            cmd_lines.append(
                f"# Choice '{clabel}':\n"
                f"{base_decide} --choice-id {shlex.quote(cid)}{act_flag} --answer {shlex.quote(clabel)}"
            )
        if not choices and rec.get("id") and rec.get("id") != "open_nuance":
            rcid = str(rec.get("choice_id") or rec.get("id")).strip()
            ract = str(rec.get("action") or "").strip()
            rlabel = str(rec.get("label") or rcid).strip()
            act_flag = f" --choice-action {shlex.quote(ract)}" if ract else ""
            cmd_lines.append(
                f"# Recommended '{rlabel}':\n"
                f"{base_decide} --choice-id {shlex.quote(rcid)}{act_flag} --answer {shlex.quote(rlabel)}"
            )
        cmd_lines.append(
            f"# Custom nuance / guidance answer:\n"
            f"{base_decide} --choice-id answer --choice-action answer --answer \"<David's exact instruction>\""
        )
        if card_id:
            cmd_lines.append(
                f"# Direct card hold action (release | retry | archive | undefer):\n"
                f"hermes inbox card-action --card-id {shlex.quote(card_id)} --action release --note \"<optional note>\""
            )
    elif kind == "inbox" and inbox_sid:
        q_sid = shlex.quote(inbox_sid)
        q_tkey = shlex.quote(target_key or f"inbox:{inbox_sid}")
        for a in actions:
            if not isinstance(a, dict) or not a.get("id") or a.get("id") == "archive":
                continue
            aid = str(a["id"]).strip()
            alabel = str(a.get("label") or aid).strip()
            akind = str(a.get("kind") or "").strip()
            needs_in = bool(a.get("input"))
            in_flag = " --input \"<value>\"" if needs_in else ""
            if akind == "prompt":
                cmd_lines.append(
                    f"# Action '{alabel}' (submits prompt in card session via Desktop):\n"
                    f"hermes inbox discuss-dispatch --target-key {q_tkey} --action {shlex.quote(aid)}{in_flag}"
                )
            else:
                cmd_lines.append(f"# Action '{alabel}':\nhermes inbox act {q_sid} {shlex.quote(aid)}{in_flag}")
        cmd_lines.append(
            f"# Revise / steer card options in-place (keeps card open in Inbox):\n"
            f"hermes inbox discuss-dispatch --target-key {q_tkey} --action __riff__ --input \"<instruction>\""
        )
        cmd_lines.append(f"# Archive / dismiss item:\nhermes inbox archive {q_sid}")
    elif kind == "social_session" and session_id:
        q_tkey = shlex.quote(target_key or f"social:{session_id}")
        cmd_lines.append(
            f"# Steer social draft in-place:\n"
            f"hermes inbox discuss-dispatch --target-key {q_tkey} --action __riff__ --input \"<instruction>\""
        )

    if cmd_lines:
        lines.extend([
            "",
            "## Resolution CLI Commands (ONLY run when David explicitly asks you to resolve/act)",
            "```sh",
            "\n\n".join(cmd_lines),
            "```",
        ])

    return "\n".join(lines)


def _set_title(db, sid: str, title: str) -> None:
    for n in range(1, 50):
        candidate = title if n == 1 else f"{title} ({n})"
        try:
            db.set_session_title(sid, candidate)
            return
        except ValueError:
            continue


def _do_it_line(accept_prompt: str, prompt_label: Optional[str]) -> str:
    """With a short label the full prompt stays out of the card (Do it still sends all of it)."""
    return f"**Do it:** {prompt_label}" if prompt_label else f"**Proposed:** {accept_prompt}"


def _post_text(title: str, body: str, accept_prompt: str, poster: Optional[str],
               prompt_label: Optional[str] = None) -> str:
    parts = [f"**{title}**"]
    if body:
        parts.append(body)
    parts.append(_do_it_line(accept_prompt, prompt_label))
    if prompt_label:
        parts.append(f"_From {poster or 'Hermes'}. Reply to adjust it, or archive to dismiss._")
        return "\n\n".join(parts)
    parts.append(f"_Inbox message{f' from {poster}' if poster else ''}. Press **Do it** to run the "
                 "proposal, reply to adjust it, or archive to dismiss._")
    return "\n\n".join(parts)


def _update_text(body: str, accept_prompt: str, now: float, prompt_label: Optional[str] = None) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    parts = [f"**Update {stamp}**"]
    if body:
        parts.append(body)
    parts.append(_do_it_line(accept_prompt, prompt_label))
    return "\n\n".join(parts)


# ── typed cards ─────────────────────────────────────────────────────────────
def item_type(item: dict[str, Any]) -> dict[str, Any]:
    """The card's type snapshot; legacy rows (no snapshot) are the built-in default type."""
    raw = item.get("actions_json")
    if raw:
        try:
            snap = json.loads(raw)
            if isinstance(snap, dict) and isinstance(snap.get("actions"), list):
                return snap
        except ValueError:
            pass
    ct = types_module()
    return ct.snapshot(ct.validate(dict(ct.DEFAULT)))


def item_fields(item: dict[str, Any]) -> dict[str, str]:
    try:
        f = json.loads(item.get("fields_json") or "{}")
        return f if isinstance(f, dict) else {}
    except ValueError:
        return {}


def _item_recommendation(item: dict[str, Any], snap: dict[str, Any], fields: dict[str, str]) -> dict[str, str]:
    actions = snap.get("actions") or []
    rec_act_id = str(fields.get("recommended_action") or snap.get("recommended_action") or "").strip()
    picked: Optional[dict[str, Any]] = None
    if rec_act_id:
        picked = next((a for a in actions if a.get("id") == rec_act_id), None)
    if picked is None:
        picked = next((a for a in actions if a.get("style") == "primary"), None)
    if picked is None and actions:
        picked = actions[0]
    if picked is None:
        picked = {"id": "do_it", "label": "Do it"}

    rec_id = str(picked.get("id") or "do_it").strip() or "do_it"
    rec_label = str(picked.get("label") or rec_id).strip() or "Do it"

    ask_obj: dict[str, Any] = {}
    raw_ask = item.get("ask_json")
    if isinstance(raw_ask, str) and raw_ask.strip():
        try:
            parsed_ask = json.loads(raw_ask)
            if isinstance(parsed_ask, dict):
                ask_obj = parsed_ask
        except ValueError:
            ask_obj = {}
    elif isinstance(item.get("ask"), dict):
        ask_obj = item["ask"]

    explicit_why = str(
        fields.get("recommendation_why")
        or fields.get("recommended_reason")
        or fields.get("why")
        or ask_obj.get("recommendation_reason")
        or ""
    ).strip()
    angle = str(fields.get("option_1_angle") or "").strip()
    grounding = str(fields.get("grounding") or "").strip()
    summary = str(fields.get("summary") or "").strip()
    ask_why_human = str(ask_obj.get("why_human") or "").strip()
    ask_action = str(ask_obj.get("action") or "").strip()

    if explicit_why:
        why = explicit_why[:300]
    elif angle and grounding:
        why = f"{angle} — {grounding}"[:300]
    elif grounding:
        why = grounding[:300]
    elif angle:
        why = f"Recommended angle: {angle}"[:300]
    elif summary:
        why = summary[:300]
    elif ask_why_human:
        why = ask_why_human[:300]
    elif ask_action:
        why = ask_action[:300]
    else:
        tname = str(item.get("type") or snap.get("name") or "default").strip().lower()
        type_label = str(snap.get("label") or tname or "Proposal").strip()
        if tname.startswith(("x-reply", "bsky-reply", "bluesky-reply", "slack-reply")):
            target = str(fields.get("author") or fields.get("channel") or "").strip()
            why = f"Send the drafted reply{f' to {target}' if target else ''} once you confirm tone and accuracy."
        elif tname.startswith(("x-post-thread", "bsky-thread", "bluesky-thread")):
            why = "Publish the drafted thread after reviewing sequence and phrasing."
        elif tname.startswith(("x-", "bsky-", "bluesky-", "social-")):
            slot = str(fields.get("slot") or "").strip()
            why = f"Approve this {type_label} draft{f' ({slot})' if slot else ''} for publication."
        elif tname.startswith("selfheal") or str(item.get("poster") or "").strip().lower() == "self-heal":
            fp = str(fields.get("fp") or "").strip()
            why = f"Queue the self-heal repair card{f' ({fp})' if fp else ''} so an agent fixes this defect."
        else:
            ap = " ".join(str(item.get("accept_prompt") or "").split())[:200]
            ttl = " ".join(str(item.get("title") or "").split())[:140]
            if ap and tname == "default":
                why = f"Run proposed action: {ap}"
            elif ttl:
                why = f"{rec_label} for {type_label}: {ttl}"
            else:
                why = f"{rec_label} on this {type_label} item."

    return {"id": rec_id, "label": rec_label, "why": why}


def public_item(item: dict[str, Any]) -> dict[str, Any]:
    """REST/tool view: adds ``type``, ``type_label``, ``fields``, ``actions`` (Archive excluded:
    every card has it), ``field_specs``, riff state, and ``recommended``; drops raw json columns."""
    out = {k: v for k, v in item.items() if k not in ("fields_json", "actions_json")}
    snap = item_type(item)
    out["type"] = item.get("type") or "default"
    out["type_label"] = snap.get("label") or out["type"]
    out["fields"] = item_fields(item)
    out["field_specs"] = snap.get("fields") or {}
    out["actions"] = snap["actions"]
    out["riff_count"] = int(item.get("riff_count") or 0)
    out["last_riff_prompt"] = item.get("last_riff_prompt")
    out["last_riff_at"] = item.get("last_riff_at")
    out["recommended"] = _item_recommendation(item, snap, out["fields"])
    return out


def _previews(snap: dict[str, Any], fields: dict[str, str]) -> list[str]:
    out = []
    for name, spec in (snap.get("fields") or {}).items():
        if not spec.get("preview") or name not in fields:
            continue
        val = fields[name]
        quoted = "\n".join("> " + ln if ln else ">" for ln in val.splitlines() or [""])
        mx = spec.get("max")
        count = f"{len(val)}/{mx} chars" if mx else f"{len(val)} chars"
        out.append(f"{quoted}\n\n_{spec.get('label') or name}: {count}_")
    return out


def _actions_line(snap: dict[str, Any], poster: Optional[str]) -> str:
    labels = [f"**{a['label']}**" for a in snap["actions"]] + ["**Archive**"]
    return (f"_{snap.get('label') or snap['name']}{f' from {poster}' if poster else ''}. "
            f"Actions: {', '.join(labels)}._")


def social_thread(fields: dict[str, str]) -> Optional[list]:
    """The card's structured conversation (``thread`` field: JSON list of turns), or None.
    A card with one is drawn by the Desktop ``::social-card`` directive."""
    raw = (fields or {}).get("thread")
    if not raw:
        return None
    try:
        turns = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(turns, list) or not turns or not all(
            isinstance(t, dict) and isinstance(t.get("text"), str) for t in turns):
        return None
    return turns


_SOCIAL_CARD_RE = re.compile(
    r"\A(?P<head>.*?)\n\n::social-card(?:\{session=\"[A-Za-z0-9_.:-]+\"\})?\n\n"
    r"<!-- social-card:text\n(?P<plain>.*)\n-->\Z", re.S)


def _escape_comment_text(text: str) -> str:
    # One extra space after "--" before ">" and after "<" before "!--": the result never holds "-->" or "<!--"
    # (so it cannot close the hidden comment), and it is injective, so plain_message_text can undo it exactly.
    return re.sub(r"<( *)!--", r"< \1!--", re.sub(r"--( *)>", r"-- \1>", text))


def _unescape_comment_text(text: str) -> str:
    return re.sub(r"< ( *)!--", r"<\1!--", re.sub(r"-- ( *)>", r"--\1>", text))


def plain_message_text(content: Optional[str]) -> str:
    """The plain text of a stored Inbox message: what raw readers (scripts reading ``state.db`` messages, e.g. the
    x-reply watcher's readback) should parse. A ``::social-card`` message (see ``_social_card``) is unwrapped and
    its hidden comment unescaped, giving exactly the text the card would have had without a ``thread`` field; any
    other message is returned unchanged. Contract pinned by tests/test_social_card.py (round trip of every render
    path), so a rendering change that breaks raw readers fails Inbox CI."""
    content = content or ""
    m = _SOCIAL_CARD_RE.match(content)
    if not m:
        return content
    return f"{m['head']}\n\n{_unescape_comment_text(m['plain'])}"


def _social_card(head: str, rest: list[str], sid: Optional[str]) -> str:
    """Desktop draws the card from the item's fields; the full plain text stays in the message
    (inside an HTML comment, hidden by the Desktop renderer) for the card's agent, CLI and raw readers.
    Raw readers get it back with ``plain_message_text``."""
    attr = f'{{session="{sid}"}}' if sid and re.fullmatch(r"[A-Za-z0-9_.:-]+", sid) else ""
    plain = _escape_comment_text("\n\n".join(rest))
    return f"{head}\n\n::social-card{attr}\n\n<!-- social-card:text\n{plain}\n-->"


def _typed_post_text(title: str, body: str, poster: Optional[str], snap: dict[str, Any],
                     fields: dict[str, str], sid: Optional[str] = None) -> str:
    parts = [f"**{title}**"]
    if body:
        parts.append(body)
    parts += _previews(snap, fields)
    parts.append(_actions_line(snap, poster))
    if social_thread(fields) is not None:
        return _social_card(parts[0], parts[1:], sid)
    return "\n\n".join(parts)


def _typed_update_text(body: str, snap: dict[str, Any], fields: dict[str, str], now: float,
                       sid: Optional[str] = None) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    parts = [f"**Update {stamp}**"]
    if body:
        parts.append(body)
    parts += _previews(snap, fields)
    if social_thread(fields) is not None:
        return _social_card(parts[0], parts[1:], sid)
    return "\n\n".join(parts)
