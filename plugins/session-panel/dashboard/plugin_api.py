"""Session-panel feed API, mounted at /api/plugins/session-panel (see feed.py and ../README.md).

POST /changes {sessions, since, epoch} -> {feed, profile, epoch, rev, reset, bundles}: watch these chats, catch up.
Pushes: `plugin.session-panel.changed` {feed, profile, epoch, prev, rev, bundles | heartbeat} on the gateway stream.
GET /status: the feed's revision, watched chats, failures and last recompute time.

The feed is launch-profile scoped; other profiles return profile_unsupported.
Production starts on the serving process, never by computing on a request.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import errno
import functools
import gzip
import hashlib
import collections
import copy
from contextlib import contextmanager
import importlib.util
import inspect
import json
import logging
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import types
import weakref
from pathlib import Path
from typing import Any, Optional

import anyio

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


_board_db_files = _load_helper_vars(str(Path(__file__).resolve().parents[2] / "kanban_inventory.py"))["board_db_files"]
_AURORA_CP_CACHE = None


def _aurora_cp():
    global _AURORA_CP_CACHE
    if _AURORA_CP_CACHE is None:
        _AURORA_CP_CACHE = _load_helper_vars(str(Path(__file__).resolve().parents[2] / "aurora_cp.py"))
    return _AURORA_CP_CACHE

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response


# Thread lanes (core ``hermes_cli.web_thread_lanes``): this plugin's Desktop-polled reads get their own thread
# budget and a queue deadline (503 + Retry-After, never started) instead of the shared AnyIO pool, which slow
# reads filled for ~2 h on 2026-11-21. A core without lanes keeps the shared pool, as before. [daveey]
try:
    from hermes_cli.web_thread_lanes import run_in_lane as _run_in_lane
except ImportError:  # core before thread lanes
    _run_in_lane = None


async def _on_lane(lane, fn, *args, request=None, deadline=None, **kwargs):
    if _run_in_lane is None:
        return await run_in_threadpool(functools.partial(fn, *args, **kwargs))
    return await _run_in_lane(lane, fn, *args, request=request, deadline=deadline, **kwargs)


# Separate bounded capacity for interactive decision reads/writes/refreshes,
# owned directly by session-panel.
_DECISION_LIMITERS = weakref.WeakKeyDictionary()


async def _on_decision(fn, *args):
    """Admit at most four decision workers per loop; caller cancellation cannot free a running slot."""
    loop = asyncio.get_running_loop()
    gate, runner = _DECISION_LIMITERS.setdefault(loop, (asyncio.BoundedSemaphore(4), anyio.CapacityLimiter(4)))
    try:
        async with asyncio.timeout(0.75):
            await gate.acquire()
    except TimeoutError:
        raise HTTPException(503, 'Decision not started: capacity busy', headers={'Retry-After': '1'})
    work = asyncio.create_task(anyio.to_thread.run_sync(functools.partial(fn, *args), limiter=runner))

    def finished(task):
        gate.release()
        if not task.cancelled():
            task.exception()  # retrieve errors even if the HTTP caller left

    work.add_done_callback(finished)
    return await asyncio.shield(work)


_AURORA_ASKS_LOCK = threading.Lock()
_AURORA_ASKS_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}


def _aurora_asks_module():
    path = Path(__file__).resolve().parents[1] / 'aurora_asks.py'
    key = str(path)
    with _AURORA_ASKS_LOCK:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _AURORA_ASKS_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        name = '_session_panel_aurora_asks_' + hashlib.sha256(key.encode()).hexdigest()[:12]
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        previous = sys.modules.get(name)
        sys.modules[name] = mod
        try:
            exec(compile(path.read_bytes(), str(path), 'exec'), mod.__dict__)
        except BaseException:
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
            raise
        _AURORA_ASKS_CACHE[key] = (stamp, mod)
        return mod


PLUGIN_ID = 'session-panel'
TICK_S = float(os.environ.get('HERMES_SESSION_PANEL_FEED_TICK_S', '1'))
# Run outcomes that count as a failure in a card's "N failures" (not reclaims, rate limits or host reboots).
FAILED_RUN_OUTCOMES = ('crashed', 'spawn_failed', 'oom_killed', 'timed_out', 'gave_up', 'failed', 'signaled')
EVENTS_KEPT = 40   # newest events per card record (heartbeats left out): the park reader needs the newest park and what followed
log = logging.getLogger(PLUGIN_ID)


_FEED_KEY = '_session_panel_feed_core'
_FEED_PATH = Path(__file__).resolve().parent / 'feed.py'
# Process-wide (not per plugin_api generation: a hot reload re-imports this file while the old generation's threads
# may still call their own _load_feed): one lock and a generation counter for loading feed.py.
_LOADER = sys.modules.setdefault('_session_panel_feed_loader', types.ModuleType('_session_panel_feed_loader'))
_LOADER.__dict__.setdefault('lock', threading.Lock())
_LOADER.__dict__.setdefault('generation', 0)
_HANDOFF_PREPARING = globals().get('_HANDOFF_PREPARING', False)
_API_TOKEN = object()
_generation_key = '_session_panel_generation'
if _generation_key not in sys.modules:
    _generation_path = Path(__file__).with_name('generation.py')
    _generation_spec = importlib.util.spec_from_file_location(_generation_key, _generation_path)
    _generation_module = importlib.util.module_from_spec(_generation_spec)
    sys.modules[_generation_key] = _generation_module
    exec(compile(_generation_path.read_bytes(), str(_generation_path), 'exec'), _generation_module.__dict__)
_GENERATIONS = sys.modules[_generation_key]


def _producer_entry(fn):
    @functools.wraps(fn)
    def guarded(*args, **kwargs):
        return _GENERATIONS.invoke(_API_TOKEN, fn.__name__, fn, args, kwargs)
    return guarded


def _home_context_mod():
    path = Path(__file__).with_name('home_context.py')
    key = '_session_panel_home_context_' + hashlib.sha256(path.read_bytes()).hexdigest()
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, '_hermes_loading', False) or not hasattr(mod, 'UnsupportedHomeAdapter'):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, '_hermes_loading', False) or not hasattr(mod, 'UnsupportedHomeAdapter'):
                spec = importlib.util.spec_from_file_location(key, path)
                assert spec is not None and spec.loader is not None
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                prev = sys.modules.get(key)
                sys.modules[key] = mod
                try:
                    exec(compile(path.read_bytes(), str(path), 'exec'), mod.__dict__)
                except BaseException:
                    if prev is None:
                        sys.modules.pop(key, None)
                    else:
                        sys.modules[key] = prev
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
    return mod


def _explicit_home_mod():
    path = Path(__file__).with_name('explicit_home.py')
    key = '_session_panel_explicit_home_' + hashlib.sha256(path.read_bytes()).hexdigest()
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, '_hermes_loading', False) or not hasattr(mod, 'identity'):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, '_hermes_loading', False) or not hasattr(mod, 'identity'):
                spec = importlib.util.spec_from_file_location(key, path)
                assert spec is not None and spec.loader is not None
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                prev = sys.modules.get(key)
                sys.modules[key] = mod
                try:
                    exec(compile(path.read_bytes(), str(path), 'exec'), mod.__dict__)
                except BaseException:
                    if prev is None:
                        sys.modules.pop(key, None)
                    else:
                        sys.modules[key] = prev
                    raise
                finally:
                    mod.__dict__.pop('_hermes_loading', None)
    return mod


def _external_projection():
    """Dormant pre-import selection; never hand over an existing legacy owner."""
    external = getattr(_LOADER, 'external_projection', None)
    if external is not None:
        starting = getattr(_LOADER, 'starting', None)
        legacy = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
        if legacy is not None or (starting is not None and starting.is_alive()):
            raise RuntimeError('external projection conflicts with legacy panel custody')
        if getattr(_LOADER, 'facts_registration', None) is not None:
            raise RuntimeError('external projection conflicts with legacy facts custody')
    return external


def _feed_stamp() -> tuple:
    try:
        st = os.stat(_FEED_PATH)
        lane = _FEED_PATH.with_name('board_lane.py')
        extra = lane.stat() if lane.exists() else None
        facts = _FEED_PATH.with_name('fact_subscription.py')
        facts_stat = facts.stat() if facts.exists() else None
        coordinator = _FEED_PATH.with_name('source_coordinator.py')
        coordinator_stat = coordinator.stat() if coordinator.exists() else None
        return (st.st_ino, st.st_mtime_ns, st.st_size,
                (extra.st_ino, extra.st_mtime_ns, extra.st_size) if extra else None,
                (facts_stat.st_ino, facts_stat.st_mtime_ns, facts_stat.st_size) if facts_stat else None,
                (coordinator_stat.st_ino, coordinator_stat.st_mtime_ns, coordinator_stat.st_size) if coordinator_stat else None)
    except OSError:
        return ()


def _load_feed():
    """feed.py as a module of this process: it holds the process's one feed (PROCESS_FEED), so it outlives plugin
    reloads (plugin_api.py is re-imported; this module is not). When feed.py's bytes change on disk the new code is
    loaded and the running feed handed over: it is stopped and resumed under the new code at once (same epoch and
    revisions). [daveey 2026-11-21] a hot mods-reload re-imported plugin_api.py but kept the old feed.py, so a feed
    fix did not take effect until the backend process restarted."""
    if _external_projection() is not None:
        raise RuntimeError('external projection excludes legacy feed loading')
    if _HANDOFF_PREPARING:
        return _PREPARED_CORE
    if getattr(_LOADER, 'active_api', None) is not None or getattr(_LOADER, 'handoff_pending', False):
        return sys.modules[_FEED_KEY]
    stamp = _feed_stamp()
    old = sys.modules.get(_FEED_KEY)
    # Current, or feed.py unreadable (keep what runs). A module loaded by older code carries no stamp: checked.
    if old is not None and not stamp:
        return old
    restart = False
    with _LOADER.lock:
        old = sys.modules.get(_FEED_KEY)
        if old is not None and not stamp:
            return old
        try:
            source = _FEED_PATH.read_bytes()
        except OSError:
            if old is not None:
                return old
            raise
        lane = _FEED_PATH.with_name('board_lane.py')
        facts = _FEED_PATH.with_name('fact_subscription.py')
        coordinator = _FEED_PATH.with_name('source_coordinator.py')
        digest = hashlib.sha256(source + (lane.read_bytes() if lane.exists() else b'')
                                + (facts.read_bytes() if facts.exists() else b'')
                                + (coordinator.read_bytes() if coordinator.exists() else b'')).hexdigest()
        if old is not None and digest in (getattr(old, 'SOURCE_SHA', None), getattr(old, 'SOURCE_FAILED_SHA', None)):
            old.SOURCE_STAMP = stamp  # touched or rewritten with the same bytes: nothing to load
            return old
        _LOADER.generation += 1
        # Executed under its own name (dataclasses resolve it in sys.modules), so no caller ever sees a half-built
        # module at _FEED_KEY.
        name = f'{_FEED_KEY}_g{_LOADER.generation}'
        spec = importlib.util.spec_from_file_location(name, _FEED_PATH)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        try:
            exec(compile(source, str(_FEED_PATH), 'exec'), mod.__dict__)
        except BaseException:
            sys.modules.pop(name, None)
            if old is None:
                raise
            log.warning('session-panel: feed.py failed to load; keeping the running feed until it changes again',
                        exc_info=True)
            old.SOURCE_STAMP = stamp  # not retried on every call; the next change on disk is
            old.SOURCE_FAILED_SHA = digest
            return old
        mod.SOURCE_STAMP, mod.SOURCE_SHA, mod.RESTART = stamp, digest, feed
        mod.SNAPSHOT_READER_FACTORY = getattr(_LOADER, 'snapshot_reader_factory', None)
        for hook in ('INSTALL_FACTS', 'STOP_FACTS'):
            if old is not None and hasattr(old, hook):
                setattr(mod, hook, getattr(old, hook))
        if old is None:
            sys.modules[_FEED_KEY] = mod
            return mod
        with old.PROCESS_LOCK:
            running = getattr(old, 'PROCESS_FEED', None)
            mod.PROCESS_LOCK = old.PROCESS_LOCK  # one lock for every generation of this process's feed
            mod.PROCESS_FEED = running
            sys.modules[_FEED_KEY] = mod  # swapped under the lock feed() re-checks with
            if getattr(old, '__name__', '').startswith(_FEED_KEY + '_g'):
                sys.modules.pop(old.__name__, None)  # the previous generation's own name: nothing refers to it
            # Any feed found here is of an older class (a reload always makes a new one): hand it over now. A stopped
            # one with no successor was stopped by this plugin's unload during the same reload (loading plugin_api.py
            # means the plugin is being loaded, not disabled), so it is resumed too instead of waiting for a request.
            if running is not None and getattr(running, '_successor', None) is None:
                if getattr(_LOADER, 'facts_registration', None) is not None:
                    _LOADER.facts_transition_pending = True
                running.stopped.set()
                restart = True
    if restart:  # resume it now, not at the next request: pushes and heartbeats continue
        target = _resume_facts_reload if getattr(_LOADER, 'facts_registration', None) is not None else feed
        threading.Thread(target=target, name='session-panel-feed-resume', daemon=True).start()
    return mod


@dataclasses.dataclass
class BoardChanges:
    """Semantic invalidation, preserving each source's board coordinate."""
    sources: dict[tuple[str, str], set[str]] = dataclasses.field(default_factory=dict)
    sessions: set[str] = dataclasses.field(default_factory=set)
    full: bool = False

    def affects(self, held):
        if self.full or held['lineage'] & self.sessions:
            return True
        bundle = held['bundle']
        rows = list(bundle.get('tasks', [])) + list(bundle.get('done', []))
        rows += [dict(rec.get('detail', {}).get('task', {}), board=rec.get('board', 'default'))
                 for rec in bundle.get('cards', {}).values() if isinstance(rec, dict)]
        rows += [dict(id=parent, board=rec.get('board', 'default'))
                 for rec in bundle.get('cards', {}).values() if isinstance(rec, dict)
                 for parent in _diagnostic_refs(rec.get('detail', {}))]
        # Local and replica sources may share a board slug. Keep their cursors
        # and changed IDs separate; conservatively match both against that board's
        # held inputs (legacy chain records don't always retain gateway scope).
        return any(str(row.get('id')) in ids and (row.get('board') or 'default') == board
                   for row in rows for (_path, board), ids in self.sources.items())


# Scopes with no profile-home adapter. Explicit mode refuses these before any ambient resolver.
# Working acquisition (H) implements the former blanket refusals via home-local canonical readers.
EXPLICIT_UNAVAILABLE_SCOPES = frozenset({
    'hub_db',       # hub replica DB: not a profile-home API
    'mail_config',  # mail config path: not a profile-home API
})


class CoreReaders:
    """Feed reads against this gateway's own boards and state.db, read-only (query_only). Each thread has its own
    connections (the feed thread and catch-up request threads read concurrently); a connection is reopened when its
    file was replaced (another inode) and dropped when the file is gone."""

    source_contract = 'current-core'

    def __init__(self, state_db: Optional[Path] = None, *, home_context=None, installation=None):
        if home_context is not None and state_db is not None:
            raise TypeError('state_db is not combined with home_context')
        self._local = threading.local()
        self._boards: list[tuple[str, Path]] = []
        self._boards_at = 0.0
        self._boards_lock = threading.Lock()
        self._aurora_sessions_lock = threading.Lock()
        self._aurora_sessions_cache = collections.OrderedDict()
        self.home_context = home_context
        self.installation = installation
        self._unavailable_lock = threading.Lock()
        self._unavailable_hits: set[str] = set()
        if home_context is not None:
            state_db = Path(home_context.home) / 'state.db'
            self.unavailable_scopes = EXPLICIT_UNAVAILABLE_SCOPES
        else:
            self.unavailable_scopes = frozenset()
            if state_db is None:
                from hermes_constants import get_hermes_home
                state_db = Path(get_hermes_home()) / 'state.db'
        self._state_db = Path(state_db)

    def _explicit_home(self):
        return getattr(self, 'home_context', None)

    def _home_identity(self) -> dict:
        return _explicit_home_mod().identity(self.home_context.home, self.installation)

    def card_scope_for(self, path) -> tuple:
        """(gateway, profile) for a board path under the authorized home. Never card_scope()."""
        ident = self._home_identity()
        return ident.get('gateway'), ident.get('profile')

    def _refuse(self, scope: str):
        with self._unavailable_lock:
            self._unavailable_hits.add(scope)
        raise _home_context_mod().UnsupportedHomeAdapter(scope)

    def cache_identity(self):
        ctx = self._explicit_home()
        if ctx is None:
            return ('legacy', str(self._state_db))
        return ctx.identity

    def require_scope(self, scope: str):
        """Fail closed in explicit mode: call this BEFORE any acquisition that resolves an ambient home or identity.

        Legacy (omitted-context) readers never raise here. The refused scope is recorded so a producer can report
        typed unavailability instead of a generic or empty failure."""
        if scope in getattr(self, 'unavailable_scopes', frozenset()):
            with self._unavailable_lock:
                self._unavailable_hits.add(scope)
            raise _home_context_mod().UnsupportedHomeAdapter(scope)

    @staticmethod
    def is_home_adapter_unavailable(error, scope):
        """Recognize the typed scope refusal, never an error-message lookalike."""
        return (isinstance(error, _home_context_mod().UnsupportedHomeAdapter)
                and error.scope == scope)

    def unavailable_seen(self) -> frozenset:
        with self._unavailable_lock:
            return frozenset(self._unavailable_hits)

    def snapshot_path(self) -> Path:
        ctx = self._explicit_home()
        if ctx is None:
            return _snapshot_path()
        safe = re.sub(r'[^A-Za-z0-9_.-]', '_', f'{FEED_ROLE}-{self._home_identity()["profile"]}-{ctx.namespace()}')
        return ctx.home / 'session-panel' / f'feed-{safe}.json'

    def timing_path(self) -> Path:
        if self._explicit_home() is None:
            return timing_path()
        path = self.snapshot_path()
        return path.with_name('timing-' + path.name)

    def _local_boards(self) -> list[tuple[str, Path]]:
        ctx = self._explicit_home()
        if ctx is None:
            from agent.delegation_context import explicit_board_intent_is_pinned
            from hermes_cli import kanban_db

            pin = os.environ.get('HERMES_KANBAN_DB', '').strip()
            if pin or explicit_board_intent_is_pinned():
                if not pin:
                    return []
                path = Path(pin).expanduser()
                board = os.environ.get('HERMES_KANBAN_BOARD', '').strip() or 'default'
                return [(board, path)] if path.is_file() else []
            default = Path(kanban_db.kanban_home()) / 'kanban.db'
            boards_root = Path(kanban_db.boards_root())
        else:
            self._home_identity()
            default = ctx.home / 'kanban.db'
            boards_root = ctx.home / 'kanban' / 'boards'
            root = ctx.home.resolve()
            if any(not path.resolve().is_relative_to(root) for path in (default, boards_root)):
                self._refuse('outside_home_store')
            if boards_root.is_dir() and any(
                not (child / 'kanban.db').resolve().is_relative_to(root)
                for child in boards_root.iterdir() if child.is_dir()
            ):
                self._refuse('outside_home_store')
        found = [('default', default)] if default.is_file() else []
        found.extend((db.parent.name, db) for db in _board_db_files(boards_root))
        return found

    @staticmethod
    def _env_aurora_primary() -> bool:
        return os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in ('1', 'true', 'yes', 'on')

    @staticmethod
    def _env_aurora_kanban() -> bool:
        return os.environ.get('HERMES_AURORA_KANBAN', '').strip().lower() in ('1', 'true', 'yes', 'on')

    @classmethod
    def _aurora_primary(cls) -> bool:
        try:
            from hermes_cli import aurora_kanban as _ak

            is_prim = getattr(_ak, 'is_primary', None)
            if callable(is_prim):
                return bool(is_prim())
        except Exception:
            pass
        return cls._env_aurora_primary()

    @classmethod
    def _aurora_kanban_active(cls) -> bool:
        try:
            from hermes_cli import aurora_kanban as _ak

            is_prim = getattr(_ak, 'is_primary', None)
            is_enab = getattr(_ak, 'is_enabled', None)
            if callable(is_prim) or callable(is_enab):
                return bool((callable(is_prim) and is_prim()) or (callable(is_enab) and is_enab()))
        except ImportError:
            pass
        except Exception:
            if cls._env_aurora_primary():
                raise
            return False
        return cls._env_aurora_primary() or cls._env_aurora_kanban()

    @staticmethod
    def _is_legacy_kanban_sqlite_path(path: Path) -> bool:
        p = Path(path)
        name = p.name
        if name in ('kanban.db', 'origin-ledger.db', 'origin-work.db', 'hub.db'):
            return True
        if name.endswith('.db') and p.parent.name in ('sync-shadow', 'sync-links'):
            return True
        return False

    # files
    def boards(self) -> list[tuple[str, Path]]:
        if self._explicit_home() is None:
            primary = self._aurora_primary()
            try:
                if self._aurora_kanban_active():
                    return []
            except Exception:
                if primary:
                    log.error('session-panel aurora_kanban boards check failed under HERMES_AURORA_PRIMARY=1', exc_info=True)
                    raise
        with self._boards_lock:
            if not self._boards_at:
                try:
                    self._boards = self._local_boards()
                except ImportError:
                    self._boards = []
                self._boards_at = time.monotonic()
            return list(self._boards)

    def invalidate_inventory(self):
        with self._boards_lock:
            self._boards_at = 0.0

    def board_paths(self) -> list[Path]:
        return list(dict.fromkeys(Path(path) for _, path in self.boards()))

    def files(self) -> list[Path]:
        return [p for p in self.board_paths() if p.exists()]

    def state_db(self) -> Path:
        return self._state_db

    def release(self) -> None:
        """Close this thread's connections (a request thread after its catch-up; the feed thread keeps its own)."""
        for c, _ in (getattr(self._local, 'conns', None) or {}).values():
            try:
                c.close()
            except sqlite3.Error:
                pass
        self._local.conns = {}

    def retire(self) -> None:
        """Close the current thread's connections when retiring the reader."""
        self.release()

    def conn(self, path: Path) -> Optional[sqlite3.Connection]:
        ctx = self._explicit_home()
        if ctx is not None and not Path(path).resolve().is_relative_to(ctx.home.resolve()):
            self._refuse('outside_home_store')
        if ctx is None and self._is_legacy_kanban_sqlite_path(path):
            if self._aurora_kanban_active():
                return None
        try:
            from hermes_cli.aurora_sessions import is_aurora_primary_enabled, is_sqlite_session_db_path
            if ctx is None and is_aurora_primary_enabled() and is_sqlite_session_db_path(path):
                return None
        except Exception:
            pass
        conns = getattr(self._local, 'conns', None)
        if conns is None:
            conns = self._local.conns = {}
        key = str(path)
        try:
            ino = os.stat(path).st_ino
        except OSError:
            old = conns.pop(key, None)
            if old:
                old[0].close()
            return None
        hit = conns.get(key)
        if hit and hit[1] == ino:
            return hit[0]
        if hit:
            hit[0].close()
        try:
            # mode=rw + query_only, never a ro URI: SQLite cannot open a WAL database read-only while its -wal / -shm
            # are absent, and Hermes writers delete them on each last-close checkpoint (tests/test_sqlite_ro_guard.py).
            # mode=rw never creates a missing file; query_only refuses every write.
            c = sqlite3.connect(f'file:{path}?mode=rw', uri=True, timeout=2)
            c.execute('PRAGMA query_only=ON')
            c.row_factory = sqlite3.Row
        except sqlite3.Error:
            return None
        conns[key] = (c, ino)
        return c

    # feed readers
    def stamps(self):
        """One fingerprint per file that moves with every committed write: core's WAL stamp, else (not WAL, no -shm
        yet) the file's and its -wal's mtime and size, so a feed is never deaf to a board in another journal mode."""
        try:
            from hermes_cli.session_list_flight import data_stamp
        except ImportError:
            data_stamp = lambda _p: None

        def stat(p):
            out = []
            for f in (p, Path(f'{p}-wal')):
                try:
                    st = os.stat(f)
                    out.append((st.st_ino, st.st_mtime_ns, st.st_size))
                except OSError:
                    out.append(None)
            return tuple(out)
        targets = list(self.files())
        try:
            from hermes_cli.aurora_sessions import is_aurora_primary_enabled
            if not is_aurora_primary_enabled():
                targets.append(self.state_db())
        except Exception:
            targets.append(self.state_db())
        return tuple((str(p), data_stamp(p) or stat(p)) for p in targets) + self.external_stamps()

    @staticmethod
    def snapshot_modules():
        """Explicit B1 acquisition capability; no production consumer calls it."""
        import importlib
        directory = Path(__file__).resolve().parent
        digest = hashlib.sha256(str(directory).encode() +
                                (directory / 'board_snapshot.py').read_bytes() +
                                (directory / 'board_capture.py').read_bytes() +
                                (directory / 'source_coordinator.py').read_bytes()).hexdigest()
        name = f'_panel_acquisition_{digest}'
        with _LOADER.lock:
            if name not in sys.modules:
                package = types.ModuleType(name)
                package.__path__ = [str(directory)]
                sys.modules[name] = package
                try:
                    for leaf in ('board_snapshot', 'board_capture', 'source_coordinator'):
                        module = _GENERATIONS.compile_module(f'{name}.{leaf}', directory / f'{leaf}.py')
                        setattr(package, leaf, module)
                except BaseException:
                    for key in tuple(sys.modules):
                        if key == name or key.startswith(name + '.'):
                            sys.modules.pop(key, None)
                    raise
            return sys.modules[f'{name}.board_capture']

    @staticmethod
    def snapshot_feed_helpers():
        return _load_feed()

    def capture_local(self, source, prior_part, demands, hints):
        if self._explicit_home() is None:
            self.require_scope('snapshot_capture')
        return self.snapshot_modules().capture_local(self, source, prior_part, demands, hints)

    def capture_external(self, demands, refs, prior_parts, *, hints, raw=None):
        if self._explicit_home() is None:
            self.require_scope('snapshot_capture')
        return self.snapshot_modules().capture_external(self, demands, refs, prior_parts, hints, raw=raw)

    def external_capture(self, held, *, include_inventory=False):
        """The retired external board source contributes no rows."""
        captured = {session: () for session in held}
        return (captured, {}) if include_inventory else captured

    def snapshot_select_external(self, inventory, ids, *, observed_at):
        return {'linked': [], 'done': []}

    @staticmethod
    def _external_refs(held):
        bundle = held.get('bundle') or {}
        rows = list(bundle.get('tasks', ())) + list(bundle.get('done', ()))
        for card_id, record in bundle.get('cards', {}).items():
            task = record.get('detail', {}).get('task', {})
            rows.append({**task, 'id': task.get('id') or card_id,
                         **{key: record[key] for key in ('gateway', 'profile', 'board')
                            if record.get(key)}})
        refs = {}
        for row in rows:
            if row.get('id') in held['refs']:
                refs.setdefault(row['id'], []).append(
                    {key: row.get(key) for key in ('gateway', 'profile', 'board')})
        # Old/restored bundles may lack hydrated scope. Preserve invalidation
        # until hydration supplies it; absence is not proof of another owner.
        for card_id in held['refs']:
            refs.setdefault(card_id, [{}])
        return refs

    @staticmethod
    def _pull_observation(row):
        # canonical hub projections have no source='replica' tag. Only these
        # known producers define synced_at as an observation, not task evidence.
        return row.get('source') == 'replica' or (
            row.get('remote') is True and row.get('via') in ('shepherd', 'origin'))

    @staticmethod
    def external_semantic(captured):
        """Replica pull time is observation metadata, not a changed card.

        Keep stale, executor evidence and every ledger field. The raw capture is
        retained separately so advance_external can carry the actual observation
        into the reducer; dropping its clock would prematurely expire evidence.
        """
        if captured is None:
            return None
        rows = [json.loads(row) for row in captured]
        for row in rows:
            if CoreReaders._pull_observation(row):
                row.pop('synced_at', None)
        return tuple(sorted(json.dumps(row, sort_keys=True, separators=(',', ':')) for row in rows))

    @staticmethod
    def advance_external(bundle, captured):
        """Pure observation carriage; never renew board reads or execution leases."""
        def identity(row):
            # Selection adds source='origin-obligation' to canonical rows. It
            # does not change the observation producer; board replicas do.
            producer = 'replica' if row.get('source') == 'replica' else row.get('via')
            binding = tuple(row.get(k) for k in (
                'origin_gateway', 'origin_profile', 'origin_session', 'binding_id')) if producer == 'origin' else ()
            return tuple(row.get(k) for k in ('gateway', 'profile', 'board', 'id', 'session')) + (producer,) + binding
        rows = [json.loads(row) for row in captured]
        clocks = {identity(row): row['synced_at'] for row in rows
                  if CoreReaders._pull_observation(row) and 'synced_at' in row}
        result = dict(bundle)
        for field in ('tasks', 'done'):
            result[field] = [{**row, 'synced_at': clocks[identity(row)]}
                             if CoreReaders._pull_observation(row) and identity(row) in clocks else row
                             for row in bundle[field]]
        return result

    def external_stamps(self):
        return tuple((str(p), self._stat(p)) for p in self.external_paths())

    def _stamps_of(self, paths):
        try:
            from hermes_cli.session_list_flight import data_stamp
        except ImportError:
            data_stamp = lambda _p: None
        return tuple(data_stamp(p) or self._stat(p) for p in paths)

    def board_changes(self, cursor):
        """A committed local board change conservatively invalidates its readers."""
        previous = cursor or {}
        current = {str(path): self._board_stamp(path) for path in self.files()}
        out = BoardChanges()
        out.full = current != previous
        return out, current

    def changed_cards(self, cursor):
        """({card id: its chat or None} with an event since `cursor`, new cursor). The first call only sets it.
        A file whose events went backwards (replaced) restarts its cursor."""
        cursor = dict(cursor or {})
        changed: dict[str, Optional[str]] = {}
        for path in self.files():
            c = self.conn(path)
            if c is None:
                continue
            key = str(path)
            try:
                top = c.execute('SELECT coalesce(max(id), 0) FROM task_events').fetchone()[0]
                if key not in cursor or top < cursor[key]:
                    cursor[key] = top
                    continue
                # Heartbeats change nothing a bundle shows (the full refresh renews run evidence every FULL_EVERY_S).
                rows = c.execute("SELECT e.id, e.task_id, e.kind, t.session_id FROM task_events e LEFT JOIN tasks t "
                                 "ON t.id = e.task_id WHERE e.id > ? ORDER BY e.id LIMIT 20000", (cursor[key],)).fetchall()
            except sqlite3.Error:
                continue
            for r in rows:
                if r['kind'] != 'heartbeat':
                    changed[str(r['task_id'])] = r['session_id'] or changed.get(str(r['task_id']))
            if rows:
                cursor[key] = rows[-1]['id']
        return changed, cursor

    def _aurora_lineage_for(self, session: str) -> Optional[list[str]]:
        if self._explicit_home() is not None:
            return None
        try:
            from hermes_cli import aurora_sessions as _as
        except ImportError:
            return None
        if not _as.is_aurora_primary_enabled():
            return None
        rows = self._aurora_session_rows([session], include_lineage=True)
        row = (rows or {}).get(session)
        if not isinstance(row, dict):
            return [session]
        lids = row.get('_lineage_ids')
        if isinstance(lids, list) and lids:
            return list(dict.fromkeys([session, *(str(x) for x in lids if x)]))[:50]
        out = [session]
        cur = row.get('parent_session_id')
        while cur and cur not in out and len(out) < 50:
            out.append(str(cur))
            parent_row = _as.get_session(str(cur))
            cur = parent_row.get('parent_session_id') if isinstance(parent_row, dict) else None
        return out

    def lineage(self, session: str) -> list[str]:
        scope = getattr(self._local, 'batch', None)
        if scope is not None and session in scope['lineages']:
            result = scope['lineages'][session]
            if isinstance(result, Exception):
                raise result
            return list(result)
        aurora_lineage = self._aurora_lineage_for(session)
        if aurora_lineage is not None:
            return aurora_lineage
        target = self.state_db()
        with contextlib.ExitStack() as stack:
            # An authorized home must never enter core's ambient provider resolver.
            if self._explicit_home() is None:
                try:
                    from persistence_assembly import open_persistence_reader
                except ImportError:
                    open_persistence_reader = None
                if open_persistence_reader is not None:
                    if not target.is_file():
                        return [session]
                    reader = stack.enter_context(open_persistence_reader(target))
                    return self._walk_parents(session, reader.sessions.get, lambda row: row.parent_session_id)
            conn = self.conn(target)
            if conn is None:
                return [session]

            def lookup(sid):
                return conn.execute('SELECT parent_session_id FROM sessions WHERE id=?', (sid,)).fetchone()

            return self._walk_parents(session, lookup, lambda row: row[0])

    @staticmethod
    def _walk_parents(session, lookup, parent):
        out, cur = [], session
        while cur and cur not in out and len(out) < 50:
            out.append(cur)
            row = lookup(cur)
            cur = parent(row) if row is not None else None
        return out

    @contextmanager
    def batch(self, sessions):
        """Thread/pass-local hydration only. Nothing survives this context or crosses profiles/requests.

        Local creator membership is read once per board and status set for the
        whole pass. Errors are not memoized.
        """
        previous = getattr(self._local, 'batch', None)
        if previous is not None:
            yield
            return
        scope = {'lineages': {}, 'local': {}, 'cards': {}}
        held = getattr(self._local, 'pass_reads', None)
        if held is not None:
            # Inside a feed pass the board files are stamped once per chunk, here, not on every card read; a
            # replaced file drops the pass's shared cards before this chunk reads any.
            stamp = self._file_stamp()
            if held['stamp'] != stamp:
                held['cards'].clear()
                held['stamp'] = stamp
            scope['stamp'] = stamp
        self._local.batch = scope
        try:
            try:
                self._aurora_session_rows(sessions, include_lineage=True)
            except Exception:
                pass
            for s in sessions:
                try:
                    scope['lineages'][s] = self.lineage(s)
                except Exception as e:
                    scope['lineages'][s] = e
            scope['ids'] = list(dict.fromkeys(i for v in scope['lineages'].values()
                                              if isinstance(v, list) for i in v[:50]))
            yield
        finally:
            self._local.batch = previous

    @contextmanager
    def pass_scope(self):
        """One feed pass on this thread: every chunk's `batch` shares the pass's card records, so a card held by
        chats in several chunks is read once a pass, not once a chunk (738 reads for 439 cards in a 71-chat hub
        pass, 2026-11-26). Thread-local, created by the pass and dropped when it ends: never a cross-pass memo.
        The board files are stamped once per chunk (`batch`), and a replaced file clears the shared cards there.
        Content writes during the pass are seen by the next pass, as within one chunk before. [daveey]"""
        if getattr(self._local, 'pass_reads', None) is not None:
            yield
            return
        self._local.pass_reads = {'stamp': None, 'cards': {}}
        try:
            yield
        finally:
            self._local.pass_reads = None

    def _file_stamp(self):
        stamp = []
        for path in self.files():
            try:
                st = os.stat(path)
                stamp.append((str(path), st.st_dev, st.st_ino))
            except FileNotFoundError:
                stamp.append((str(path), None))
        return stamp

    def _batch_scope(self):
        scope = getattr(self._local, 'batch', None)
        if scope is not None:
            # A pass is one bounded snapshot, not a global cache. Content writes are seen by the next tick;
            # unrelated state.db traffic must not discard shared board work. Outside a feed pass replacements
            # invalidate at once; inside one, at the next chunk (`batch` stamps the files, `pass_scope`).
            held = getattr(self._local, 'pass_reads', None)
            stamp = held['stamp'] if held is not None else self._file_stamp()
            if scope.get('stamp') != stamp:
                for name in ('local', 'cards'):
                    scope[name].clear()
                scope.pop('history', None)
                scope.pop('local_failed', None)
                scope['stamp'] = stamp
        return scope

    def _aurora_cp_session_tasks(self, ids, statuses):
        """Fetch session-linked cards directly from Aurora Control Plane HTTP API."""
        cp = _aurora_cp()
        cfg = cp['config'](self._state_db.parent, enable_keys=('HERMES_AURORA_PRIMARY', *cp['DEFAULT_ENABLE_KEYS']))
        if cfg is None:
            return []
        base_url, token = cfg
        status_set = set(statuses)
        include_terminal = bool(status_set & {'done', 'archived', 'cancelled'})
        unique_ids = [str(sid) for sid in ids if sid]
        if not unique_ids:
            return []
        cards_by_sid = None
        if not include_terminal:
            now_m = time.monotonic()
            cached = getattr(self, '_aurora_open_cards_cache', None)
            if cached is not None and cached[0] == base_url and (now_m - cached[1]) < 3.0:
                open_cards = cached[2]
            else:
                open_cards = list(cp['list_cards'](base_url, token, include_terminal=False, limit=500, timeout=5.0))
                self._aurora_open_cards_cache = (base_url, now_m, open_cards)
            if len(open_cards) < 500:
                sid_set = set(unique_ids)
                cards_by_sid = {sid: [] for sid in unique_ids}
                for card in open_cards:
                    osid = str(card.get('owning_session_id') or '')
                    if osid in sid_set:
                        cards_by_sid[osid].append(card)
        out = []
        seen = set()
        for sid in unique_ids:
            card_iter = (
                cards_by_sid[sid]
                if cards_by_sid is not None
                else cp['list_cards'](base_url, token, owning_session_id=sid,
                                      include_terminal=include_terminal, limit=200, timeout=5.0)
            )
            for card in card_iter:
                cid = str(card.get('id') or '')
                if not cid or cid in seen:
                    continue
                if status_set and card.get('status') not in status_set:
                    continue
                seen.add(cid)
                board = str(card.get('board') or 'default')
                row = dict(card)
                row.setdefault('board', board)
                row.setdefault('key', f'{board}/{cid}')
                row.setdefault('session_id', sid)
                row.setdefault('via', 'owner')
                out.append(row)
        return out

    def _session_tasks(self, ids, statuses):
        if self._explicit_home() is not None:
            return self._explicit_session_tasks(ids, statuses)
        primary = self._aurora_primary()
        try:
            from hermes_cli import aurora_kanban as _ak
            is_prim = getattr(_ak, 'is_primary', None)
            is_enab = getattr(_ak, 'is_enabled', None)
            active = (
                bool((callable(is_prim) and is_prim()) or (callable(is_enab) and is_enab()))
                if (callable(is_prim) or callable(is_enab))
                else (primary or self._env_aurora_kanban())
            )
            if active:
                panel_fn = getattr(_ak, 'session_tasks_for_panel', None)
                if callable(panel_fn):
                    return panel_fn(list(ids), tuple(statuses))
                try:
                    return self._aurora_cp_session_tasks(list(ids), tuple(statuses))
                except Exception:
                    if primary:
                        log.error('session-panel aurora_cp _session_tasks failed under HERMES_AURORA_PRIMARY=1 (no SQLite fallback)', exc_info=True)
                        raise
                    log.debug('session-panel aurora_cp _session_tasks failed', exc_info=True)
                    return []
        except ImportError:
            if primary or self._env_aurora_kanban():
                try:
                    return self._aurora_cp_session_tasks(list(ids), tuple(statuses))
                except Exception:
                    if primary:
                        log.error('session-panel aurora_cp _session_tasks failed under HERMES_AURORA_PRIMARY=1 (no SQLite fallback)', exc_info=True)
                        raise
                    log.debug('session-panel aurora_cp _session_tasks failed', exc_info=True)
                    return []
        except Exception:
            if primary:
                log.error('session-panel aurora_kanban _session_tasks failed under HERMES_AURORA_PRIMARY=1 (no SQLite fallback)', exc_info=True)
                raise
            log.debug('session-panel aurora_kanban _session_tasks fallback to SQLite', exc_info=True)
        return self._local_session_tasks(ids, statuses)

    def _explicit_session_tasks(self, ids, statuses):
        return self._local_session_tasks(ids, statuses)

    def local_task_rows(self, conn, board, sessions, statuses):
        """Read current SQLite creator and local TUI membership for display."""
        from hermes_cli.kanban_db import Task

        profile_home = self.state_db().parent
        profile = profile_home.name if profile_home.parent.name == 'profiles' else 'default'
        rows = conn.execute(
            """
            WITH wanted(id) AS (SELECT value FROM json_each(?)),
            membership(task_id, member, role) AS (
                SELECT id, session_id, 0 FROM tasks WHERE session_id IN wanted
                UNION ALL
                SELECT task_id, chat_id, 1 FROM kanban_notify_subs
                WHERE platform = 'tui' AND chat_id IN wanted
                  AND COALESCE(NULLIF(notifier_profile, ''), ?) = ?
            ),
            scoped AS (SELECT task_id, member, min(role) AS role FROM membership GROUP BY task_id, member)
            SELECT tasks.*, scoped.member, scoped.role
            FROM scoped JOIN tasks ON tasks.id = scoped.task_id
            WHERE tasks.status IN (SELECT value FROM json_each(?))
            ORDER BY scoped.role, tasks.created_at, tasks.id, scoped.member
            """,
            (json.dumps(list(sessions)), profile, profile, json.dumps(list(statuses))),
        )
        result = []
        for row in rows:
            task = dataclasses.asdict(Task.from_row(row))
            task.pop('last_heartbeat_at', None)
            result.append({**task, 'board': board, 'key': f'{board}/{row["id"]}',
                           'session': row['member'], 'via': 'subscribed' if row['role'] else 'created',
                           'source': 'local-board'})
        return result

    def _local_session_tasks(self, ids, statuses):
        self.require_scope('local_card_scope')
        requested = set(ids)
        if not requested:
            return []
        scope = self._batch_scope()
        shared_ids = scope['ids'] if scope is not None and requested <= set(scope['ids']) else ids
        result = []
        for slug, path in self.boards():
            conn = self.conn(path)
            if conn is None:
                continue
            cache = scope['local'] if scope is not None and shared_ids is scope['ids'] else {}
            key = (path, tuple(statuses))
            if key not in cache:
                cache[key] = self.local_task_rows(conn, slug, shared_ids, statuses)
            scoped = {}
            for row in cache[key]:
                if row['session'] in requested:
                    scoped.setdefault(row['id'], row)
            result.extend(scoped.values())
        return result

    def _use_direct_aurora_asks(self) -> bool:
        return self._explicit_home() is None

    def _aurora_profile_gateway(self) -> tuple[str, str]:
        home = self.state_db().parent
        profile = home.name if home.parent.name == 'profiles' else 'default'
        gateway = os.environ.get('HERMES_GATEWAY_NAME', '').strip() or 'aurora'
        return profile, gateway

    def _aurora_requests_for_session(self, session, lineage):
        aa = _aurora_asks_module()
        if not aa.is_aurora_cp_configured(home=self.state_db().parent):
            return []
        profile, gateway = self._aurora_profile_gateway()
        return aa.panel_requests(session, lineage, profile=profile, gateway=gateway, home=self.state_db().parent)

    def _aurora_requests_many(self, lineages):
        if not lineages:
            return {}
        aa = _aurora_asks_module()
        if not aa.is_aurora_cp_configured(home=self.state_db().parent):
            return {s: [] for s in lineages}
        profile, gateway = self._aurora_profile_gateway()
        return aa.panel_requests_many(lineages, profile=profile, gateway=gateway, home=self.state_db().parent)

    def _aurora_asks_stamps(self, sessions):
        ids = list(dict.fromkeys(str(s) for s in sessions))
        if not ids:
            return {}
        try:
            by_sid = self._aurora_requests_many({s: [s] for s in ids})
        except Exception:
            return {s: None for s in ids}
        out = {}
        for s in ids:
            reqs = by_sid.get(s)
            if not isinstance(reqs, list):
                out[s] = None
            else:
                out[s] = tuple(
                    (r.get('requestId'), r.get('revision'), r.get('state'), r.get('card_id'))
                    for r in reqs
                )
        return out

    def panel_stamp(self, session):
        return self.panel_stamps([session])[session]

    def panel_stamps(self, sessions):
        """Capture membership, outcome content (not just its clock), and asks."""
        ids = list(dict.fromkeys(str(s) for s in sessions))
        remote = self._aurora_session_rows(ids)
        state = None if remote is not None else self.conn(self.state_db())
        outcomes = {}
        if state is None:
            rows = remote or {}
            members = {s: row.get('parent_session_id') or '' for s, row in rows.items()}
            for s, row in rows.items():
                try:
                    outcomes[s] = json.dumps(self._remote_outcome(row), sort_keys=True,
                                             separators=(',', ':'), allow_nan=False)
                except (TypeError, ValueError):
                    # A failed stamp must enter the decision retry fence. Do
                    # not collapse corrupt input to the valid null stamp.
                    outcomes[s] = None
        else:
            rows = state.execute('SELECT id,parent_session_id FROM sessions '
                                 'WHERE id IN (SELECT value FROM json_each(?))',
                                 (json.dumps(ids),))
            members = {row['id']: row['parent_session_id'] or '' for row in rows}
        direct = self._use_direct_aurora_asks()
        stamps = self._aurora_asks_stamps(ids) if direct else {}
        return {s: (outcomes.get(s), stamps.get(s) if direct else (), members.get(s)) for s in ids}

    def board_stamps(self):
        """Bounded wake hints for board files, including WAL commit visibility."""
        return tuple(self._board_stamp(path) for path in self.files())

    def _board_stamp(self, path):
        # WAL frames can reach the file (and advance mtime/size) before COMMIT
        # publishes them in the wal-index. A stat-only hint can then be consumed
        # by an old read snapshot and never change again when COMMIT returns.
        # Read only the fixed wal-index header, not its lock/read-mark region.
        # This is an invalidation hint, never evidence of rows or authority:
        # acquisition still owns its query-only SQLite transaction and receipt.
        try:
            with Path(f'{path}-shm').open('rb') as stream:
                header = stream.read(48)
        except OSError:
            header = None
        return self._stat(path), header

    def watch_paths(self) -> list[Path]:
        """Every file a bundle is computed from: a write to any of them is what makes a pass due."""
        home = self.state_db().parent
        # Every profile's process checkpoint, as core's process inventory reads them (a write wakes the lane).
        checkpoints = [home / 'processes.json'] + [p / 'processes.json' for p in
            sorted((home / 'profiles').glob('*')) if p.is_dir()]
        return self.board_paths() + [self.state_db()] + checkpoints \
            + self.external_paths()

    def external_paths(self) -> list[Path]:
        return []

    def publication_paths(self):
        return set()

    def watch_directories(self):
        root = self.state_db().parent
        profiles = root / 'profiles'
        roots = [root, profiles]
        ctx = self._explicit_home()
        if ctx is not None or not self._aurora_kanban_active():
            if ctx is None:
                from hermes_cli import kanban_db
                boards = Path(kanban_db.boards_root())
            else:
                boards = ctx.home / 'kanban' / 'boards'
            roots.append(boards)
            if boards.is_dir():
                roots.extend(p for p in boards.iterdir() if p.is_dir())
        if profiles.is_dir():
            roots.extend(p for p in profiles.iterdir() if p.is_dir())
        return roots

    def panel_files_stamp(self):
        """Moves with every committed write to either file `panel_stamps` reads (stat only, nothing opened)."""
        if self._use_direct_aurora_asks():
            return None
        if self._explicit_home() is None:
            try:
                from hermes_cli.aurora_sessions import is_aurora_primary_enabled
                if is_aurora_primary_enabled():
                    return None
            except Exception:
                pass
        try:
            from hermes_cli.session_list_flight import data_stamp
        except ImportError:
            data_stamp = lambda _p: None
        return (data_stamp(self.state_db()) or self._stat(self.state_db()), self.decision_store_stamp())

    @staticmethod
    def _stat(base):
        out = []
        for f in (base, Path(f'{base}-wal')):
            try:
                st = os.stat(f)
                out.append((st.st_ino, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def decision_store_stamp(self):
        """No legacy local decision store; Aurora CP owns asks."""
        return None

    def user_step_requests(self, session, lineage):
        """Read canonical ask/decision requests for one session without reconciling."""
        if self._explicit_home() is not None:
            # Identity alone is not a scoped ask adapter. Never claim healthy
            # emptiness (or consult ambient CP settings) for an explicit home.
            self._refuse('user_steps')
        scope = getattr(self._local, 'batch', None)
        if scope is not None and scope['lineages'].get(session) == lineage:
            if 'request_capture' not in scope:
                groups = {s: ids for s, ids in scope['lineages'].items() if isinstance(ids, list)}
                try:
                    scope['request_capture'] = self._aurora_requests_many(groups)
                except Exception as exc:
                    # Share failure as failure for this pass, never as empty rows;
                    # the next source-admitted pass gets a fresh capture attempt.
                    scope['request_capture'] = exc
            captured = scope['request_capture']
            value = captured if isinstance(captured, Exception) else captured.get(session, [])
            if isinstance(value, Exception):
                raise value
            return copy.deepcopy(value)
        return self._aurora_requests_for_session(session, lineage)

    # The feed admits the producer per chat (inputs that moved), not for every chat on any source write.
    reconcile_scoped = True
    reconcile_min_interval_s = 3.0
    reconcile_safety_s = 30.0

    def reconciliation_stamp(self):
        """Source admission only: action-store writes cannot trigger their producer."""
        return self._stamps_of(self.board_paths() + [self.state_db()] + self.external_paths())

    reconcile_budgeted = True  # reconcile_sources honours a deadline and names the chats it did not reach

    def reconcile_sources(self, sessions, deadline=None):
        """Zero-LLM no-op under Aurora asks; explicit-home mode preserves typed scope refusal."""
        del deadline
        if self._explicit_home() is not None:
            ident = self._home_identity()
            if not ident.get('install_id'):
                self._refuse('user_steps')
            self.reconcile_unreached = list(sessions)
            self.reconcile_timings = []
            return set(self.reconcile_unreached)
        self.reconcile_unreached = []
        self.reconcile_timings = []
        return set()

    def _aurora_session_rows(self, session_ids, *, include_lineage: bool = False):
        """Read only watched sessions; a bounded 3s cache coalesces stamps and decisions.

        Failure propagates to the feed's retry fence rather than becoming deletion.
        Explicit-home readers never consult global Aurora configuration or caches.
        """
        if self._explicit_home() is not None:
            return None
        try:
            from hermes_cli import aurora_sessions as _as
        except ImportError:
            return None
        if not _as.is_aurora_primary_enabled():
            return None
        # Use exactly the identity used by core's HTTP pool, not the asks
        # adapter's different token precedence. Hash credentials, never retain
        # them as cache keys or expose them in a panel stamp.
        profile = self._aurora_profile_gateway()[0]
        identity = (profile, _as.aurora_cp_url(),
                    hashlib.sha256(_as._aurora_cp_token().encode()).digest())
        unique_ids = list(dict.fromkeys(session_ids))
        rows = {}
        missing_ids = []
        with self._aurora_sessions_lock:
            if getattr(self, '_aurora_sessions_identity', None) != identity:
                self._aurora_sessions_cache.clear()
                self._aurora_sessions_identity = identity
            now = time.monotonic()
            for sid in unique_ids:
                cached = self._aurora_sessions_cache.get(sid)
                if cached is not None and now - cached[0] < 3.0:
                    row = cached[1]
                    if include_lineage and isinstance(row, dict) and '_lineage_ids' not in row:
                        missing_ids.append(sid)
                        continue
                    self._aurora_sessions_cache.move_to_end(sid)
                    if row is not None:
                        rows[sid] = copy.deepcopy(row)
                else:
                    missing_ids.append(sid)
            if missing_ids:
                # Current core owns protocol compatibility (including old-server
                # fallback); the panel must never invent a per-session fallback.
                fetched = _as.get_sessions_batch(
                    missing_ids, profile_name=profile, include_lineage=include_lineage)
                if not isinstance(fetched, dict):
                    raise TypeError(f'get_sessions_batch returned {type(fetched).__name__}, expected dict')
                fetched_at = time.monotonic()
                for sid in missing_ids:
                    row = fetched.get(sid)
                    # Defense in depth: a batch response is not authority to
                    # expose a foreign session/profile, even from a stale CP.
                    if row is not None and (not isinstance(row, dict)
                            or row.get('id') != sid
                            or row.get('profile_name') != profile):
                        row = None
                    self._aurora_sessions_cache[sid] = (fetched_at, copy.deepcopy(row))
                    self._aurora_sessions_cache.move_to_end(sid)
                    while len(self._aurora_sessions_cache) > 512:
                        self._aurora_sessions_cache.popitem(last=False)
                    if row is not None:
                        rows[sid] = copy.deepcopy(row)
        return rows

    def _present_sessions(self, sessions):
        """Return known live rows. None means no local or Aurora session reader."""
        aurora = self._aurora_session_rows(sessions)
        if aurora is not None:
            return set(aurora)
        c = self.conn(self.state_db())
        if c is None:
            return None
        return {row[0] for row in c.execute(
            'SELECT id FROM sessions WHERE id IN (SELECT value FROM json_each(?))',
            (json.dumps(list(sessions)),))}

    @staticmethod
    def _remote_outcome(row):
        """A missing outcome is supported; a malformed non-null one is not."""
        value = row.get('outcome') if row is not None else None
        if isinstance(value, str):
            value = json.loads(value)
        if value is not None and not isinstance(value, dict):
            raise TypeError('Aurora session outcome must be an object or null')
        return copy.deepcopy(value)

    def decision_inputs(self, session, lineage):
        """Read current remote outcome and owner-scoped asks for an existing chat."""
        if self._explicit_home() is not None:
            self._refuse('user_steps')
        remote = self._aurora_session_rows([session])
        present = set(remote) if remote is not None else self._present_sessions([session])
        if present is None:
            if self._explicit_home() is not None:
                self._refuse('user_steps')
            if not _aurora_asks_module().is_aurora_cp_configured(home=self.state_db().parent):
                raise RuntimeError('session membership unavailable')
        outcome = self._remote_outcome(remote.get(session)) if remote is not None else None
        requests = self.user_step_requests(session, lineage) if present is None or session in present else []
        return {'outcome_json': outcome, 'requests': requests}

    def decision_inputs_many(self, lineages):
        """Materialize current owner-scoped requests and preserve per-chat errors."""
        if not lineages:
            return {}
        explicit = self._explicit_home() is not None
        if explicit:
            self._refuse('user_steps')
        try:
            remote = self._aurora_session_rows(list(lineages))
            present = set(remote) if remote is not None else self._present_sessions(list(lineages))
        finally:
            self.release()
        if present is None:
            if explicit:
                self._refuse('user_steps')
            if not _aurora_asks_module().is_aurora_cp_configured(home=self.state_db().parent):
                raise RuntimeError('session membership unavailable')
        scopes = {s: ids for s, ids in lineages.items() if present is None or s in present}
        requests = self._aurora_requests_many(scopes) if scopes and not explicit else {}
        result = {}
        for session in lineages:
            try:
                outcome = self._remote_outcome(remote.get(session)) if remote is not None else None
                value = requests.get(session, [])
                if isinstance(value, Exception):
                    raise value
                result[session] = {'outcome_json': outcome, 'requests': copy.deepcopy(value)}
            except Exception as exc:
                result[session] = exc
        return result

    @staticmethod
    def _panel_input_module():
        path = Path(__file__).resolve().parents[1] / 'inputs.py'
        spec = importlib.util.spec_from_file_location('_session_panel_inputs', path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        with _AURORA_ASKS_LOCK:
            prev = sys.modules.get(spec.name)
            sys.modules[spec.name] = mod
            try:
                exec(compile(path.read_bytes(), str(path), 'exec'), mod.__dict__)
            except BaseException:
                if prev is None:
                    sys.modules.pop(spec.name, None)
                else:
                    sys.modules[spec.name] = prev
                raise
        return mod

    def runtime_stamp(self):
        return None

    def runtime_fingerprints(self, lineages):
        self.require_scope('panel_runtime_inputs')
        if self._explicit_home() is not None:
            self._refuse('panel_runtime_inputs')
        return dict.fromkeys(lineages)

    def runtime_inputs(self, session, lineage):
        self.require_scope('panel_runtime_inputs')
        if self._explicit_home() is not None:
            self._refuse('panel_runtime_inputs')
        remote = self._aurora_session_rows([session])
        outcome = self._remote_outcome(remote.get(session)) if remote is not None else None
        return {'outcome_json': outcome, 'processes': []}

    def panel_inputs(self, session, lineage):
        if self._explicit_home() is None:
            self.require_scope('panel_runtime_inputs')
        return self._panel_input_module().read(self, session, lineage)

    _DEFAULT_LISTED_STATUSES = ('todo', 'ready', 'running', 'scheduled', 'review', 'blocked', 'triage')

    def linked(self, ids):
        return _calm(self._session_tasks(list(ids)[:50], self._DEFAULT_LISTED_STATUSES))

    def done(self, ids):
        statuses = (*self._DEFAULT_LISTED_STATUSES, 'done', 'archived')
        tasks = _calm(self._session_tasks(list(ids)[:50], statuses))
        if self._explicit_home() is None and self._aurora_kanban_active():
            return tasks
        return self._with_run_stats(tasks)

    def _with_run_stats(self, tasks):
        """Done rows on this gateway's own boards get `run_stats` (duration, runs, dollars); other rows unchanged."""
        try:
            paths = dict(self.boards())
            feed = _load_feed()
            by_board = {}
            for row in tasks:
                if row.get('status') in ('done', 'archived') and row.get('source') != 'origin-history':
                    by_board.setdefault(str(row.get('board') or 'default'), []).append(row)
            copies = {}
            for board, rows in by_board.items():
                path = paths.get(board)
                c = self.conn(Path(path)) if path is not None and Path(path).exists() else None
                if c is not None:
                    # Copies: the listed rows can be core's memoized objects.
                    # Preserve first-match behavior for duplicate IDs without
                    # rescanning the chat's rows for every hydrated result.
                    first = {}
                    for original in rows:
                        key = original.get('id')
                        if not isinstance(key, str):
                            first = None  # legacy noncanonical IDs keep equality-search semantics
                            break
                        first.setdefault(key, original)
                    for row in feed.with_done_run_stats([dict(r) for r in rows], c):
                        original = (first[row.get('id')] if first is not None else
                                    next(r for r in rows if r.get('id') == row.get('id')))
                        copies[id(original)] = row
            tasks = [copies.get(id(row), row) for row in tasks]
        except Exception:
            log.debug('session-panel feed: done run stats unavailable', exc_info=True)
        return tasks

    def card(self, card_id: str, board: str):
        scope = self._batch_scope()
        if scope is None:
            return self._card(card_id, board)
        held = getattr(self._local, 'pass_reads', None)
        cards = held['cards'] if held is not None else scope['cards']
        key = (card_id, board)
        if key not in cards:
            value = self._card(card_id, board)
            if value is None:
                return None  # unavailable/missing is not a pass-wide negative cache
            cards[key] = value
        return copy.deepcopy(cards[key])

    _MAX_CARD_COMMENTS = 10

    @classmethod
    def _trim_card_detail(cls, rec):
        """Bound unused comment history on hydrated card details so high-churn cards do not bloat feed bundles."""
        if not isinstance(rec, dict):
            return rec
        detail = rec.get('detail')
        if not isinstance(detail, dict):
            return rec
        cap = cls._MAX_CARD_COMMENTS
        comments = detail.get('comments')
        if isinstance(comments, list) and len(comments) > cap:
            detail = {**detail, 'comments': comments[-cap:]}
            rec = {**rec, 'detail': detail}
        task_d = detail.get('task')
        if isinstance(task_d, dict) and isinstance(task_d.get('comments'), list) and len(task_d['comments']) > cap:
            task_d = {**task_d, 'comments': task_d['comments'][-cap:]}
            detail = {**detail, 'task': task_d}
            rec = {**rec, 'detail': detail}
        return rec

    def _aurora_cp_card_detail(self, card_id: str, board: str):
        """Fetch slim `{detail, board}` directly from Aurora Control Plane HTTP API when aurora_kanban lacks panel helpers."""
        import urllib.error
        cp = _aurora_cp()
        cfg = cp['config'](self._state_db.parent, enable_keys=('HERMES_AURORA_PRIMARY', *cp['DEFAULT_ENABLE_KEYS']))
        if cfg is None:
            return None
        base_url, token = cfg
        try:
            resp = cp['get_card'](base_url, token, str(card_id), timeout=5.0)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        card = (
            resp.get('card')
            if isinstance(resp, dict) and isinstance(resp.get('card'), dict)
            else (resp if isinstance(resp, dict) and resp.get('id') else None)
        )
        if not isinstance(card, dict) or not card.get('id'):
            return None
        task_d = dict(card)
        resolved_board = str(task_d.get('board') or task_d.get('lane') or board or 'default')
        task_d.setdefault('board', resolved_board)
        raw_deps = (
            task_d.get('dependencies')
            if isinstance(task_d.get('dependencies'), list)
            else (resp.get('dependencies') if isinstance(resp, dict) and isinstance(resp.get('dependencies'), list) else [])
        )
        deps = [
            str(d.get('id') if isinstance(d, dict) else d)
            for d in raw_deps
            if (d.get('id') if isinstance(d, dict) else d)
        ]
        runs = list(resp.get('runs') or task_d.get('runs') or []) if isinstance(resp, dict) else list(task_d.get('runs') or [])
        comments = list(resp.get('comments') or task_d.get('comments') or []) if isinstance(resp, dict) else list(task_d.get('comments') or [])
        if len(comments) > self._MAX_CARD_COMMENTS:
            comments = comments[-self._MAX_CARD_COMMENTS:]
        if isinstance(task_d.get('comments'), list) and len(task_d['comments']) > self._MAX_CARD_COMMENTS:
            task_d['comments'] = task_d['comments'][-self._MAX_CARD_COMMENTS:]
        events = list(resp.get('events') or task_d.get('events') or []) if isinstance(resp, dict) else list(task_d.get('events') or [])
        detail = {
            'task': task_d,
            'runs': runs,
            'comments': comments,
            'events': events,
            'parents': [{'id': d} for d in deps],
            'children': [],
            'attachments': [],
            'links': {'parents': deps, 'children': []},
            'source': 'aurora',
        }
        return {'detail': detail, 'board': resolved_board}

    def _card(self, card_id: str, board: str):
        """A slim `/api/plugins/kanban/tasks/<id>` answer: `{detail, board}`, or None when no board has it."""
        if self._explicit_home() is None:
            primary = self._aurora_primary()
            try:
                from hermes_cli import aurora_kanban as _ak
                is_prim = getattr(_ak, 'is_primary', None)
                is_enab = getattr(_ak, 'is_enabled', None)
                active = (
                    bool((callable(is_prim) and is_prim()) or (callable(is_enab) and is_enab()))
                    if (callable(is_prim) or callable(is_enab))
                    else (primary or self._env_aurora_kanban())
                )
                if active:
                    detail_fn = getattr(_ak, 'session_card_detail_for_panel', None)
                    if callable(detail_fn):
                        return self._trim_card_detail(detail_fn(card_id, board=board or 'default'))
                    return self._aurora_cp_card_detail(card_id, board or 'default')
            except ImportError:
                if primary or self._env_aurora_kanban():
                    try:
                        return self._aurora_cp_card_detail(card_id, board or 'default')
                    except Exception:
                        if primary:
                            log.error('session-panel aurora_cp _card failed under HERMES_AURORA_PRIMARY=1 for %s (no SQLite fallback)', card_id, exc_info=True)
                            raise
                        log.debug('session-panel aurora_cp _card failed for %s', card_id, exc_info=True)
                        return None
            except Exception:
                if primary:
                    log.error('session-panel aurora_kanban _card failed under HERMES_AURORA_PRIMARY=1 for %s (no SQLite fallback)', card_id, exc_info=True)
                    raise
                log.debug('session-panel aurora_kanban _card fallback to SQLite for %s', card_id, exc_info=True)
        paths = dict(self.boards())
        for slug in dict.fromkeys([board or 'default', 'default']):
            path = paths.get(slug)
            if path is None:
                continue
            c = self.conn(Path(path))
            if c is None:
                continue
            try:
                detail = self._detail(c, card_id, slug, False)
            except sqlite3.Error:
                detail = None
            if detail is not None:
                return {'detail': detail, 'board': slug}
        return None

    def _detail(self, c: sqlite3.Connection, card_id: str, board: str, replica: bool,
                *, snapshot_at=None, parent_connection=...):
        if replica:
            return None
        from hermes_cli import kanban_db
        task = kanban_db.get_task(c, card_id)
        if task is None:
            return None
        d = dataclasses.asdict(task)
        # Heartbeats move these every minute without changing anything the chain shows: left out, so a heartbeat
        # alone never re-pushes a bundle (the card rows in `tasks` keep their own activity fields).
        d.pop('last_heartbeat_at', None)
        d['wake_check'] = None
        try:  # core's GET /tasks/<id> adds it (plugins/kanban `_ready_since`): the ready card's "waiting N min"
            row = c.execute('SELECT ready_since FROM tasks WHERE id = ?', (card_id,)).fetchone() \
                if 'ready_since' in _task_columns(c) else None
            d['ready_since'] = row[0] if row else None
        except sqlite3.Error:
            d['ready_since'] = None
        parents = [r[0] for r in c.execute('SELECT parent_id FROM task_links WHERE child_id = ? ORDER BY parent_id', (card_id,))]
        link_tasks = _parent_summaries(c, parents)
        events = [dataclasses.asdict(e) for e in _newest_events(c, card_id)]
        latest = kanban_db.latest_run(c, card_id)
        runs = [dataclasses.asdict(latest)] if latest is not None else []
        for r in runs:
            r.pop('last_heartbeat_at', None)
        # Count of this card's runs that ended in a failure (the panel shows "N failures" beside the run time).
        # Unlike consecutive_failures, an unblock does not reset it. None = the run table could not be read.
        try:
            marks = ','.join('?' for _ in FAILED_RUN_OUTCOMES)
            d['failed_runs'] = int(c.execute(f'SELECT COUNT(*) FROM task_runs WHERE task_id = ? AND outcome IN ({marks})',
                                             (card_id, *FAILED_RUN_OUTCOMES)).fetchone()[0])
        except sqlite3.Error:
            d['failed_runs'] = None
        out = {'task': d, 'events': events, 'runs': runs, 'links': {'parents': parents, 'children': []},
               'link_tasks': link_tasks, 'source': 'live', 'slim': True,
               'queue_unavailable': {'state': 'unavailable', 'reason': 'local_execution_evidence_unavailable'}}
        return out




def _parent_summaries(c, parents):
    """Fresh display fields, not full Task hydration; retain edge order and missing parents."""
    from hermes_cli.kanban_db import _lossy_text

    rows = {}
    # Bound SQL parameters on old SQLite too. No cache: the caller's connection and transaction own freshness.
    for start in range(0, len(parents), 256):
        ids = parents[start:start + 256]
        marks = ','.join('?' for _ in ids)
        rows.update((row['id'], row) for row in c.execute(
            f'SELECT id, title, status FROM tasks WHERE id IN ({marks})', ids))
    return [{key: _lossy_text(rows[pid][key]) for key in ('id', 'title', 'status')}
            for pid in parents if pid in rows]


def _task_columns(c: sqlite3.Connection) -> frozenset:
    return frozenset(column[0] for column in c.execute('SELECT * FROM tasks LIMIT 0').description)


def _newest_events(c: sqlite3.Connection, card_id: str) -> list:
    """The card's newest `EVENTS_KEPT` non-heartbeat events, oldest first (`list_events` order). [daveey]

    SQLite picks them through `idx_events_task(task_id, created_at)`. Reading every event and filtering in Python cost
    the hub backend ~75 thread-seconds a minute (2026-11-22): cards carry up to 9,302 events, most of them
    heartbeats, and each row paid a GIL round trip in a ~190-thread process."""
    from hermes_cli import kanban_db
    sql = ("SELECT * FROM task_events WHERE task_id = ? AND kind != 'heartbeat' "
           "ORDER BY created_at DESC, id DESC LIMIT ?")
    params = (card_id, EVENTS_KEPT)
    rows = c.execute(sql, params).fetchall()
    return [kanban_db.Event.from_row(r) for r in reversed(rows)]


def _calm(rows):
    """Card rows without `last_heartbeat_at`: a heartbeat moves it every minute, the panel never reads it, and it
    would re-push the chat's whole bundle each time."""
    return [{k: v for k, v in r.items() if k != 'last_heartbeat_at'} if isinstance(r, dict) else r for r in rows or []]


def json_safe(v):
    """`v` as plain JSON: non-finite floats become null, unknown types their str(), keys strings."""
    if isinstance(v, float):
        return v if v == v and v not in (float('inf'), float('-inf')) else None
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, dict):
        return {str(k): json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [json_safe(x) for x in v]
    return str(v)


PUSH_MAX_BYTES = 512 * 1024  # a bigger batch is announced by name only: clients fetch it with POST /changes


def push_payload(payload: dict, max_bytes: int = PUSH_MAX_BYTES) -> dict:
    """The frame body for one batch: JSON-safe (a client's JSON.parse would drop a frame with NaN), and within
    `max_bytes`, else `bundles` is replaced by `sessions` (names only)."""
    body = json_safe({'feed': FEED_ID, 'profile': LAUNCH_PROFILE, **payload})
    if len(json.dumps(body)) > max_bytes:
        body['sessions'] = sorted(body.pop('bundles', {}) or {})
        body['bundles'] = {}
    return body


def _emit(payload: dict) -> None:
    from hermes_cli.plugin_events import broadcast_plugin_event
    broadcast_plugin_event(PLUGIN_ID, 'changed', push_payload(payload))


def _emit_with_receipt(payload: dict) -> tuple[bytes, int, int]:
    """Exact post-transform callback custody, labelled server emission only.

    This is not an authenticated client receipt or proof of Desktop presentation.
    The generic callback return, without these exact bytes/clocks, cannot settle
    an acquisition. Invalidation-only emission still requires scoped catch-up.
    """
    from hermes_cli.plugin_events import broadcast_plugin_event
    body = push_payload(payload)
    encoded = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    started = time.monotonic_ns()
    broadcast_plugin_event(PLUGIN_ID, 'changed', body)
    return encoded, started, time.monotonic_ns()


setattr(_emit, 'with_receipt', _emit_with_receipt)


def _launch_profile() -> str:
    """The profile this process serves when no request scopes it: read on a fresh thread (no request context)."""
    out = ['default']

    def read():
        try:
            from hermes_cli.profiles import get_active_profile_name
            out[0] = get_active_profile_name() or 'default'
        except Exception:
            pass
    t = threading.Thread(target=read, daemon=True)
    t.start()
    t.join(5)
    return out[0]


def _request_profile() -> str:
    try:
        from hermes_cli.profiles import get_active_profile_name
        return get_active_profile_name() or 'default'
    except Exception:
        return 'default'


_GLOBAL_FLAGS_WITH_VALUE = {'-p', '--profile'}  # hermes flags before the subcommand that take the next argument


def _feed_role(argv: Optional[list[str]] = None) -> str:
    """Which backend of this host this process is, stable across its restarts: the hermes subcommand (`serve`,
    `dashboard`, ...) and, for a Desktop's ssh-launched backend, that Desktop's slot (the directory of its session
    token file; the token itself changes per launch). Two Desktops on one hub are two roles."""
    args = list(sys.argv[1:] if argv is None else argv)
    sub, i = 'proc', 0
    while i < len(args):
        a = args[i]
        if a in _GLOBAL_FLAGS_WITH_VALUE:
            i += 2
            continue
        if a and not a.startswith('-'):
            sub = a
            break
        i += 1
    slot = ''
    for i, a in enumerate(args):
        if a == '--ssh-session-token-file' and i + 1 < len(args):
            slot = Path(args[i + 1]).parent.name
        elif a.startswith('--ssh-session-token-file='):
            slot = Path(a.split('=', 1)[1]).parent.name
    return re.sub(r'[^A-Za-z0-9_.-]', '_', f'{sub}-{slot}' if slot else sub)[:80]


FEED_ROLE = _feed_role()
# Stable across restarts (not the pid): clients match pushes by it, so a restarted backend's pushes count at once.
FEED_ID = f'{socket.gethostname()}:{FEED_ROLE}'
LAUNCH_PROFILE = _launch_profile()
SNAPSHOT_EVERY_S = 30.0        # a changed feed is saved at most this often (and on stop / exit)
RESTORE_MAX_AGE_S = 15 * 60.0  # an older snapshot starts a new revision space instead
SNAPSHOT_PRUNE_S = 7 * 86400.0  # snapshots of backends not seen for this long are deleted
WARN_EVERY_S = 600.0            # a repeated snapshot warning is logged at most this often
EXIT_SAVE_TIMEOUT_S = 5.0       # the exit save waits at most this long for a push in flight
_CLAIMS = _LOADER.__dict__.setdefault('snapshot_claims', {})  # snapshot path -> this process's claim generation
_WARNED = _LOADER.__dict__.setdefault('snapshot_warned', {})  # warning key -> when last logged


def _warn(key: str, msg: str, *args, exc_info: bool = False) -> None:
    now = time.monotonic()
    if now - _WARNED.get(key, -WARN_EVERY_S) >= WARN_EVERY_S:
        _WARNED[key] = now
        log.warning(msg, *args, exc_info=exc_info)


def timing_path() -> Path:
    """Tick duration and last publish time, readable from a shell without the Desktop session token."""
    return _snapshot_path().with_name('timing-' + _snapshot_path().name)


def _explicit_readers(f):
    """The feed's readers when they carry an explicit home context, else None (legacy ambient paths unchanged)."""
    readers = getattr(f, 'readers', None)
    return readers if getattr(readers, 'home_context', None) is not None else None


def _mkdir_live(path: Path) -> None:
    """mkdir that never resurrects a deleted/tombstoned named profile; only a missing core falls back."""
    try:
        from hermes_constants import mkdir_under_hermes_home
    except ImportError:  # no core on the path (plugin-only test runs)
        path.mkdir(parents=True, exist_ok=True)
        return
    mkdir_under_hermes_home(path)


def write_timing(f, path: Optional[Path] = None) -> bool:
    """Atomically write the feed's wall-clock timing (`Feed.timing`) as JSON. Best effort: never raises."""
    try:
        explicit = _explicit_readers(f)
        path = path or (explicit.timing_path() if explicit is not None else timing_path())
        with f.lock:
            body = {'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'pid': os.getpid(), 'written_at': time.time(),
                    'rev': f.rev, 'watched': len(f.interest), **dict(getattr(f, 'timing', {}))}
        _mkdir_live(path.parent)
        tmp = path.with_name(path.name + f'.{os.getpid()}.{threading.get_ident()}.tmp')
        tmp.write_text(json.dumps(json_safe(body)), encoding='utf-8')
        os.replace(tmp, path)
        return True
    except Exception:
        log.debug('session-panel timing write failed', exc_info=True)
        return False


def _snapshot_path() -> Path:
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except ImportError:  # no core on the path (plugin-only test runs)
        home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes')
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', f'{FEED_ROLE}-{LAUNCH_PROFILE}')
    return home / 'session-panel' / f'feed-{safe}.json'


@contextmanager
def _locked(path: Path, timeout: float = 5.0):
    """An exclusive lock on `path`'s sibling .lock file, across processes (no-op where fcntl is missing)."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    _mkdir_live(path.parent)
    fd = os.open(path.with_name(path.name + '.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'{path} is locked by another process')
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)  # closing releases the flock


def _read_header(path: Path) -> Optional[dict]:
    """A snapshot file is two lines: a small JSON header (who wrote it, its claim generation, which revision) and
    the JSON snapshot."""
    try:
        with path.open('r', encoding='utf-8') as fh:
            head = json.loads(fh.readline())
        return head if isinstance(head, dict) else None
    except Exception:
        return None


def _prune(directory: Path, keep: Path) -> None:
    now = time.time()
    for p in directory.glob('feed-*.json'):
        with contextlib.suppress(OSError):
            if p != keep and now - p.stat().st_mtime > SNAPSHOT_PRUNE_S:
                p.unlink()  # its .lock stays: a process still saving to it keeps its mutual exclusion
    for p in directory.glob('.feed-*.tmp'):
        with contextlib.suppress(OSError):
            if now - p.stat().st_mtime > 86400:
                p.unlink()


def save_snapshot(f, path: Optional[Path] = None, *, claim: bool = False, timeout: Optional[float] = None) -> bool:
    """Write `f`'s snapshot atomically (temp file, owner-only, then replace), under a cross-process lock.
    Ownership is a claim generation in the file, never a clock: a process claims the file when its feed starts
    (`claim`: the generation goes up by one) and from then on saves only while the file still carries its claim.
    So the process a restart replaces, still running for a while, never overwrites its successor's snapshot.
    False when the file has a newer claim, the feed was busy past `timeout`, or the write failed (logged)."""
    tmp = None
    try:
        explicit = _explicit_readers(f)
        path = path or (explicit.snapshot_path() if explicit is not None else _snapshot_path())
        snap = f.snapshot(timeout=timeout)
        if snap is None:
            return False
        snap = json_safe(snap)
        with _locked(path):
            held = _read_header(path) or {}
            # The generation also lives in the .lock file (never pruned): a deleted snapshot does not reset it, so
            # an older process cannot re-take the file from a newer one after it vanished.
            gen_file = path.with_name(path.name + '.lock')
            try:
                lock_gen = int(gen_file.read_text(encoding='utf-8').strip() or 0)
            except (OSError, ValueError):
                lock_gen = 0
            held_gen = max(int(held.get('gen') or 0), lock_gen)
            mine = _CLAIMS.get(str(path))
            if claim or mine is None:
                mine = held_gen + 1  # recorded once it is on disk
            elif held_gen > mine:  # generations only go up, under this lock: a newer process claimed the file
                _warn(f'claimed:{path}', 'session-panel feed: snapshot not saved; a newer process (claim %s, pid %s) '
                      'carries this feed on', held_gen, held.get('owner_pid'))
                return False
            head = {'version': snap['version'], 'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'epoch': snap['epoch'],
                    'rev': snap['rev'], 'saved_at': snap['saved_at'], 'gen': mine, 'owner_pid': os.getpid()}
            tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
            fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)  # chat and card content: owner only
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                fh.write(json.dumps(head, separators=(',', ':')) + '\n' + json.dumps(snap, separators=(',', ':')))
            os.replace(tmp, path)
            tmp = None
            if mine > lock_gen:
                with contextlib.suppress(OSError):
                    gen_file.write_text(str(mine), encoding='utf-8')
            # A claim counts once written. A file that vanished (or never got our claim) is simply written again.
            _CLAIMS[str(path)] = max(mine, _CLAIMS.get(str(path), 0))
        if claim:
            _prune(path.parent, path)
        return True
    except Exception:
        _warn(f'save:{path}', 'session-panel feed: snapshot not saved', exc_info=True)
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
        return False


def load_snapshot(path: Optional[Path] = None, *, now: Optional[float] = None, readers=None) -> Optional[dict]:
    """This backend's last snapshot when it can be carried on: same feed id, profile and epoch in header and body,
    at most RESTORE_MAX_AGE_S old. None otherwise (missing, stale, unreadable, another backend's).
    Explicit-home `readers` select their own home+generation namespace; omitted keeps the ambient path."""
    try:
        explicit = readers if getattr(readers, 'home_context', None) is not None else None
        path = path or (explicit.snapshot_path() if explicit is not None else _snapshot_path())
        head_line, _, body = path.read_text(encoding='utf-8').partition('\n')
        head, snap = json.loads(head_line), json.loads(body)
    except FileNotFoundError:
        return None
    except Exception:
        _warn('load', 'session-panel feed: snapshot unreadable; starting a new revision space', exc_info=True)
        return None
    now = time.time() if now is None else now
    if not (isinstance(head, dict) and isinstance(snap, dict)) or head.get('feed') != FEED_ID \
            or head.get('profile') != LAUNCH_PROFILE or head.get('epoch') != snap.get('epoch'):
        return None
    try:
        if now - float(head.get('saved_at')) > RESTORE_MAX_AGE_S:
            return None
    except (TypeError, ValueError):
        return None
    return snap

@_producer_entry
def feed():
    """The process's one feed, started on first use (its thread ticks every TICK_S until stopped)."""
    if _external_projection() is not None:
        raise RuntimeError('external projection excludes legacy feed startup')
    while True:
        core = _load_feed()
        with core.PROCESS_LOCK:
            if sys.modules.get(_FEED_KEY) is not core:
                continue  # a reload swapped the module (under this same lock) after we loaded it: use the new one
            # Startup/reload callers cannot replace a predecessor still owned by
            # a cutover. Failed joins retain this fence until a later join succeeds.
            if (getattr(_LOADER, 'facts_transition_pending', False)
                    or getattr(_LOADER, 'facts_unloading', False)):
                return core.PROCESS_FEED
            if core.PROCESS_FEED is None or core.PROCESS_FEED.stopped.is_set():
                readers = None if getattr(_LOADER, 'facts_mode', 'legacy') == 'facts' else CoreReaders()
                prev, new = core.PROCESS_FEED, core.Feed(readers, emit=_emit)
                if prev is not None:  # a plugin reload stopped it: carry its revisions on, so clients see no reset
                    try:
                        new.resume(prev)
                    except Exception:
                        # The predecessor owns any failed release/retirement
                        # custody. Keep its held publication; never reset epoch.
                        log.warning('session-panel feed: resume preparation failed; retaining predecessor', exc_info=True)
                        raise
                else:  # this process's first feed: carry on the one its previous process saved
                    snap = load_snapshot()
                    if snap is not None:
                        try:
                            new.restore(snap)
                            log.info('session-panel feed: restored epoch %s at rev %s (%d bundles)',
                                     new.epoch, new.rev, len(new.bundles))
                        except Exception:
                            log.warning('session-panel feed: snapshot not restored; starting a new revision space',
                                        exc_info=True)
                            new = core.Feed(readers, emit=_emit)
                    save_snapshot(new, claim=True)  # claim it now: the process this one replaces no longer saves
                    _save_at_exit()
                if getattr(_LOADER, 'facts_mode', 'legacy') == 'facts':
                    adapter = core.PanelSubscription(new, _LOADER.facts_v1, _LOADER.facts_scope,
                                                     _LOADER.facts_v1.key, demand=_LOADER.facts_handle.demand)
                    new._fact_subscription = adapter
                    new._feed_thread = threading.Thread(target=_run_facts, args=(new, adapter), name='session-panel-facts', daemon=True)
                else:
                    new._feed_thread = threading.Thread(target=_run, args=(new,), name='session-panel-feed', daemon=True)
                readiness = getattr(_LOADER, 'facts_registration', None)
                if readiness is not None:
                    new._facts_readiness = readiness.wake
                    readiness.wake.set()
                core.PROCESS_FEED = new
                new._feed_thread.start()
            if getattr(core.PROCESS_FEED, '_facts_mode', False):
                return core.PROCESS_FEED
            # An older API's saved RESTART may already have resumed a current Feed
            # with only its board thread. Ensure this lane for existing feeds too.
            lane = getattr(core.PROCESS_FEED, '_decision_thread', None)
            if lane is None or not lane.is_alive():
                lane = threading.Thread(target=_run_decisions, args=(core.PROCESS_FEED,),
                                        name='session-panel-decisions', daemon=True)
                core.PROCESS_FEED._decision_thread = lane
                lane.start()
            lane = getattr(core.PROCESS_FEED, '_board_thread', None)
            if lane is None or not lane.is_alive():
                lane = threading.Thread(target=_run_board, args=(core.PROCESS_FEED, core.BoardLane),
                                        name='session-panel-board', daemon=True)
                core.PROCESS_FEED._board_thread = lane
                lane.start()
            # A saved older entry may already own a live capture thread. Do not
            # duplicate it or reset its cursor; repair that lane's capacity service.
            with core.PROCESS_FEED.lock:
                # Registration can still be pending in an older capture thread.
                # Publish the requirement under the same lock used by registration.
                core.PROCESS_FEED._board_service_required = True
                board = getattr(core.PROCESS_FEED, '_board_lane', None)
                if board is not None:
                    board.start_service()
            return core.PROCESS_FEED


class _FactsMount:
    """Exact installation custody for the authorized dashboard mount registry."""
    def __init__(self, installation):
        self.installation = installation

    def close(self):
        lock = _LOADER.__dict__.setdefault('facts_binding_lock', threading.Lock())
        with lock:
            if getattr(_LOADER, 'facts_mount', None) is not self:
                return  # replacement already drained this installation
            _stop_facts()  # failure retains this handle for a retry
            _LOADER.facts_mount = None


@_producer_entry
def bind_facts(ctx):
    """Published dashboard lifecycle hook; ctx is authorized by the core mount."""
    lock = _LOADER.__dict__.setdefault('facts_binding_lock', threading.Lock())
    with lock:
        installation = _install_facts(ctx.facts.v1, ctx.facts.scope, ctx.facts.handle)
        mounted = _FactsMount(installation)
        _LOADER.facts_mount = mounted
        return mounted


@_producer_entry
def install_facts(v1, scope, handle):
    # Binding custody spans close, publication and start. Do not share the mode
    # transition lock: close/report_ready may synchronously invoke that callback.
    lock = _LOADER.__dict__.setdefault('facts_binding_lock', threading.Lock())
    with lock:
        return _install_facts(v1, scope, handle)


def _install_facts(v1, scope, handle):
    """Bind the authorized, host-injected API; only its global latch may switch.

    Called at plugin registration/startup, never from a request. Old cores do not
    call this entry point and continue to use the installed legacy lanes.
    """
    core = _load_feed()
    with core.PROCESS_LOCK:
        if getattr(_LOADER, 'facts_unloading', False):
            raise RuntimeError('panel unload in progress; registration refused')
        _LOADER.facts_binding_token = None
    previous = getattr(_LOADER, 'facts_registration', None)
    if previous is not None:
        previous.close()
        _LOADER.facts_registration = None
    _LOADER.facts_mount = None
    token = object()
    with core.PROCESS_LOCK:
        if getattr(_LOADER, 'facts_unloading', False):
            raise RuntimeError('panel unload in progress; registration refused')
        _LOADER.facts_binding_token = token
        _LOADER.facts_v1, _LOADER.facts_scope = v1, scope
        _LOADER.facts_handle = handle
        _LOADER.facts_ready = None
    registration = None
    try:
        registration = v1.bind_consumer('panel', scope,
                                       lambda mode, generation: _facts_mode_changed(mode, generation, token=token))
        readiness = core.PanelReadiness(v1, scope,
                                       lambda: _warm_facts(v1, scope, handle), start=False)
    except Exception:
        with core.PROCESS_LOCK:
            _LOADER.facts_binding_token = None
        if registration is not None:
            registration.close()
        raise
    readiness.registration = registration
    with core.PROCESS_LOCK:
        accepted = (getattr(_LOADER, 'facts_binding_token', None) is token
                    and not getattr(_LOADER, 'facts_unloading', False))
        if accepted:
            _LOADER.facts_registration = readiness
    if not accepted:
        readiness.close()
        raise RuntimeError('panel registration superseded by unload or replacement')
    if core.PROCESS_FEED is not None:
        core.PROCESS_FEED._facts_readiness = readiness.wake
    try:
        readiness.start()
    except Exception:
        with core.PROCESS_LOCK:
            _LOADER.facts_binding_token = None
            _LOADER.facts_registration = None
        readiness.close()
        raise
    return readiness


@_producer_entry
def stop_facts():
    lock = _LOADER.__dict__.setdefault('facts_binding_lock', threading.Lock())
    with lock:
        return _stop_facts()


def _stop_facts():
    """Unload without releasing predecessor custody before every lane exits."""
    core = _load_feed()
    with core.PROCESS_LOCK:
        _LOADER.facts_unloading = True
        _LOADER.facts_binding_token = None
        _LOADER.facts_transition_pending = True
    # Closing a binding can call back into the lifecycle, so never hold its
    # transition lock while closing. The pending fence already blocks startup.
    previous = getattr(_LOADER, 'facts_registration', None)
    if previous is not None:
        previous.close()
        _LOADER.facts_registration = None
    _LOADER.__dict__.setdefault('facts_transition_lock', threading.Lock())
    with _LOADER.facts_transition_lock:
        f = core.PROCESS_FEED
        if f is not None and not _quiesce(f):
            raise RuntimeError('panel reader did not quiesce; unload refused')
        adapter = getattr(f, '_fact_subscription', None)
        if adapter is not None:
            adapter.close()
        with core.PROCESS_LOCK:
            _LOADER.facts_mode = 'legacy'
            _LOADER.facts_generation = -1
            for name in ('facts_v1', 'facts_scope', 'facts_handle'):
                _LOADER.__dict__.pop(name, None)
            _LOADER.facts_transition_pending = False


def _warm_facts(v1=None, scope=None, handle=None):
    """Background readiness only: no consumer claims readiness for cold panels."""
    if getattr(_LOADER, 'facts_transition_pending', False):
        return False, None
    if v1 is None:
        v1 = getattr(_LOADER, 'facts_v1', None)
        scope = getattr(_LOADER, 'facts_scope', None)
        handle = getattr(_LOADER, 'facts_handle', None)
    if v1 is None:
        return False, None
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    if f is None:
        return False, None  # readiness awaits the real publisher
    with f.lock:
        f._drain()
        sessions = tuple(f.interest)
    snapshot = v1.snapshot(scope)
    ready = True
    now, deadlines = f.clock(), []
    for session in sessions:
        view = snapshot.view('panel_bundle', {'session': session})
        fact = snapshot.get(v1.key(scope, 'ChatWaitingFact', session))
        if fact is not None and fact.valid_until is not None and fact.valid_until > now:
            deadlines.append(fact.valid_until)
        if (not isinstance(view, v1.Ready) or fact is None or fact.health != 'fresh'
                or (fact.valid_until is not None and fact.valid_until <= now)):
            ready = False
            handle.demand('panel_bundle', {'session': session})
    return ready, (max(0.0, min(deadlines) - now) if deadlines else None)


def _quiesce(f, timeout=25.0):
    """Fence and drain all reader custody, including older source generations.

    One deadline includes lock acquisition and every join. Pending constructors
    from older code expose only `installing`, not a joinable thread/event: refuse
    while that flag is held rather than poll or infer release from lane exit.
    Never release another thread's reader, clear its registry, or publish a
    successor here. The caller keeps the transition fence on any refusal.
    """
    end = time.monotonic() + timeout
    f.stopped.set()
    threads, installers, full_calls, unknown_sources = set(), [], set(), []

    def remaining():
        return max(0.0, end - time.monotonic())

    def capture():
        # Feed lanes can finish installing an owner during shutdown. Capture
        # before joining AND after their exit; only then is the owner set final.
        if not f.lock.acquire(timeout=remaining()):
            return False
        try:
            if getattr(f, '_resume_unused_readers', ()):
                # A failed successor preparation retained a reader whose owning
                # thread did not confirm release. Thread exit is not that proof.
                return False
            threads.update(getattr(f, name, None) for name in
                           ('_feed_thread', '_decision_thread', '_board_thread', '_watch_thread'))
            todo = [getattr(f, '_board_lane', None), getattr(f, '_source_coordinator', None)]
        finally:
            f.lock.release()
        seen = set()
        while todo:
            owner = todo.pop()
            if owner is None or id(owner) in seen:
                continue
            seen.add(id(owner))
            lock = getattr(owner, 'lock', getattr(getattr(owner, 'feed', None), 'lock', f.lock))
            if not lock.acquire(timeout=remaining()):
                return False
            try:
                # SourceCoordinator admission uses its own lock, not feed.lock.
                # PendingSourceOwner admission uses its feed's lock. Retirement
                # wrappers keep immutable worker handles after registry removal.
                if hasattr(owner, 'store') and not getattr(owner, 'FULL_CALL_CUSTODY', False):
                    # Old full() callers cannot be discovered retroactively.
                    # Their owner must leave by a natural process replacement;
                    # an empty worker registry is not a safe upgrade boundary.
                    unknown_sources.append(owner)
                if hasattr(owner, 'closed'):
                    if not owner.closed and hasattr(owner, 'store'):
                        # Later retire() clears pending, but resume still owes
                        # this queued work and its original admission age.
                        owner._retired_pending = dict(owner.pending)
                    owner.closed = True
                threads.update(getattr(owner, 'active', {}).values())
                threads.update(getattr(owner, 'acquiring', {}).values())
                threads.update(getattr(owner, 'workers', ()))
                full_calls.update(getattr(owner, 'full_calls', ()))
                threads.add(getattr(owner, 'service_worker', None))
                if getattr(owner, 'pending_install', False):
                    installers.append(owner)
                todo.extend(getattr(owner, 'installers', ()))
                todo.extend(getattr(owner, name, None) for name in ('predecessor', 'parent', 'owner'))
                for name in ('service_stop', 'service_wake'):
                    event = getattr(owner, name, None)
                    if event is not None:
                        event.set()
            finally:
                lock.release()
        return True

    def join():
        for thread in threads:
            if thread is not None and thread is not threading.current_thread():
                thread.join(remaining())
        for released in full_calls:
            if not released.wait(remaining()):
                return False
        return not any(t is not None and t.is_alive() for t in threads)

    if not capture() or not join() or not capture() or not join():
        return False
    return not unknown_sources and not any(getattr(owner, 'installing', False) for owner in installers)


@_producer_entry
def _facts_mode_changed(mode, generation, *, token=None):
    """Off-request latch callback; repeated generations never duplicate lanes."""
    if mode not in ('legacy', 'facts'):
        raise ValueError('unsupported facts mode')
    core = _load_feed()
    _LOADER.__dict__.setdefault('facts_transition_lock', threading.Lock())
    with _LOADER.facts_transition_lock:
        with core.PROCESS_LOCK:
            if token is not None and token is not getattr(_LOADER, 'facts_binding_token', None):
                return  # delayed callback from a closed binding
            if getattr(_LOADER, 'facts_unloading', False):
                return  # stop_facts owns the final drain; close must not restart
            if generation < getattr(_LOADER, 'facts_generation', -1):
                return
            current_mode = getattr(_LOADER, 'facts_mode', 'legacy')
            previous = core.PROCESS_FEED
            if mode == current_mode and (previous is None or not previous.stopped.is_set()):
                _LOADER.facts_generation = generation
                return
            _LOADER.facts_transition_pending = True
        # Do not hold the feed's process lock while joining its workers. Never
        # clear custody or restart on timeout: a reader may still hold a DB pass.
        if previous is not None and not _quiesce(previous):
            raise RuntimeError('panel reader did not quiesce; mode transition refused')
        if previous is not None:
            adapter = getattr(previous, '_fact_subscription', None)
            if adapter is not None:
                adapter.close()
        with core.PROCESS_LOCK:
            _LOADER.facts_mode = mode
            _LOADER.facts_generation = generation
            _LOADER.facts_transition_pending = False
        feed()


def _resume_facts_reload():
    """Reload uses the same quiescence/custody gate as a mode transition."""
    try:
        _facts_mode_changed(getattr(_LOADER, 'facts_mode', 'legacy'),
                            getattr(_LOADER, 'facts_generation', 0))
    except Exception:
        log.warning('session-panel reload held until predecessor quiesces', exc_info=True)
        _LOADER.facts_registration.wake.set()


def _run_facts(f, adapter):
    saved = None
    saved_at = 0.0
    try:
        while not f.stopped.is_set():
            try:
                adapter.step()
                with f.lock:
                    state = (f.rev, frozenset(f.interest))
                if state != saved and time.monotonic() - saved_at >= SNAPSHOT_EVERY_S:
                    saved_at = time.monotonic()
                    if save_snapshot(f):
                        saved = state
            except Exception:
                log.warning('session-panel facts publication failed', exc_info=True)
                with f.lock:
                    sessions = tuple(f.interest)
                adapter._unavailable(sessions, 'fact_subscription_failed')
                adapter._status()
                with adapter.lock:
                    adapter.reset_needed = True
                f.stopped.wait(0.2)
            # Only transport heartbeat / interest expiry; no source retry or
            # reducer scan. Failed source recovery belongs to the shared owner.
            deadlines = [at for at in adapter.deadlines.values() if at is not None]
            delay = min(f.heartbeat_s, max(0.0, min(deadlines) - f.clock())) if deadlines else f.heartbeat_s
            f._wake.wait(delay)
    finally:
        adapter.close()
        if getattr(f, '_successor', None) is None:
            save_snapshot(f)


def stop() -> None:
    """Stop the feed thread (plugin unload / disable)."""
    f = _load_feed().PROCESS_FEED
    if f is not None:
        f.stopped.set()



MIN_PAUSE_S = 0.2
MAX_PAUSE_S = 5.0


def _pause(elapsed: float, tick_s: Optional[float] = None) -> float:
    """How long a loop rests after a pass that took `elapsed` seconds. A pass inside the tick keeps the tick
    period. A slower one rests as long as it ran (at most MAX_PAUSE_S): the old fixed 0.2 s floor turned every
    overrunning pass into a near-continuous loop that took the interpreter from the request threads."""
    tick_s = TICK_S if tick_s is None else tick_s
    return max(MIN_PAUSE_S, tick_s - elapsed, min(elapsed, MAX_PAUSE_S))


DEBOUNCE_S = 0.15        # a write burst is one pass
MIN_GAP_S = 0.5          # under continuous writes, passes start at least this far apart (a waiting reader skips it)
WATCH_REFRESH_S = 20.0   # legacy kqueue inventory recovery; Linux uses topology notifications


class FileWatch:
    """Kernel notification of writes to a set of files: Linux inotify on their directories, kqueue elsewhere.
    Nothing here polls: `wait` sleeps in select until the kernel reports a write (or `timeout`). `ok` is False
    where neither exists; source freshness then remains unavailable, without a DB polling fallback."""
    _IN = 0x2 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800  # plus DELETE_SELF | MOVE_SELF
    _Q_OVERFLOW, _IGNORED = 0x4000, 0x8000   # the kernel dropped events | a watch ended (its directory is gone)

    def __init__(self):
        self.ok, self._fd, self._kq, self._libc = False, -1, None, None
        self.stale = False  # a watch ended under us: the owner re-lists (set_paths) before it sleeps again
        self._dirs: dict[str, int] = {}      # inotify: directory -> watch descriptor
        self._names: dict[int, set] = {}     # inotify: watch descriptor -> file names wanted in it
        self._fds: dict[str, int] = {}       # kqueue: path -> descriptor
        self._file_inodes: dict[str, tuple[int, int]] = {}  # kqueue: wanted file -> (st_dev, st_ino)
        self._seen_missing: set[str] = set()  # kqueue: wanted files observed missing in an earlier arm
        self._wanted: list[str] = []
        self._interrupt_lock = threading.Lock()
        self._interrupt = None
        self.coverage_changed = False
        try:
            if sys.platform.startswith('linux'):
                import ctypes
                self._libc = ctypes.CDLL(None, use_errno=True)
                self._fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
                self.ok = self._fd >= 0
                if self.ok:
                    self._interrupt = socket.socketpair()
                    for sock in self._interrupt:
                        sock.setblocking(False)
            else:
                import select
                if hasattr(select, 'kqueue'):
                    self._kq = select.kqueue()
                    self._interrupt = socket.socketpair()
                    for sock in self._interrupt:
                        sock.setblocking(False)
                    self._kq.control(
                        [select.kevent(self._interrupt[0].fileno(), select.KQ_FILTER_READ, select.KQ_EV_ADD)],
                        0,
                        0,
                    )
                    self.ok = True
        except Exception:
            self.ok = False

    @staticmethod
    def _files(paths) -> list[str]:
        out = []
        for p in paths:
            out += [str(p), f'{p}-wal']
        return list(dict.fromkeys(out))

    def set(self) -> None:
        """Interrupt an idle Linux wait; the watcher alone closes its descriptors."""
        with self._interrupt_lock:
            if self._interrupt is not None:
                try:
                    self._interrupt[1].send(b'!')
                except BlockingIOError:
                    pass  # already readable

    def set_paths(self, paths, *, directories=()) -> None:
        """Watch source files, and entry changes in inventory directories.

        Missing parents are watched through the nearest existing ancestor. The
        next path component's creation immediately rearms coverage; no 20-second
        discovery gap is allowed for a newly created profile or source store.
        """
        files = self._files(paths)
        self._inventory_dirs = {str(p) for p in directories}
        if self._kq is not None:
            self.stale = False
            self._wanted = files
            self._arm()
            return
        want: dict[str, set] = {}
        rearm: dict[str, set] = {}
        for f in files:
            parent, name = Path(f).parent, Path(f).name
            while not parent.is_dir() and parent != parent.parent:
                name, parent = parent.name, parent.parent
                rearm.setdefault(str(parent), set()).add(name)
            want.setdefault(str(parent), set()).add(name)
        for directory in self._inventory_dirs:
            parent = Path(directory)
            if parent.is_dir():
                want.setdefault(str(parent), set()).add('*')
            else:
                name = parent.name
                parent = parent.parent
                while not parent.is_dir() and parent != parent.parent:
                    name, parent = parent.name, parent.parent
                want.setdefault(str(parent), set()).add(name)
                rearm.setdefault(str(parent), set()).add(name)
        # Bind lexical ancestors AND every symlink target's ancestors. Merely
        # resolving the final target misses replacement of an intermediate link.
        guards: dict[str, set] = {}
        # Start from original lexical paths too: collapsing a missing parent
        # above a dangling symlink must not discard its target dependencies.
        pending = list(want) + [str(Path(f).parent) for f in files] + list(self._inventory_dirs)
        seen = set()
        while pending:
            child = Path(os.path.abspath(pending.pop()))
            while child != child.parent and str(child) not in seen:
                seen.add(str(child))
                parent = child.parent
                if child.is_symlink():
                    target = Path(os.readlink(child))
                    pending.append(str(target if target.is_absolute() else parent / target))
                if parent.is_dir():
                    guards.setdefault(str(parent), set()).add(child.name)
                    want.setdefault(str(parent), set())
                child = parent
        self._guards = guards
        self._rearm = rearm
        self.stale = False
        import ctypes
        registered = getattr(self, '_registered_wds', set(self._dirs.values()))
        self._registered_wds = registered
        new_dirs, aliases, names_by_wd = {}, {}, {}
        for d, names in want.items():
            wd = self._libc.inotify_add_watch(self._fd, os.fsencode(d), self._IN)
            if wd < 0:
                err = ctypes.get_errno()
                # A partial registration is never certified. The owner retries
                # topology races; permission/resource failures stay unavailable.
                raise OSError(err, f'inotify_add_watch refused: {os.strerror(err)}', d)
            registered.add(wd)
            old = self._dirs.get(d)
            if old is not None and old != wd:
                self.coverage_changed = True
            new_dirs[d] = wd
            aliases.setdefault(wd, set()).add(d)
            names_by_wd.setdefault(wd, set()).update(names)
        # A descriptor belongs to an inode, not a lexical alias. Removing one
        # alias must not remove a watch retained by another source/guard path.
        for wd in registered - set(new_dirs.values()):
            self._libc.inotify_rm_watch(self._fd, wd)
        self._registered_wds = set(new_dirs.values())
        self._dirs, self._names, self._aliases = new_dirs, names_by_wd, aliases
        self._path_names = want

    def _arm(self) -> set[str]:
        import select
        flags = select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME
        dirs = list(dict.fromkeys([os.path.dirname(f) for f in self._wanted] +
                                  list(getattr(self, '_inventory_dirs', ()))))
        for directory in list(dirs):
            parent = Path(directory)
            while not parent.is_dir() and parent != parent.parent:
                parent = parent.parent
            if str(parent) not in dirs:
                dirs.append(str(parent))
        self._directory_fds = set(dirs)
        wanted_set = set(self._wanted)
        for p in [p for p in list(self._fds) if p not in wanted_set and p not in self._directory_fds]:
            os.close(self._fds.pop(p))
            self._file_inodes.pop(p, None)
        self._seen_missing.intersection_update(wanted_set)
        newly_armed: set[str] = set()
        for p in self._wanted:
            try:
                st = os.stat(p)
                ident = (st.st_dev, st.st_ino)
            except OSError:
                if p in self._fds:
                    os.close(self._fds.pop(p))
                    self.coverage_changed = True
                self._file_inodes.pop(p, None)
                self._seen_missing.add(p)
                continue
            prev_ident = self._file_inodes.get(p)
            if p in self._fds and prev_ident == ident:
                continue
            if prev_ident is not None or p in self._seen_missing:
                self.coverage_changed = True
            self._seen_missing.discard(p)
            if p in self._fds:
                os.close(self._fds.pop(p))
            try:
                fd = os.open(p, getattr(os, 'O_EVTONLY', os.O_RDONLY))
            except OSError:
                self._file_inodes.pop(p, None)
                continue
            self._fds[p] = fd
            self._file_inodes[p] = ident
            self._kq.control([select.kevent(fd, select.KQ_FILTER_VNODE, select.KQ_EV_ADD | select.KQ_EV_CLEAR, flags)], 0, 0)
            newly_armed.add(p)
        for p in dirs:
            if p in self._fds:
                continue
            try:
                fd = os.open(p, getattr(os, 'O_EVTONLY', os.O_RDONLY))
            except OSError:
                continue
            self._fds[p] = fd
            self._kq.control([select.kevent(fd, select.KQ_FILTER_VNODE, select.KQ_EV_ADD | select.KQ_EV_CLEAR, flags)], 0, 0)
        return newly_armed

    def wait(self, timeout: Optional[float]) -> bool:
        """Sleep until a watched file is written; False after `timeout` seconds without one."""
        import math
        import select
        import struct
        # select() rejects valid Linux descriptors >= FD_SETSIZE (usually 1024).
        # Core-backed processes can legitimately exceed that; poll has no such cap.
        poller = None
        if self._kq is None:
            poller = select.poll()
            poller.register(self._fd, select.POLLIN)
            if self._interrupt is not None:
                poller.register(self._interrupt[0], select.POLLIN)
        until = None if timeout is None else time.monotonic() + timeout
        self.changed_paths = set()
        self.source_changed = False
        while True:
            left = None if until is None else max(0.0, until - time.monotonic())
            if self._kq is not None:
                events = self._kq.control(None, 8, left)
                if not events:
                    return False
                int_fd = self._interrupt[0].fileno() if self._interrupt is not None else -1
                if any(e.ident == int_fd and e.filter == select.KQ_FILTER_READ for e in events):
                    try:
                        self._interrupt[0].recv(65536)
                    except BlockingIOError:
                        pass
                    return False
                by_fd = {fd: p for p, fd in self._fds.items()}
                wanted_set = set(self._wanted)
                inv_dirs = getattr(self, '_inventory_dirs', set())
                file_hit = any(by_fd.get(e.ident) in wanted_set for e in events)
                inv_hit = any(by_fd.get(e.ident) in inv_dirs for e in events)
                dir_deleted = any(
                    by_fd.get(e.ident) in self._directory_fds
                    and (e.fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME))
                    for e in events
                )
                gone = [by_fd[e.ident] for e in events if e.ident in by_fd
                        and (e.fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME))]
                for p in gone:
                    os.close(self._fds.pop(p))
                    self._file_inodes.pop(p, None)
                old_dirs = set(self._directory_fds)
                newly_armed = self._arm()
                if set(self._directory_fds) != old_dirs or inv_hit or dir_deleted:
                    self.stale = True
                if file_hit or newly_armed or inv_hit or dir_deleted:
                    self.changed_paths = None  # directory/overflow ambiguity stays legacy
                    self.source_changed = True
                    return True
                continue
            assert poller is not None  # Linux branch; kqueue returned above
            events = poller.poll(None if left is None else math.ceil(left * 1000))
            if not events:
                return False
            if self._interrupt is not None and any(fd == self._interrupt[0].fileno() for fd, _ in events):
                try:
                    self._interrupt[0].recv(65536)
                except BlockingIOError:
                    pass
                return False
            try:
                data = os.read(self._fd, 65536)
            except BlockingIOError:
                continue
            hit, at = False, 0
            while at + 16 <= len(data):
                wd, mask, _cookie, size = struct.unpack_from('iIII', data, at)
                name = data[at + 16:at + 16 + size].split(b'\0', 1)[0]
                at += 16 + size
                if mask & self._Q_OVERFLOW:
                    self.stale = True
                    self.source_changed = True
                    self.changed_paths = None
                    hit = True  # events were dropped: any of ours may be among them
                elif mask & self._IGNORED:
                    if wd in self._names:  # a watched directory went away (not our own rm_watch): its files with it
                        self._names.pop(wd)
                        self._dirs = {d: w for d, w in self._dirs.items() if w != wd}
                        self.stale = hit = self.source_changed = True
                        self.changed_paths = None
                else:
                    decoded = os.fsdecode(name)
                    names = self._names.get(wd, ())
                    entry = mask & (0x40 | 0x80 | 0x100 | 0x200)
                    inventory = '*' in names and entry
                    self.source_changed |= decoded in names
                    parents = getattr(self, '_aliases', {}).get(wd, ())
                    topology = (entry and any(decoded in self._guards.get(p, ()) for p in parents)) or bool(mask & (0x400 | 0x800))
                    if topology:
                        self.stale = hit = self.source_changed = True
                        self.changed_paths = None
                    if inventory or any(decoded in self._rearm.get(p, ()) for p in parents):
                        self.stale = True
                    if self.changed_paths is not None and (decoded in names or inventory):
                        if not parents:
                            self.changed_paths = None
                        else:
                            self.changed_paths.update(Path(p) / decoded for p in parents
                                if decoded in self._path_names[p] or (entry and '*' in self._path_names[p]))
                    hit = hit or decoded in names or bool(inventory)
            if hit:
                return True  # anything else in those directories (logs, locks) is not ours

    def close(self) -> None:
        with self._interrupt_lock:
            if self._interrupt is not None:
                for sock in self._interrupt:
                    sock.close()
                self._interrupt = None
        for fd in [self._fd, *self._fds.values()]:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if self._kq is not None:
            self._kq.close()
        self._fd, self._fds, self.ok = -1, {}, False


def _watch(f, watch: FileWatch, paths) -> None:
    """The feed's one watcher thread: a write to a source file makes a pass due on both lanes."""
    try:
        listed = None
        listed_paths = None

        native = getattr(watch, '_libc', None) is not None
        if getattr(watch, '_interrupt', None) is not None:
            # Publish before checking stop: stop-before-publication is observed
            # by the loop, stop-after-publication makes the descriptor readable.
            f._native_stop = watch

        def rearm():
            nonlocal listed_paths
            readers = f.readers
            invalidate = getattr(readers, 'invalidate_inventory', None)
            roots = getattr(readers, 'watch_directories', None)
            initial = listed_paths
            current = ()
            watch.coverage_changed = False
            # Scan once after coverage is armed as well. Creations before
            # registration are seen by that scan; later ones stay queued in the
            # kernel. A missing checkpoint remains an explicit wanted pathname.
            for _ in range(2 if native else 1):
                while not f.stopped.is_set():
                    if callable(invalidate):
                        invalidate()
                    current = tuple(paths())
                    if initial is None:
                        initial = current
                    try:
                        if callable(roots):
                            watch.set_paths(current, directories=roots())
                        else:
                            watch.set_paths(current)
                        break
                    except OSError as exc:
                        if not native or exc.errno not in (errno.ENOENT, errno.ENOTDIR):
                            raise
                        # Failed coverage, not an idle inventory timer. Retry a
                        # disappearing pathname through its surviving ancestor.
                        f.stopped.wait(.05)
                else:
                    return False
            changed = set(current) != set(initial or ()) or watch.coverage_changed
            listed_paths = current
            return changed

        while not f.stopped.is_set():
            inventory_due = False
            if listed is None or watch.stale or (not native and time.monotonic() - listed >= WATCH_REFRESH_S):
                inventory_due = rearm()
                listed = time.monotonic()
            if f.stopped.is_set():
                break
            deadline = None if native else listed + WATCH_REFRESH_S
            if inventory_due:
                hit = watch.source_changed = True
                watch.changed_paths = None
            else:
                hit = watch.wait(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if hit and not f.stopped.is_set():
                if watch.stale:
                    inventory_changed = rearm()
                    listed = time.monotonic()
                    # Directory inventory hints only rediscover sources. Our own
                    # SQLite sidecars/temp files are not application changes.
                    # Exact source writes, lost coverage and new/removed sources
                    # still own a trailing pass (never clear an existing wake).
                    if not getattr(watch, 'source_changed', True) and not inventory_changed:
                        continue
                with f.lock:
                    f._legacy_wake = True
                    f._wake.set()
                f._decide.set()
                board = getattr(f, '_board', None)
                if board is not None:
                    board.set()
                f.stopped.wait(DEBOUNCE_S)  # one wake per burst; what is written meanwhile wakes the next round
    except Exception:
        log.warning('session-panel feed: file watch failed; source freshness unavailable (no polling)', exc_info=True)
        f._watching = False
    finally:
        watch.close()


def _event_driven(f) -> bool:
    """Start (once per feed) the file watch that replaces the timed loops; False when this feed, its readers or
    this platform cannot be event-driven (the timed loop stays)."""
    with _LOADER.lock:
        state = getattr(f, '_watching', None)
        if state is not None:
            return state
        paths = getattr(f.readers, 'watch_paths', None)
        watch = FileWatch() if callable(paths) and all(hasattr(f, n) for n in ('_wake', '_cold', '_decide', 'beat')) else None
        f._watching = bool(watch is not None and watch.ok)
        if f._watching:
            f._watch_thread = threading.Thread(target=_watch, args=(f, watch, paths), name='session-panel-watch', daemon=True)
            f._watch_thread.start()
        return f._watching


def _mitigation(name: str) -> bool:
    """Reversible urgent mitigation; unset means enabled."""
    return os.environ.get(name, '1').lower() not in ('0', 'false', 'off', 'no')


def _coalesce(f, last_start: float | None) -> None:
    # Called only after demand/events (or an existing retry), never on an idle timer.
    # Do not clear the wake here: arrivals during the run remain a trailing pass.
    if last_start is not None:
        f.stopped.wait(max(0.0, 3.0 - (time.monotonic() - last_start)))


# A full pass recomputes the watched chats whose inputs moved (about 2 s each on a busy host), and a write to any
# source file makes the next one due. Source files are written once or twice a second even when idle, so the feed
# thread ran back to back (41% of a core in the MacBook gateway, 2026-11-23): the 3 s floor above is measured from
# a pass's start and does nothing once a pass outlasts it. After a full pass that took T the next one now rests for
# DUTY_REST_RATIO * T, but never so long that a held bundle would pass its trust window. A bundle's age when the
# next pass replaces it is the pass that read it, the rest, and the next pass: T + rest + T. So the rest is bounded
# by full_every_s - DUTY_TRUST_MARGIN_S - 2T, and a pass of 25 s or more earns none at the default 60 s window.
# This holds for passes of similar length: the margin covers the 3 s floor grid and a next pass up to about 7 s
# longer; a much longer one can show a chat untrusted once, after which its own length earns no rest. Not held: keyed refreshes, a cold reader waiting for its first bundle, a
# pending retry (`_retry` or a deferred reconcile) while its budgeted retry clock is armed (`_recovery_due`), and
# the board and decision lanes. A chat that fails every pass spends its retries and then rests like the others:
# `timing.duty_deferrals` not rising under continuous writes shows a regression of that.
# HERMES_PANEL_DUTY=0 turns the rest off.
DUTY_REST_RATIO = 2.0
DUTY_TRUST_MARGIN_S = 10.0


def _duty_owed(f) -> float:
    """Seconds the next full pass still has to rest after the last one (0 when none is owed)."""
    if not _mitigation('HERMES_PANEL_DUTY'):
        return 0.0
    ended, took = f.__dict__.get('_full_pass', (None, 0.0))
    if ended is None:
        return 0.0
    window = float(getattr(f, 'full_every_s', 60.0))
    rest = min(DUTY_REST_RATIO * took, max(0.0, window - DUTY_TRUST_MARGIN_S - 2 * took))
    return max(0.0, rest - (time.monotonic() - ended))


_RETRY_CLOCKS = ('_admission_retry_at', '_hydrate_retry_at', '_reconcile_retry_at')


def _recovery_due(f) -> bool:
    """True while failed work still has a budgeted retry armed (`Feed._spend` / `Feed._backoff`): that retry
    skips the duty rest. A chat left in `_retry` or `_reconcile_deferred` after its retries ran out has no
    clock armed (`_spend` returns None) and is re-admitted by the next source write like any other chat, so it
    no longer skips the rest. Before, the non-empty set alone did: on the hub four chats whose remote
    reconciliation defers on every pass kept the rest off for the whole process (`duty_deferrals` stayed at 6
    over 100 back-to-back passes of 6-21 s, 2026-11-24)."""
    if not (getattr(f, '_retry', None) or getattr(f, '_reconcile_deferred', None)):
        return False
    return any(getattr(f, name, None) is not None for name in _RETRY_CLOCKS)


def _settle(f, last_start: float) -> None:
    """Before a pass: coalesce demand, without allowing cold readers to bypass the floor."""
    if _mitigation('HERMES_PANEL_COALESCE'):
        _coalesce(f, last_start or None)
    else:
        f._cold.wait(max(DEBOUNCE_S, MIN_GAP_S - (time.monotonic() - last_start)))


def _run_decisions(f) -> None:
    """A blocked board sweep must not delay a recorded decision's status line."""
    # Own current-generation readers: the existing Feed may have been constructed
    # through an older API whose readers do not implement the cheap decision path.
    readers = CoreReaders()
    try:
        first = True
        last = None
        while not f.stopped.is_set():
            started = time.monotonic()
            _event_driven(f)
            if not first:
                # Startup, explicit registration and source events only. A
                # refused watcher must never turn this lane into a poller.
                # Failed reads retry finitely. Only known live processes own a
                # timed kernel re-probe; idle chats remain event-driven.
                deadlines = [at for at in (getattr(f, '_decision_retry_at', None),
                                           getattr(f, '_runtime_retry_at', None)) if at is not None]
                retry_at = min(deadlines) if deadlines else None
                if retry_at is None:
                    f._decide.wait()
                else:
                    f._decide.wait(max(0.0, retry_at - f.clock()))
                    f._decision_retry_at = None  # consumed: the pass re-arms it while a read still fails
                if _mitigation('HERMES_PANEL_COALESCE'):
                    _coalesce(f, last)
                else:
                    f.stopped.wait(max(DEBOUNCE_S, MIN_GAP_S - (time.monotonic() - started)))
            if f.stopped.is_set():
                break
            f._decide.clear()
            first = False
            started = last = time.monotonic()
            try:
                f.refresh_decisions(readers=readers)
            except Exception:
                log.warning('session-panel decision refresh failed', exc_info=True)
            readers.release()  # no connection outlives one pass
    finally:
        readers.release()


def _run_board(f, lane_type) -> None:
    """Source admission stays responsive while reconciliation or another chat blocks."""
    lane = lane_type(f, CoreReaders)
    lane.start_service()
    first = True
    last = None
    try:
        while not f.stopped.is_set():
            if not first:
                at = lane.retry_at()
                f._board.wait(None if at is None else max(0, at - f.clock()))
                if _mitigation('HERMES_PANEL_COALESCE'):
                    _coalesce(f, last)
                else:
                    f.stopped.wait(DEBOUNCE_S)
            if f.stopped.is_set():
                break
            first = False
            last = time.monotonic()
            lane.step()
            write_timing(f)
    finally:
        lane.close()


def _run(f) -> None:
    saved = (None, None)  # (rev, watched chats) last written
    saved_at = 0.0
    try:
        last = 0.0
        _event_driven(f)
        f._cold.set()  # one startup pass, including when notifications are unavailable
        f._wake.set()
        while not f.stopped.is_set():
            # A timeout admits memory-only ageing, never database reads.
            idle = getattr(f, 'idle_wait', None)
            if not f._wake.wait(idle() if callable(idle) else getattr(f, 'heartbeat_s', 20.0)):
                try:
                    f.beat()
                except Exception:
                    log.warning('session-panel feed heartbeat failed', exc_info=True)
                continue
            if f.stopped.is_set():
                break
            _settle(f, last)
            if f.stopped.is_set():
                break
            started = last = time.monotonic()
            try:
                # Maintenance must not depend on an idle timeout: a steady stream
                # of keyed hints must still renew interest and publish heartbeats.
                f.beat()
                with f.lock:
                    pending = f.__dict__.setdefault('_keyed_pending', set())
                    keyed = set(sorted(pending)[:4])
                    pending.difference_update(keyed)
                    keyed_only = bool(keyed) and not (
                        getattr(f, '_legacy_wake', False) or f._cold.is_set() or f._retry)
                    f._legacy_wake = False
                    if keyed_only:
                        f._wake.clear()  # arrivals after this boundary retain a trailing wake
                if keyed:
                    f.refresh_keyed(keyed)
                if not keyed_only:
                    # getattr: the pacing tests' feed doubles carry only what their case needs.
                    urgent = getattr(f._cold, 'is_set', lambda: True)() or _recovery_due(f)
                    if not urgent and _duty_owed(f) > 0:
                        # The full pass stays due: the wake is still set (so the loop returns after the floor)
                        # and a keyed batch arriving meanwhile must not clear it as a keyed-only iteration.
                        with f.lock:
                            f._legacy_wake = True
                        timing = f.__dict__.setdefault('timing', {})
                        timing['duty_deferrals'] = timing.get('duty_deferrals', 0) + 1
                    else:
                        # The next floor is measured from tick dispatch, not the
                        # iteration's earlier heartbeat/lock/keyed maintenance.
                        # Variable prework must not shorten successive tick gaps.
                        tick_started = last = time.monotonic()
                        f.__dict__['_full_pass'] = (tick_started, 0.0)  # a pass that raises earns no rest
                        f.tick()
                        ended = time.monotonic()
                        f.__dict__['_full_pass'] = (ended, ended - tick_started)
            except Exception:
                log.warning('session-panel feed tick failed', exc_info=True)
            with f.lock:
                if f.__dict__.get('_keyed_pending'):
                    f._wake.set()  # bounded batch yields; the remainder owns a trailing pass
            f.readers.release()  # no connection outlives one pass
            readiness = getattr(f, '_facts_readiness', None)
            if readiness is not None:
                readiness.set()
            write_timing(f)  # after every loop iteration, a deferred pass included (at most one per MIN_GAP_S): the 1 s freshness target is read from it
            with f.lock:
                state = (f.rev, frozenset(f.interest))
            if state != saved and time.monotonic() - saved_at >= SNAPSHOT_EVERY_S:
                saved_at = time.monotonic()
                if save_snapshot(f):
                    saved = state
    finally:
        # A plugin reload's successor owns the revision space now (and saves it); a plain stop saves the last state.
        if getattr(f, '_successor', None) is None:
            save_snapshot(f)
        f.readers.release()  # retained connections belong to this thread, including plugin unload


def _save_at_exit() -> None:
    """Once per process: at interpreter exit (a restart for an update) save the running feed's last state."""
    if _LOADER.__dict__.setdefault('atexit_registered', False):
        return
    _LOADER.atexit_registered = True
    import atexit
    atexit.register(_save_running)
    _LOADER.atexit_hook = _save_running  # what was registered (tests check it)


def _save_running() -> bool:
    """The exit hook: save the running feed's last state (never hanging the exit on a stuck push)."""
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    return f is not None and not f.stopped.is_set() and save_snapshot(f, timeout=EXIT_SAVE_TIMEOUT_S)


def ensure_snapshot_service(feed, api_generation, reader_factory):
    """Register current readers for an already explicitly opted-in owner only."""
    ensure = getattr(feed, 'ensure_snapshot_service', None)
    # Registration can precede feed.py's natural reload. The published factory
    # is consumed by its successor's resume; an older class cannot install it.
    return ensure(api_generation, reader_factory) if callable(ensure) else None


@_producer_entry
def register_snapshot_readers(reader_factory):
    """Publish capability before/after a genuine saved RESTART, without traffic.

    Publish under the loader lock, then acquire the process lock in the same
    order as the loader. Never run reader construction under either lock. A
    resumed feed also consumes this registry itself, closing the other ordering.
    """
    with _LOADER.lock:
        setattr(_LOADER, 'snapshot_reader_factory', reader_factory)
        core = sys.modules.get(_FEED_KEY)
        if core is not None:
            setattr(core, 'SNAPSHOT_READER_FACTORY', reader_factory)
        generation = _LOADER.generation
    if core is None:
        return None
    with core.PROCESS_LOCK:
        current = core.PROCESS_FEED
    if current is not None:
        return ensure_snapshot_service(current, generation, reader_factory)
    return None


# Legacy reload callbacks are excluded from the producer-only import.
_PRODUCER_ONLY = __name__ == '_session_panel_producer_api_v1'
if (not _HANDOFF_PREPARING and not _PRODUCER_ONLY and _external_projection() is None
        and getattr(_LOADER, 'active_api', None) is None):
    # Publish current readers before a saved predecessor entry can resume a
    # current Feed. Its legacy factory is not the registration authority.
    register_snapshot_readers(CoreReaders)
    _load_feed().RESTART = feed
    _load_feed().INSTALL_FACTS = install_facts
    _load_feed().STOP_FACTS = stop_facts
    _load_feed().API_SHA = _GENERATIONS.digest(__file__)
    _binding = sys.modules.get('_session_panel_facts_binding')
    if _binding is not None:
        install_facts(_binding.v1, _binding.scope, _binding.handle)


class ChangesBody(BaseModel):
    subscriber: Optional[str] = Field(default=None, max_length=128)
    visible_session: Optional[str] = Field(default=None, max_length=256)
    sessions: list[str] = Field(default_factory=list, max_length=200)
    since: int = 0
    epoch: Optional[str] = None
    # Body negotiation survives Desktop's IPC bridge, unlike renderer headers.
    # Old clients omit it; old servers ignore it. Never alter the JSON model.
    response_encoding: Optional[str] = Field(default=None, max_length=16)


router = APIRouter()
_WIRE_PREFIX = json.dumps({'feed': FEED_ID, 'profile': LAUNCH_PROFILE},
                          ensure_ascii=False, separators=(',', ':')).encode()[:-1] + b','


@_producer_entry
def start_publication() -> bool:
    """Start (or resume) the process's feed on its own thread; True when a start was launched. Disk restore and the
    feed lifecycle locks never run on an interactive request. One start in flight per process."""
    if _external_projection() is not None:
        return False
    running = _LOADER.__dict__.get('starting')
    if running is not None and running.is_alive():
        return False
    t = threading.Thread(target=feed, name='session-panel-start', daemon=True)
    _LOADER.starting = t
    t.start()
    return True


def _serves_desktop(name: str = __name__, role: str = FEED_ROLE) -> bool:
    """True only for a mounted API in a backend serving web/Desktop requests.

    Gateway backends also mount the plugin router (and serve the Orchestration
    Console), even before a Desktop has subscribed to /changes. Core's app uses
    a lifespan, so router startup hooks never fire; import is the owner startup
    boundary. start_publication() still refuses legacy startup in external mode.
    """
    return name.startswith('hermes_dashboard_plugin_') and role.split('-', 1)[0] in ('serve', 'dashboard', 'gateway')


if not _HANDOFF_PREPARING and _serves_desktop():
    # The producer runs before the first click: a restarted backend restores its saved bundles and recomputes them
    # while Desktops reconnect, instead of starting on (and making wait) the first request.
    start_publication()


def _gzip_changes(wire):
    # Electron's existing gunzip decoder has a 16 MiB expansion limit. A POST
    # cannot retry as identity after receipt, so fall back before compressing.
    if not 16 * 1024 <= len(wire) <= 16 * 1024 * 1024:
        return None
    encoded = gzip.compress(wire, compresslevel=1, mtime=0)
    return encoded if len(encoded) < len(wire) else None


async def _changes_response(wire, encoding, request):
    if encoding == 'gzip' and 16 * 1024 <= len(wire) <= 16 * 1024 * 1024:
        try:
            # Optional CPU work: never block the event loop or wait behind a
            # busy feed lane. Saturation retains the existing identity answer.
            encoded = await _on_lane('feed', _gzip_changes, wire, request=request, deadline=.05)
        except HTTPException as error:
            if error.status_code != 503:
                raise
            encoded = None
        if encoded is not None:
            return Response(encoded, media_type='application/json', headers={'Content-Encoding': 'gzip'})
    return Response(wire, media_type='application/json')


@router.post('/changes')
async def changes(body: ChangesBody, request: Request):
    profile = _request_profile()
    if profile != LAUNCH_PROFILE:
        return {'feed': FEED_ID, 'profile': profile, 'profile_unsupported': True}
    external = _external_projection()
    if external is not None:
        try:
            from hermes_cli.serve_producer_runtime import projection_response
        except ImportError:
            projection_response = None
        if projection_response is not None:
            command = body.model_dump(exclude={'response_encoding'})
            command['_wire_identity'] = {'feed': FEED_ID, 'profile': LAUNCH_PROFILE}
            response = projection_response(external, command)
            if response.status_code == 200:
                return await _changes_response(response.body, body.response_encoding, request)
            return response
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    if f is None or not hasattr(f, 'changes_bytes'):
        # Not running in this process yet (a host process that did not start it at import): start it off this
        # request and say so. Never compute here. A stopped feed (plugin unload) keeps answering with what it
        # holds; register() resumes it.
        start_publication()
        return Response(b'{"detail":"Session panel starting"}', status_code=503,
                        media_type='application/json', headers={'Retry-After': '1'})
    current = f._current() if getattr(f, '_successor', None) is not None else f
    if getattr(current, 'receipt_log', None) is not None:
        # This audit attests the exact emitted JSON bytes; keep it identity
        # encoded until its custody format explicitly supports compression.
        # Private inclusion telemetry uses core's actual route-local admission,
        # not a client body flag/header assertion. No token/principal is logged.
        from hermes_cli.plugin_host_http_auth import admitted_for_sensitive_route
        from fastapi import HTTPException
        from uuid import uuid4
        request_id = uuid4().hex
        if not admitted_for_sensitive_route(request):
            current.receipt_log.record('catchup_error', request_id=request_id, authenticated=False,
                                       error='core_http_admission_refused')
            raise HTTPException(401, 'Unauthorized')
        wire, custody = current.changes_packet(body.sessions, since=body.since, epoch=body.epoch,
                            subscriber=body.subscriber, visible_session=body.visible_session)
        delivered = tuple((value.publication, value.bundle,
                           current._watch_tokens.get(value.publication['session'])) for value in custody)
        return current.receipt_module.completed_response(_WIRE_PREFIX + wire[1:], log=current.receipt_log,
            stored=custody, authenticated=True, request_id=request_id,
            on_success=lambda completed_ns: current._receipt_delivered(delivered, completed_ns))
    wire = f.changes_bytes(body.sessions, since=body.since, epoch=body.epoch,
                           subscriber=body.subscriber, visible_session=body.visible_session)
    return await _changes_response(_WIRE_PREFIX + wire[1:], body.response_encoding, request)


@router.get('/status')
def status():
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    if f is None:
        return {'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'running': False}
    if getattr(f, '_facts_mode', False):
        stopped = b'true' if f.stopped.is_set() else b'false'
        running = b'false' if f.stopped.is_set() else b'true'
        wire = f._fact_subscription.status_wire
        return Response(_WIRE_PREFIX + b'"running":' + running + b',' + wire[1:-1]
                        + b',"stopped":' + stopped + b'}', media_type='application/json')
    return json_safe({'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'running': not f.stopped.is_set(), **f.status()})


class DecisionRefreshBody(BaseModel):
    session: str = Field(min_length=1, max_length=512)


@router.post('/decision-refresh')
async def decision_refresh(body: DecisionRefreshBody):
    # Server reads canonical state; the caller cannot submit a model or receipt
    # as presentation authority. Never join the background sweep or feed lane.
    from fastapi import HTTPException
    if _request_profile() != LAUNCH_PROFILE:
        raise HTTPException(409, 'Panel profile unavailable')
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    if f is None or f.stopped.is_set():
        raise HTTPException(503, 'Session panel starting')
    if getattr(f, '_facts_mode', False):
        held = f._fact_subscription.decision_wires.get(body.session)
        if held is None or (held[1] is not None and held[1] <= f.clock()):
            raise HTTPException(503, 'Session panel decision pending', headers={'Retry-After': '1'})
        return Response(_WIRE_PREFIX + held[0][1:], media_type='application/json')
    def read():
        readers = CoreReaders()
        try:
            result = f.refresh_decision(body.session, readers=readers)
            b = result['bundle']
            # Decision repaint must not enqueue megabytes of historical raw card
            # details on the same Desktop tunnel as the next interactive click.
            projected = f.decision_projection(b)
            if isinstance(projected.get('model'), dict):
                fresh = f._bundle_fresh(body.session, f.clock())
                projected = {**projected, 'model': {**projected['model'],
                    'freshness': {'trusted': bool(fresh), 'computed_at': b['computed_at'],
                                  'ttl_s': f.full_every_s}}}
            result['bundle'] = projected
            return json_safe({'feed': FEED_ID, 'profile': LAUNCH_PROFILE, **result})
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            readers.release()
    return await _on_decision(read)


class DecideBody(BaseModel):
    session: str = Field(min_length=1, max_length=512)
    askId: Optional[str] = Field(default=None, max_length=256)
    ask_id: Optional[str] = Field(default=None, max_length=256)
    cardId: Optional[str] = Field(default=None, max_length=256)
    card_id: Optional[str] = Field(default=None, max_length=256)
    choiceId: Optional[str] = Field(default=None, max_length=256)
    choice_id: Optional[str] = Field(default=None, max_length=256)
    choiceAction: Optional[str] = Field(default=None, max_length=64)
    choice_action: Optional[str] = Field(default=None, max_length=64)
    answerText: Optional[str] = Field(default=None, max_length=16384)
    answer_text: Optional[str] = Field(default=None, max_length=16384)
    revisionText: Optional[str] = Field(default=None, max_length=16384)
    revision_text: Optional[str] = Field(default=None, max_length=16384)
    idempotencyKey: Optional[str] = Field(default=None, max_length=256)
    idempotency_key: Optional[str] = Field(default=None, max_length=256)


class WithdrawBody(BaseModel):
    session: str = Field(min_length=1, max_length=512)
    askId: Optional[str] = Field(default=None, max_length=256)
    ask_id: Optional[str] = Field(default=None, max_length=256)


class CardActionBody(BaseModel):
    cardId: Optional[str] = Field(default=None, max_length=256)
    card_id: Optional[str] = Field(default=None, max_length=256)
    action: str = Field(min_length=1, max_length=32)
    session: Optional[str] = Field(default=None, max_length=512)
    note: Optional[str] = Field(default=None, max_length=4096)


@router.get('/asks')
async def get_asks(session: str = Query(..., min_length=1, max_length=512)):
    """Zero-LLM direct read of active asks from Aurora Control Plane."""
    aa = _aurora_asks_module()

    def _read():
        try:
            res = aa.get_session_asks(session, include_lineage=True)
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(code, str(exc)) from exc
        return json_safe({
            'ok': True,
            'session_id': res['session_id'],
            'asks': res['asks'],
            'counts': res['counts'],
        })

    return await _on_decision(_read)


@router.post('/decide')
async def post_decide(body: DecideBody):
    """Zero-LLM direct decision delivery to Aurora Control Plane POST /v1/state/actions."""
    aa = _aurora_asks_module()
    ask_id = body.askId or body.ask_id
    card_id = body.cardId or body.card_id
    choice_id = body.choiceId or body.choice_id
    choice_action = body.choiceAction or body.choice_action
    answer_text = (
        body.answerText if body.answerText is not None
        else (body.answer_text if body.answer_text is not None
              else (body.revisionText if body.revisionText is not None else body.revision_text))
    )
    idempotency_key = body.idempotencyKey or body.idempotency_key
    if not ask_id and not card_id:
        raise HTTPException(400, 'decide requires askId or cardId')

    def _submit():
        try:
            res = aa.decide(
                session_id=body.session,
                ask_id=ask_id,
                card_id=card_id,
                choice_id=choice_id,
                choice_action=choice_action,
                answer_text=answer_text,
                idempotency_key=idempotency_key,
                actor='human:desktop',
            )
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(code, str(exc)) from exc
        norm_ask_id, norm_card_id = aa.normalize_decide_ids(ask_id, card_id)
        return json_safe({
            'ok': True,
            'state': 'delivered',
            'ask_id': norm_ask_id,
            'card_id': norm_card_id,
            'session': body.session,
            'idempotency_key': idempotency_key,
            'result': res,
        })

    return await _on_decision(_submit)


@router.post('/withdraw')
async def post_withdraw(body: WithdrawBody):
    """Zero-LLM direct ask withdrawal to Aurora Control Plane POST /v1/state/actions."""
    aa = _aurora_asks_module()
    ask_id = body.askId or body.ask_id
    if not ask_id:
        raise HTTPException(400, 'withdraw requires askId')

    def _submit():
        try:
            res = aa.withdraw(
                session_id=body.session,
                ask_id=ask_id,
                actor='human:desktop',
            )
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(code, str(exc)) from exc
        return json_safe({
            'ok': True,
            'state': 'withdrawn',
            'ask_id': ask_id,
            'session': body.session,
            'result': res,
        })

    return await _on_decision(_submit)


class OpenWorkingSessionBody(BaseModel):
    cardId: Optional[str] = Field(default=None, max_length=256)
    card_id: Optional[str] = Field(default=None, max_length=256)
    repoPath: Optional[str] = Field(default=None, max_length=1024)
    repo_path: Optional[str] = Field(default=None, max_length=1024)
    wipBranch: Optional[str] = Field(default=None, max_length=256)
    wip_branch: Optional[str] = Field(default=None, max_length=256)
    cwd: Optional[str] = Field(default=None, max_length=1024)


def _normalize_git_remote_identity(raw_url: str) -> str:
    """Normalize git remote URLs without equating distinct filesystem paths, SSH path roots, or ports."""
    import urllib.parse

    u = str(raw_url or '').strip()
    if not u:
        return ''
    default_ports = {'ssh': 22, 'http': 80, 'https': 443}
    known_hosting = {'github.com', 'gitlab.com', 'bitbucket.org'}

    # SCP-style SSH syntax: user@host:rel_or_abs_path (no '://')
    if '@' in u and ':' in u and '://' not in u and not u.startswith(('/', './', '../', '~')):
        user_host, path_raw = u.split(':', 1)
        user_part, host_raw = user_host.rsplit('@', 1)
        host_part = host_raw.lower()
        clean_path = path_raw.rstrip('/')
        if host_part in known_hosting and user_part in ('', 'git'):
            slug = clean_path.lstrip('/')
            if slug.endswith('.git'):
                slug = slug[:-4]
            return f"hosting:{host_part}/{slug.lower()}"
        auth_prefix = f"{user_part}@" if user_part else ""
        return f"scp://{auth_prefix}{host_part}:{clean_path}"

    if '://' in u:
        try:
            parsed = urllib.parse.urlparse(u)
            scheme = (parsed.scheme or '').lower()
            if scheme == 'file':
                p_str = urllib.parse.unquote(parsed.path or '')
                if not p_str:
                    return ''
                try:
                    return f"file://{Path(p_str).resolve()}"
                except OSError:
                    return f"file://{p_str.rstrip('/')}"
            host_part = (parsed.hostname or '').lower()
            user_part = parsed.username or ''
            port = parsed.port
        except ValueError:
            return ''
        is_default_port = port is None or port == default_ports.get(scheme)
        host_with_port = host_part if is_default_port else f"{host_part}:{port}"
        raw_path = (parsed.path or '').rstrip('/')
        if (
            host_part in known_hosting
            and is_default_port
            and scheme in ('ssh', 'https', 'http')
            and (scheme != 'ssh' or user_part in ('', 'git'))
        ):
            slug = raw_path.lstrip('/')
            if slug.endswith('.git'):
                slug = slug[:-4]
            return f"hosting:{host_part}/{slug.lower()}"
        auth_prefix = f"{user_part}@" if user_part else ""
        return f"{scheme}://{auth_prefix}{host_with_port}{raw_path}"

    p = Path(u).expanduser()
    if p.is_absolute() or u.startswith(('./', '../', '~')):
        try:
            return f"file://{p.resolve()}"
        except OSError:
            return f"file://{u.rstrip('/')}"
    return f"raw:{u}"


def _sanitize_remote_url_for_display(repo_url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    u = (repo_url or '').strip()
    if not u:
        return ''
    if '://' in u:
        try:
            parts = urlsplit(u)
        except ValueError:
            return '<redacted-url>'
        netloc = parts.netloc.rsplit('@', 1)[-1] if '@' in parts.netloc else parts.netloc
        return urlunsplit((parts.scheme, netloc, parts.path, '', ''))
    m_scp = re.match(r'^([^@/\s]+)@([^:/\s]+:.*)$', u)
    if m_scp and ':' in m_scp.group(1):
        user = m_scp.group(1).split(':', 1)[0]
        return f'{user}@{m_scp.group(2)}' if user else m_scp.group(2)
    return u


def _repo_slug_from_remote_url(repo_url: str) -> str:
    """Extract canonical repository basename from URL or SCP remote string (stripping query, fragment, and .git)."""
    from urllib.parse import urlsplit

    u = (repo_url or '').strip()
    if not u:
        return ''
    if '://' in u:
        try:
            raw_path = urlsplit(u).path or ''
        except ValueError:
            return ''
    else:
        m_scp = re.match(r'^(?:[^@/\s]+@)?[^:/\s]+:(?!//)(.+)$', u)
        raw_path = m_scp.group(1) if m_scp else u
    seg = raw_path.rstrip('/').rsplit('/', 1)[-1].strip()
    if seg.endswith('.git'):
        seg = seg[:-4].strip()
    if not seg or seg in ('.', '..') or '/' in seg or '\\' in seg:
        return ''
    return seg


def _checkout_matches_repo_url(checkout: Path, expected_repo_url: str) -> bool:
    """Verify a local git checkout's origin remote matches ``expected_repo_url`` before takeover."""
    import subprocess as _sp

    expected_id = _normalize_git_remote_identity(expected_repo_url)
    if not expected_id or not (checkout / '.git').exists():
        return False
    try:
        proc = _sp.run(
            ['git', '-C', str(checkout), 'remote', 'get-url', 'origin'],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return False
    if proc.returncode != 0 or not proc.stdout.strip():
        return False
    actual_id = _normalize_git_remote_identity(proc.stdout.strip())
    return bool(actual_id and actual_id == expected_id)


def _try_materialize_takeover_worktree(
    card_id: str,
    *,
    repo_path: Optional[str] = None,
    wip_branch: Optional[str] = None,
    timeout_s: float = 25.0,
) -> tuple[Optional[str], Optional[str]]:
    """Materialize ~/code/_card_wt/<card_id> via plugins/session-panel/takeover.py, returning (worktree_path, error)."""
    import signal as _sig
    import subprocess as _sp

    if not (repo_path and str(repo_path).strip()):
        return None, None
    cand_repo = Path(str(repo_path).strip()).expanduser()
    if not (cand_repo / '.git').exists():
        return None, f'Checkout not found: {cand_repo}'

    candidates = (
        Path(__file__).resolve().parents[1] / 'takeover.py',
        Path.home() / 'code' / 'hermes-mods' / 'plugins' / 'session-panel' / 'takeover.py',
        Path.home() / '.hermes' / 'plugins' / 'session-panel' / 'takeover.py',
    )
    script = next((p for p in candidates if p.is_file()), None)
    if script is None:
        return None, 'plugins/session-panel/takeover.py not installed on gateway host'

    cmd = [sys.executable, str(script), 'takeover', '--card-id', card_id, '--repo', str(cand_repo), '--json']
    if wip_branch and str(wip_branch).strip():
        cmd.extend(['--branch', str(wip_branch).strip()])
    proc = _sp.Popen(
        cmd,
        stdin=_sp.DEVNULL,
        stdout=_sp.PIPE,
        stderr=_sp.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except _sp.TimeoutExpired:
        try:
            os.killpg(proc.pid, _sig.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        return None, f'takeover timed out after {int(timeout_s)}s'
    except Exception as exc:
        try:
            os.killpg(proc.pid, _sig.SIGKILL)
        except OSError:
            pass
        return None, str(exc)

    parsed: dict[str, Any] = {}
    if out and out.strip():
        try:
            obj = json.loads(out.strip().splitlines()[-1])
            if isinstance(obj, dict):
                parsed = obj
        except ValueError:
            parsed = {}
    if proc.returncode == 0:
        wt = parsed.get('worktree_path')
        if isinstance(wt, str) and wt.strip():
            return wt.strip(), None
    err_detail = str(parsed.get('error') or (err or '').strip() or f'exit {proc.returncode}')
    return None, err_detail


def _execute_open_working_session(
    aa: Any,
    card_id: str,
    *,
    repo_hint: Optional[str] = None,
    branch_hint: Optional[str] = None,
    explicit_cwd: Optional[str] = None,
) -> dict[str, Any]:
    takeover_err: Optional[str] = None
    if explicit_cwd:
        eff_cwd: Optional[str] = explicit_cwd
    else:
        eff_cwd, takeover_err = _try_materialize_takeover_worktree(
            card_id,
            repo_path=repo_hint,
            wip_branch=branch_hint,
        )
    try:
        res = aa.open_working_session(
            card_id=card_id,
            cwd=eff_cwd,
            actor='human:desktop',
        )
    except aa.AuroraAsksError as exc:
        code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
        raise HTTPException(code, str(exc)) from exc
    takeover_path = eff_cwd
    if eff_cwd is None and takeover_err is None and isinstance(res, dict):
        repo_url = str(res.get('repo_url') or '').strip()
        res_branch = str(res.get('wip_branch') or branch_hint or '').strip() or None
        if repo_url:
            safe_url = _sanitize_remote_url_for_display(repo_url)
            slug = _repo_slug_from_remote_url(repo_url)
            local_checkout = (Path.home() / 'code' / slug) if slug else None
            if local_checkout is None:
                takeover_err = f'unable to derive checkout name from {safe_url}; opened transcript only'
            elif _checkout_matches_repo_url(local_checkout, repo_url):
                wt_cwd, takeover_err = _try_materialize_takeover_worktree(
                    card_id,
                    repo_path=str(local_checkout),
                    wip_branch=res_branch,
                )
                if wt_cwd:
                    takeover_path = wt_cwd
                    try:
                        res = aa.open_working_session(
                            card_id=card_id,
                            cwd=wt_cwd,
                            actor='human:desktop',
                        )
                        eff_cwd = wt_cwd
                    except aa.AuroraAsksError as exc:
                        takeover_err = str(exc)
            elif not (local_checkout / '.git').exists():
                takeover_err = f'no local checkout at {local_checkout} matching {safe_url}; opened transcript only'
            else:
                takeover_err = f'local checkout {local_checkout} origin does not match {safe_url}; opened transcript only'
        else:
            takeover_err = 'card has no repo_url for local worktree discovery; opened transcript only'
    cwd_bound: bool | None = None
    server_cwd: str | None = None
    if isinstance(res, dict):
        sess_obj = res.get('session')
        if isinstance(sess_obj, dict):
            ident_obj = sess_obj.get('identity')
            raw_scwd = (
                ident_obj.get('cwd')
                if isinstance(ident_obj, dict) and ident_obj.get('cwd')
                else sess_obj.get('cwd')
            )
            if raw_scwd:
                server_cwd = str(raw_scwd).strip() or None
        if 'cwd_bound' in res and res['cwd_bound'] is not None:
            cwd_bound = bool(res['cwd_bound'])
    reported_cwd = eff_cwd if (cwd_bound is True) else server_cwd
    effective_cwd_bound = cwd_bound if (takeover_path or explicit_cwd) else False
    return {
        'ok': True,
        'action': 'open_working_session',
        'card_id': card_id,
        'worker_session_id': res.get('worker_session_id') if isinstance(res, dict) else f'card_sess_{card_id}',
        'cwd': reported_cwd,
        'cwd_bound': effective_cwd_bound,
        'takeover_worktree_path': takeover_path,
        'takeover_error': takeover_err,
        'result': res,
    }


@router.post('/open-working-session')
async def post_open_working_session(body: OpenWorkingSessionBody):
    """Unhide and open a card's durable working session (optionally materializing its local WIP worktree)."""
    aa = _aurora_asks_module()
    card_id = (body.cardId or body.card_id or '').strip()
    if not card_id:
        raise HTTPException(400, 'open-working-session requires cardId')
    repo_hint = body.repoPath or body.repo_path
    branch_hint = body.wipBranch or body.wip_branch
    explicit_cwd = (body.cwd or '').strip() or None

    def _submit():
        return json_safe(
            _execute_open_working_session(
                aa,
                card_id,
                repo_hint=repo_hint,
                branch_hint=branch_hint,
                explicit_cwd=explicit_cwd,
            )
        )

    return await _on_decision(_submit)


@router.post('/card-action')
async def post_card_action(body: CardActionBody):
    """Unified direct human card action (release/retry/archive/undefer/dismiss_outcome/open_working_session) via Aurora CP."""
    aa = _aurora_asks_module()
    card_id = (body.cardId or body.card_id or '').strip()
    act = (body.action or '').strip().lower().replace('-', '_')
    if not card_id:
        raise HTTPException(400, 'card-action requires cardId')
    if act not in ('release', 'retry', 'archive', 'undefer', 'dismiss_outcome', 'open_working_session'):
        raise HTTPException(400, f'Unsupported card action: {body.action}')

    def _submit():
        if act == 'open_working_session':
            payload = _execute_open_working_session(aa, card_id)
            payload['session'] = body.session
            return json_safe(payload)
        try:
            res = aa.card_action(
                card_id=card_id,
                action=act,
                session_id=body.session,
                note=body.note,
                actor='human:desktop',
            )
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(code, str(exc)) from exc
        return json_safe({
            'ok': True,
            'action': act,
            'card_id': card_id,
            'session': body.session,
            'result': res,
        })

    return await _on_decision(_submit)
