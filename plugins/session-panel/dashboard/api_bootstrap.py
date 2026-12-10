# Imports, request execution lanes, and generation-local feed loading.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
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


def _feed_stamp() -> tuple:
    try:
        st = os.stat(_FEED_PATH)
        lane = _FEED_PATH.with_name('board_lane.py')
        extra = lane.stat() if lane.exists() else None
        return (st.st_ino, st.st_mtime_ns, st.st_size,
                (extra.st_ino, extra.st_mtime_ns, extra.st_size) if extra else None)
    except OSError:
        return ()


def _load_feed():
    """feed.py as a module of this process: it holds the process's one feed (PROCESS_FEED), so it outlives plugin
    reloads (plugin_api.py is re-imported; this module is not). When feed.py's bytes change on disk the new code is
    loaded and the running feed handed over: it is stopped and resumed under the new code at once (same epoch and
    revisions). [daveey 2026-11-21] a hot mods-reload re-imported plugin_api.py but kept the old feed.py, so a feed
    fix did not take effect until the backend process restarted."""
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
        digest = hashlib.sha256(source + (lane.read_bytes() if lane.exists() else b'')).hexdigest()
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
                running.stopped.set()
                restart = True
    if restart:  # resume it now, not at the next request: pushes and heartbeats continue
        threading.Thread(target=feed, name='session-panel-feed-resume', daemon=True).start()
    return mod


