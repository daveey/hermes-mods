"""Hermes Inbox store.

An inbox message IS a session: a ``source='desktop'`` row created ``hidden`` (so it stays out
of Recents) whose first message is Hermes's proposal (role=assistant). A namespaced Aurora
Inbox store records which sessions are inbox messages plus their metadata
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
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).with_name("mods_db_errors.py")
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    if _storage_spec is None or _storage_spec.loader is None:
        raise ImportError("cannot load database error types")
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_sys.modules[_storage_name] = storage
    try:
        _storage_spec.loader.exec_module(storage)
    except BaseException:
        _storage_sys.modules.pop(_storage_name, None)
        raise
else:
    storage = _storage_sys.modules[_storage_name]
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


class TaskError(RuntimeError):
    """A ``task`` action could not queue its Kanban card (the inbox card stays open)."""


_AURORA_AFTER = "#after:"
_AURORA_DONE = frozenset({"done", "archived", "cancelled"})
















DISCUSS_SEED_PREFIX = "<!-- hermes-inbox-discuss-seed -->"
MAX_DISCUSS_KEY = 240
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


def _load_mtime_module(path: Path, prefix: str):
    key = f"{prefix}_{int(path.stat().st_mtime_ns)}"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault("_hermes_mods_load_lock", threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, path)
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                prev = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if prev is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = prev
                    raise
                finally:
                    mod.__dict__.pop("_hermes_loading", None)
    return mod


def routing_module():
    """routing.py loaded by path, like card_types.py."""
    return _load_mtime_module(_ROUTING, "_hermes_inbox_routing")


def types_module():
    """card_types.py loaded by path (this module itself is loaded without a package)."""
    return _load_mtime_module(_TYPES, "_hermes_inbox_card_types")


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
            if p.is_dir() and _PROFILE_NAME.match(p.name) and Inbox(home=p).exists():
                out.append((p.name, p))
    return out


def profile_home(root: Path, profile: Optional[str]) -> Path:
    if not profile or profile == "default":
        return Path(root)
    if not _PROFILE_NAME.match(profile):
        raise ValueError(f"bad profile name {profile!r}")
    return Path(root) / "profiles" / profile


def policy_module():
    return _load_mtime_module(Path(__file__).with_name("ask_contract.py"), "_hermes_inbox_policy")


# Aurora-primary rows are dicts from the control plane; the revision token hashes only these stored
# fields (the API adds derived ones such as is_active that change with the clock).
_AURORA_SESSION_KEYS = ("id", "title", "archived", "hidden", "pinned", "last_read_at", "ended_at", "cwd")
_AURORA_MESSAGE_KEYS = ("id", "role", "content", "active")


def _aurora(db) -> bool:
    return getattr(db, "_aurora_primary", False) is True


def _open_cp_sessions(home: Path, *, read_only: bool = False, preflight: bool = True):
    # Admission precedes even importing core. A file path passed to SessionDB
    # would force SQLite on its reader, and a shared default handle could reuse
    # an already-bound local provider. Bind only the explicit CP repositories.
    url, token = Inbox._pg_bridge().config(home)
    adapter = _load_mtime_module(Path(__file__).with_name("cp_sessions.py"), "_hermes_inbox_cp_sessions")
    # Pass preflight only when skipping it, so default callers keep the original call shape.
    extra = {} if preflight else {"preflight": False}
    return adapter.CPSessions(Path(home).resolve(), url, token, read_only=read_only, **extra)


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


def _aurora_move_cwd(db, sid: str, seen: dict, target: str, include_archived: bool) -> int:
    """backfill_social's conditional cwd move without SQL: re-read and compare, then write."""
    now = db.get_session(sid) or {}
    if (now.get("ended_at") != seen.get("ended_at") or now.get("cwd") != seen.get("cwd")
            or (now.get("archived") and not include_archived)):
        return 0
    return 1 if _update_session_cwd(db, sid, target) else 0


# These source modules intentionally share this facade's globals. Inbox is loaded by
# file path (often without sys.modules registration), and callers patch its helpers,
# constants and caches. Ordinary imported mixins would capture a different namespace.
# Keep __file__ pointing here: helper paths and existing caller patches depend on it.
# Compile with the component filename so tracebacks still identify the owning source.
for _component in (
    "store_tasks.py", "store_projection.py", "store_posting.py", "store_policy.py",
    "store_queries.py", "store_actions.py", "store_discussions.py",
):
    _component_path = Path(__file__).with_name(_component)
    exec(compile(_component_path.read_bytes(), str(_component_path), "exec"), globals())
del _component, _component_path


class Inbox(_Posting, _Noise, _Queries, _Actions, _Discussions):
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
        """An Inbox bound to the given profile's CP stores."""
        return cls(home=home, **kw)

    @staticmethod
    def _pg_bridge():
        return _load_mtime_module(Path(__file__).with_name("pg_bridge.py"), "_hermes_inbox_pg_bridge")

    def _side(self):
        return self._pg_bridge().open_connection(self.home)

    def _sessions(self):
        if self._db_factory is not None:
            return self._db_factory()
        return _open_cp_sessions(self.home)

    def _reader(self, *, preflight: bool = True):
        """Use a read-only CP session handle unless a test supplied a factory.

        Only display-only snapshots pass preflight=False (skips the readiness round trip).
        """
        factory = self._read_factory or self._db_factory
        return factory() if factory is not None else _open_cp_sessions(self.home, read_only=True, preflight=preflight)

    @staticmethod
    def _close(db) -> None:
        if not getattr(db, "_inbox_keep_open", False):
            try:
                db.close()
            except Exception:
                pass

    def exists(self) -> bool:
        self._pg_bridge().config(self.home)
        return True

    @contextmanager
    def _atomic(self):
        """Serialize Inbox read-check-writes in Aurora; never open a local database."""
        with _lock:
            remote = self._side()
            db = None
            try:
                db = self._sessions()
                if not _aurora(db):
                    raise storage.OperationalError("Aurora Inbox requires Aurora SessionDB")
                remote.begin()
                yield remote, db
                remote.commit()
            except BaseException:
                remote.rollback()
                raise
            finally:
                remote.close()
                if db is not None:
                    self._close(db)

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
