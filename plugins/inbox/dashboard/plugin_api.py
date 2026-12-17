"""/api/plugins/inbox — REST for the Desktop Unified Attention Inbox (see ../store.py, ../card_types.py).

GET  /ping                      {ok, api}   (api 4 = unified attention inbox: items + asks + social_sessions + riff)
GET  /items[?refresh=1]          {items:[...], asks:[...], social_sessions:[...], profile, feed}
POST /items                     {title, body, accept_prompt?, key?, poster?, cwd?, prompt_label?, type?, fields?}
                                 -> {session_id, updated}
GET  /items/{sid}[?profile=p]    item (any state) or 404
POST /items/{sid}/act[?profile=p]      {action, input?} run a card action; prompt actions return {prompt}
POST /items/{sid}/riff[?profile=p]     {input} revise an open card or social session in-place; returns {prompt, keep_in_inbox: true}
POST /items/{sid}/accept[?profile=p]   alias for act(first prompt action); returns {accept_prompt, ...};
                                 409 on a card with resolve actions (an older Desktop's Do it)
POST /items/{sid}/archive[?profile=p]  archive the session (outcome 'archived')
POST /items/{sid}/junk[?profile=p]     archive + mute the poster family + file a five-whys card
POST /decide                     proxy human ask decision to Aurora CP
POST /card-action                proxy human card action (release/retry/archive/undefer) to Aurora CP
GET  /vetting/summary            proxy auto-vetter summary metrics to Aurora CP
GET  /vetting/history            proxy auto-vetter run history to Aurora CP
POST /vetting/{run_id}/feedback  proxy human spot-check feedback to Aurora CP
GET  /peek?session=S[&profile=p] {ok, session_id, messages:[...]} last 8 user/assistant messages
GET  /outcome?key=K[&profile=p]  {found, state, outcome, value, fields, at, session_id, type, task}
GET  /types[?profile=p]          {types:[...]}
GET  /types/{name}[?profile=p]   the resolved type (with source) or 404
PUT  /types/{name}[?profile=p]   {spec} or the spec itself -> define an ad-hoc local type

Push: `plugin.inbox.changed` {feed, seq} invalidates Desktop reads after
committed CP cards/lanes/workers/sessions events or replay resync. A single
reconnecting SSE subscription per resolved profile home captures its first
request context; callbacks invalidate cached items before broadcasting, without
watermark or asks reads. API writes invalidate and push immediately. Local-only
stores retain file observation; non-CP inputs retain the Desktop safety read.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import importlib.util
import logging
import os
import socket
import sys
import threading
import time
from types import SimpleNamespace
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional, Union
from fastapi import APIRouter, Body, HTTPException, Request
router = APIRouter()
_STORE = Path(__file__).resolve().parents[1] / "store.py"
_REPOPT = Path(__file__).resolve().parents[1] / "repopt_bridge.py"
_COALESCE = Path(__file__).resolve().parents[1] / "forced_coalesce.py"
_AURORA_ASKS = Path(__file__).resolve().parents[2] / "session-panel" / "aurora_asks.py"
PLUGIN_ID = "inbox"
FEED_ID = f"{socket.gethostname()}:{os.getpid()}"
WATCH_TICK_S = float(os.environ.get("HERMES_INBOX_WATCH_TICK_S", "2"))
log = logging.getLogger("inbox.push")
_HELPER_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}
_HELPER_LOCK = threading.Lock()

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


def _load_aurora_asks_mod():
    key = str(_AURORA_ASKS)
    with _HELPER_LOCK:
        st = _AURORA_ASKS.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _HELPER_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        mod = SimpleNamespace(**_load_helper_vars(_AURORA_ASKS))
        _HELPER_CACHE[key] = (stamp, mod)
        return mod


def _aurora_asks():
    return _load_aurora_asks_mod()


def _load_mtime_module(path: Path, prefix: str, dependencies=()):
    key = f"{prefix}_{int(path.stat().st_mtime_ns)}"
    if dependencies:
        key += repr(tuple((p.name, p.stat().st_mtime_ns) for p in dependencies))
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


def _store():
    return _load_mtime_module(_STORE, "_hermes_inbox_store")


def _coalescer(): return _load_mtime_module(_COALESCE, "_hermes_inbox_coalesce")


def _repopt():
    components = sorted(_REPOPT.parent.glob("repopt_bridge_*.py"))
    return _load_mtime_module(_REPOPT, "_hermes_inbox_repopt", components)


def _profile() -> str:
    try:
        from hermes_cli.profiles import current_profile_name
        return current_profile_name("default") or "default"
    except Exception:
        return "default"


_KEEP = ("session_id", "key", "title", "body", "poster", "accept_prompt", "created_at", "updated_at", "state", "unread",
         "type", "type_label", "fields", "field_specs", "actions", "outcome", "outcome_value", "resolved_at",
         "prompt", "action", "kind", "outcome_task", "keep_in_inbox",
         "riff_count", "last_riff_prompt", "last_riff_at",
         "drafting", "latest_assistant_text", "recommended")


def _public(item: Dict[str, Any]) -> Dict[str, Any]:
    full = _store().public_item(item)
    return {k: full.get(k) for k in _KEEP if k in full}


def _inbox(profile: Optional[str] = None):
    st = _store()
    if not profile:
        return st.Inbox()
    home = st._home()
    # A request may already be scoped to <root>/profiles/<name>. Explicit
    # identities are relative to the root, never to that request's named home.
    root = home.parent.parent if home.parent.name == "profiles" else home
    try:
        return st.Inbox.for_home(st.profile_home(root, profile))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _aurora_allowed_in_items() -> bool:
    if os.environ.get("HERMES_INBOX_ENABLE_AURORA_IN_TESTS") == "1":
        return True
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("HERMES_INBOX_TEST"):
        return False
    return True


def _pools(): return _load_mtime_module(Path(__file__).with_name("pools.py"), "_inbox_pools")
def _pool(name: str, max_workers: int): return _pools().get(name, max_workers)
async def _in_pool(name: str, max_workers: int, fn, *args): return await _pools().run(name, max_workers, fn, *args)


def _map_named_profiles(st, fn, empty):
    """Run ``fn(name, home)`` across named profiles concurrently, swallowing per-profile errors."""
    profiles = list(st.profile_homes(st._home())[1:])
    def _safe(name_home):
        try:
            return fn(*name_home)
        except Exception:
            return empty()
    if len(profiles) <= 1:
        return [_safe(p) for p in profiles]
    return [f.result() for f in [_pool("inbox-prof-fanout", 6).submit(contextvars.copy_context().run, _safe, p) for p in profiles]]


def normalize_attention_ask(ask: Dict[str, Any]) -> Dict[str, Any]:
    """Delegate canonical Attention Inbox ask normalization to session-panel/aurora_asks.py."""
    fn = getattr(_aurora_asks(), "normalize_attention_ask", None)
    return (fn or _load_aurora_asks_mod().normalize_attention_ask)(ask)


def _asks_configured() -> bool:
    if not _aurora_allowed_in_items():
        return False
    try:
        return bool(_aurora_asks().is_configured(home=_store()._home()))
    except Exception:
        return False


def _all_asks(prof: str) -> tuple[list, bool]:
    if not _aurora_allowed_in_items():
        return [], True
    try:
        aa = _aurora_asks()
        home = _store()._home()
        if not aa.is_configured(home=home):
            return [], True
        raw_asks = aa.list_open_asks(profile=prof, home=home)
        return [{k: v for k, v in normalize_attention_ask(a).items() if k != "peek_messages"} for a in raw_asks if isinstance(a, dict)], True
    except Exception:
        log.debug("inbox: list_open_asks failed", exc_info=True)
        return [], False


# ── change push ──────────────────────────────────────────────────────────────

def _sidecar_paths() -> list:
    """The sidecars GET /items reads: this profile's, plus every named profile's on the root dashboard."""
    st = _store()
    paths = [st.Inbox().path]
    if _profile() == "default":
        paths += [home / "inbox" / "inbox.db" for _, home in st.profile_homes(st._home())[1:]]
    return paths


def _cache_support():
    return _load_mtime_module(Path(__file__).with_name("cache_support.py"), "_inbox_cache_support")


def _asks_payload_fingerprint(asks: Any) -> tuple:
    return _cache_support().asks_fingerprint(asks)


def _stream_config():
    inbox = _store().Inbox()
    return inbox._pg_bridge().config(inbox.home)


def _event_stream(config, callback):
    path = _AURORA_ASKS.with_name("aurora_events.py")
    return _load_mtime_module(path, "_hermes_inbox_events").EventStream(*config, callback)


def _signature(paths, *, cached=False) -> tuple:
    """Local-only inputs. Never read a CP watermark or asks on a timer."""
    out = []
    for path in paths:
        for f in (Path(path), Path(str(path) + '-wal'), Path(str(path) + '-journal')):
            try:
                stat = f.stat()
                out.append((str(f), stat.st_mtime_ns, stat.st_size))
            except OSError:
                out.append((str(f), None))
    return tuple(out)

def _emit(payload: Dict[str, Any]) -> None:
    from hermes_cli.plugin_events import broadcast_plugin_event
    broadcast_plugin_event(PLUGIN_ID, "changed", payload)


class _Watch:
    """One CP stream per home, or local-only file observer.

    Capture the first request context and copy it for callbacks: a root and a
    named feed must never borrow the context of another request/thread.
    ``check`` remains the post-write hook and the local observer's tick.
    """

    def __init__(self, paths=_sidecar_paths, emit=None):
        self._paths, self._emit = paths, emit
        self.seq = 0
        self.sig = None
        self.lock = threading.Lock()
        self.thread = None
        self.ctx = None
        self.stream = None
        self.settling = None  # a tick's new signature, pushed on the next tick (sooner if that tick agrees)
        self.stop = threading.Event()

    def _resolve(self):
        # A copy each time: one Context object cannot be entered by two threads at once.
        return self.ctx.copy().run(self._paths) if self.ctx is not None else self._paths()

    def check(self, settle: bool = False) -> bool:
        """Push if the sidecars changed. ``settle`` (the thread's ticks): a write seen from outside may be half
        done (one post commits the sidecar more than once), so the first tick that sees a change holds it and the
        next tick pushes, whether or not the files moved again in between: a sidecar written more often than
        every tick still pushes every two ticks (the Desktop coalesces bursts). A write through this API has
        finished when it calls check(), so it pushes at once."""
        if self.stream is not None:
            return self.notify() if not settle else False
        try:
            sig = _signature(self._resolve(), cached=settle)
        except Exception:
            log.debug("inbox watch: signature failed", exc_info=True)
            return False
        with self.lock:
            if self.sig is None or sig == self.sig:
                self.sig = sig  # the first read is the baseline: nothing changed yet
                self.settling = None
                return False
            if settle and self.settling is None:
                self.settling = sig  # held for one tick
                return False
            self.settling = None
            self.sig = sig
            self.seq += 1
            payload = {"feed": FEED_ID, "seq": self.seq}
        _invalidate_items_cache()
        try:
            (self._emit or _emit)(payload)
        except Exception:
            log.debug("inbox watch: push failed", exc_info=True)
        return True

    def notify(self, *_event) -> bool:
        """A committed CP event is an invalidation, not an instruction to read."""
        with self.lock:
            self.seq += 1
            payload = {"feed": FEED_ID, "seq": self.seq}
        # Worker/lane telemetry events never mutate inbox items, asks, or social sessions.
        if not (_event and _event[0] in ("workers", "lanes")):
            _invalidate_items_cache(clear=False, stale=True)
        # EventStream advances its cursor only after successful delivery. Let a
        # failed broadcast reconnect/replay instead of silently losing the push.
        ctx = self.ctx.copy() if self.ctx is not None else contextvars.copy_context()
        ctx.run(self._emit or _emit, payload)
        return True

    def start(self) -> None:
        """One replayable CP stream in the first request's captured context."""
        with self.lock:
            if self.thread is not None:
                return
            self.ctx = contextvars.copy_context()
            config = self.ctx.copy().run(_stream_config)
            if config is not None:
                self.stream = _event_stream(config, self.notify)
                self.stop = self.stream.stop
                self.thread = self.stream.thread
            else:
                # Only genuinely local/disposable stores use file observation.
                self.thread = threading.Thread(target=self._run, name="inbox-watch", daemon=True)
        if self.stream is not None:
            self.stream.start()
        else:
            self.check()
            self.thread.start()

    def close(self):
        if self.stream is not None:
            self.stream.close()
        else:
            self.stop.set()

    def _run(self) -> None:
        while not self.stop.wait(WATCH_TICK_S):
            self.check(settle=True)


WATCH = _Watch()  # first feed; retained for embedders that inspect the default watcher
WATCHES: dict[Path, _Watch] = {}
_WATCHES_LOCK = threading.Lock()


def _watch() -> _Watch:
    """One captured request context per resolved profile home, not per module."""
    home = _store()._home().resolve()
    with _WATCHES_LOCK:
        if home not in WATCHES:
            WATCHES[home] = WATCH if not WATCHES else _Watch()
        return WATCHES[home]


async def _changed() -> None:
    """A write may target an explicit profile, also present in the root aggregate.
    Check all started feeds, each in its own captured context, off the event loop."""
    _invalidate_items_cache()
    with _WATCHES_LOCK:
        watchers = tuple(WATCHES.values())
    for watcher in watchers:
        if watcher.thread is not None:
            try:
                await asyncio.to_thread(watcher.check)
            except Exception:
                # A completed canonical write must not fail because its push
                # transport is temporarily unavailable; SSE replay/safety reads recover.
                log.debug("inbox: post-write push failed", exc_info=True)


async def _run(fn):
    try:
        return await asyncio.to_thread(fn)
    except ValueError as exc:  # bad type / field / input
        detail = ({"reason": exc.reason, "task": exc.task, "error": str(exc)}
                  if hasattr(exc, "reason") else str(exc))
        raise HTTPException(status_code=400, detail=detail)
    except Exception as exc:
        # A task action could not queue its Kanban card (the card stays open). Matched by name: a
        # store.py reload (mtime change) between building the Inbox and here changes the class.
        if type(exc).__name__ == "TaskError":
            raise HTTPException(status_code=500, detail=str(exc))
        raise


@router.get("/ping")
async def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 4}


_ITEMS_READ_BUDGET_S = 0.2  # ordinary cold reads; canonical refresh=1 deliberately waits
_ITEMS_TTL_S = 5.0
_ITEMS_STALE_TTL_S = 120.0
_ITEMS_CACHE_MAX = 64
_ITEMS_SWR_ENABLED: Optional[bool] = None  # None = auto (enabled outside pytest)
_ITEMS_CACHE_LOCK = threading.Lock()
_ITEMS_GEN = 0
_ITEMS_EVENT_GEN = 0
ItemsCacheKey = Union[tuple[str, str], tuple[str, str, bool]]
_ITEMS_CACHE: dict[ItemsCacheKey, tuple[float, Dict[str, Any]]] = {}; _ITEMS_REFRESHING: set[ItemsCacheKey] = set()
_ITEMS_DIRTY: set[ItemsCacheKey] = set()
_ITEMS_PENDING: dict[ItemsCacheKey, tuple[int, concurrent.futures.Future]] = {}


def _items_swr_enabled() -> bool:
    if _ITEMS_SWR_ENABLED is not None:
        return bool(_ITEMS_SWR_ENABLED)
    return not bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _invalidate_items_cache(clear: bool = True, *, stale: bool = False) -> None:
    global _ITEMS_GEN, _ITEMS_EVENT_GEN
    with _ITEMS_CACHE_LOCK:
        if stale:
            _ITEMS_EVENT_GEN += 1
        else:
            _ITEMS_GEN += 1
        if clear:
            _ITEMS_CACHE.clear()
            _ITEMS_DIRTY.clear()
        elif stale:
            # Preserve timestamps; storms must not extend stale lifetime.
            _ITEMS_DIRTY.clear()
            _ITEMS_DIRTY.update(_ITEMS_CACHE)


def _items_cache_key() -> tuple[str, str]:
    return (str(_store()._home().resolve()), _profile())


def _all_profile_payload(prof: str) -> dict:
    st = _store()

    def read(name, inbox):
        try:
            data = inbox.display_snapshot()
        except Exception:
            log.debug("inbox: profile display read failed", exc_info=True)
            return {"items": [], "social_sessions": [], "discussions": {}}
        return {"items": [dict(_public(r), profile=name) for r in data["items"]],
                "social_sessions": [dict({k: v for k, v in r.items() if k != "peek_messages"}, profile=name) for r in data["social_sessions"]],
                "discussions": data["discussions"]}

    own_f = _pool("inbox-prof-root", 2).submit(contextvars.copy_context().run, read, prof, st.Inbox())
    chunks = _map_named_profiles(st, lambda name, home: read(name, st.Inbox.for_home(home)), dict) if prof == "default" else []
    own = own_f.result()
    result = {"items": list(own["items"]), "social_sessions": list(own["social_sessions"]), "discussions": {}}
    for chunk in chunks:
        result["items"].extend(chunk.get("items", []))
        result["social_sessions"].extend(chunk.get("social_sessions", []))
        result["discussions"].update(chunk.get("discussions", {}))
    result["discussions"].update(own["discussions"])  # own profile wins duplicate keys
    return result


def _gather_items_payload(*, include_asks: bool = True) -> Dict[str, Any]:
    prof = _profile()
    f_profiles = _pool("inbox-items", 4).submit(contextvars.copy_context().run, _all_profile_payload, prof)
    f_asks = _pool("inbox-items", 4).submit(contextvars.copy_context().run, _all_asks, prof) if include_asks else None
    data = f_profiles.result()
    asks_rows, asks_ok = f_asks.result() if f_asks is not None else ([], True)
    rows, social_rows, discussions = data["items"], data["social_sessions"], data["discussions"]
    out: Dict[str, Any] = {
        "items": rows,
        "asks": asks_rows,
        "asks_ok": asks_ok,
        "asks_configured": (bool(asks_rows) or _asks_configured()) if include_asks else False,
        "social_sessions": social_rows,
        "discussions": discussions,
        "profile": prof,
        "feed": FEED_ID,
    }
    if not include_asks:
        out["asks_skipped"] = True
    return out


def _items_payload_fingerprint(payload: Optional[Dict[str, Any]]) -> tuple:
    return _cache_support().items_fingerprint(payload)


def _refresh_items_cache(key: ItemsCacheKey, *, prev_payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    with _ITEMS_CACHE_LOCK:
        start_gen = _ITEMS_GEN
        start_event_gen = _ITEMS_EVENT_GEN
    payload = _gather_items_payload(include_asks=False) if len(key) == 3 else _gather_items_payload()
    stored = False
    with _ITEMS_CACHE_LOCK:
        if _ITEMS_GEN == start_gen:
            _ITEMS_CACHE[key] = (time.monotonic(), payload)
            _cache_support().evict_oldest(_ITEMS_CACHE, _ITEMS_CACHE_MAX)
            if start_event_gen == _ITEMS_EVENT_GEN:
                _ITEMS_DIRTY.discard(key)
            else:
                _ITEMS_DIRTY.add(key)
            _ITEMS_DIRTY.intersection_update(_ITEMS_CACHE)
            stored = True
    if stored and prev_payload is not None and _items_payload_fingerprint(payload) != _items_payload_fingerprint(prev_payload):
        try:
            _emit({"feed": FEED_ID, "seq": 0, "reason": "swr_changed"})
        except Exception:
            log.debug("inbox: swr change push failed", exc_info=True)
    return payload


def _schedule_items_refresh(key: ItemsCacheKey, *, prev_payload: Optional[Dict[str, Any]] = None) -> concurrent.futures.Future:
    with _ITEMS_CACHE_LOCK:
        current = _ITEMS_PENDING.get(key)
        if current is not None and current[0] == _ITEMS_GEN:
            return current[1]
        pending = concurrent.futures.Future()
        _ITEMS_PENDING[key] = (_ITEMS_GEN, pending)
        _ITEMS_REFRESHING.add(key)
    ctx = contextvars.copy_context()

    def _worker() -> None:
        try:
            pending.set_result(ctx.run(_refresh_items_cache, key, prev_payload=prev_payload))
        except Exception as exc:
            pending.set_exception(exc)
            log.debug("inbox: background items refresh failed", exc_info=True)
        finally:
            with _ITEMS_CACHE_LOCK:
                if _ITEMS_PENDING.get(key, (None, None))[1] is pending:
                    _ITEMS_REFRESHING.discard(key)
                    _ITEMS_PENDING.pop(key, None)

    threading.Thread(target=_worker, name="inbox-items-refresh", daemon=True).start()
    return pending


def _try_items_fast_hit(*, include_asks: bool = True, snapshot: bool = False) -> Optional[Dict[str, Any]]:
    if not snapshot and not _items_swr_enabled():
        return None
    key: ItemsCacheKey = _items_cache_key() if include_asks else (*_items_cache_key(), False)
    now = time.monotonic()
    stale_hit: Optional[Dict[str, Any]] = None
    with _ITEMS_CACHE_LOCK:
        hit = _ITEMS_CACHE.get(key)
        if hit is not None:
            age = now - hit[0]
            if age < _ITEMS_TTL_S and key not in _ITEMS_DIRTY:
                return {**hit[1], "cache_state": "fresh"} if snapshot else hit[1]
            stale_hit = hit[1] if age < _ITEMS_STALE_TTL_S or snapshot else None
    if stale_hit is not None:
        _schedule_items_refresh(key, prev_payload=stale_hit)
        return {**stale_hit, "cache_state": "stale"} if snapshot else stale_hit
    if snapshot:
        _schedule_items_refresh(key, prev_payload=None)
        return {"items": [], "asks": [], "asks_ok": False, "profile": _profile(), "feed": FEED_ID, "cache_state": "warming"}
    return None


def _get_items_cached(*, include_asks: bool = True, refresh: bool = False, snapshot: bool = False) -> Dict[str, Any]:
    if not refresh:
        fast = _try_items_fast_hit(include_asks=include_asks, snapshot=snapshot)
        if fast is not None:
            return fast
    if not snapshot and not _items_swr_enabled():
        return _gather_items_payload(include_asks=include_asks)
    key: ItemsCacheKey = _items_cache_key() if include_asks else (*_items_cache_key(), False)  # asks-free: own identity
    if refresh:
        return _coalescer().forced(key, lambda: _invalidate_items_cache(clear=False), _refresh_items_cache)
    # A cold or expired entry is shared by overlapping ordinary reads.
    # Forced reads deliberately use their trailing coalescer instead.
    with _ITEMS_CACHE_LOCK:
        generation = _ITEMS_GEN
    return _cache_support().cold((key, generation), lambda: _refresh_items_cache(key))


_DEFAULT_GET_ITEMS_CACHED = _get_items_cached


@router.get("/items")
async def items(include_asks: int = 1, refresh: int = 0, cached: int = 0) -> Dict[str, Any]:
    inc, snap, watcher = bool(include_asks), bool(cached), _watch()
    if not refresh and watcher.thread is not None and _get_items_cached is _DEFAULT_GET_ITEMS_CACHED:
        if (fast := _try_items_fast_hit(include_asks=inc, snapshot=snap)) is not None:
            return fast
    if not refresh and not snap and _items_swr_enabled() and _get_items_cached is _DEFAULT_GET_ITEMS_CACHED:
        key: ItemsCacheKey = _items_cache_key() if inc else (*_items_cache_key(), False)
        with _ITEMS_CACHE_LOCK:
            previous = _ITEMS_CACHE.get(key, (0, None))[1]
        pending = _schedule_items_refresh(key, prev_payload=previous if previous is not None else {})
        try:
            # Shield: timing out a reader must not cancel the shared refresh.
            payload = await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(pending)), _ITEMS_READ_BUDGET_S)
        except asyncio.TimeoutError:
            payload = _try_items_fast_hit(include_asks=inc, snapshot=True)
            assert payload is not None  # snapshot always yields stale data or a warming envelope
    else:
        payload = await _in_pool("inbox-items-http", 6, lambda: _get_items_cached(include_asks=inc, refresh=bool(refresh), **({"snapshot": True} if snap else {})))
    if watcher.thread is None:
        # Stream configuration/initial local baseline may perform I/O too.
        if _items_swr_enabled():
            _pool("inbox-watch-start", 1).submit(contextvars.copy_context().run, watcher.start)
        else:
            await _in_pool("inbox-items-http", 6, watcher.start)
    return payload


@router.post("/items")
async def post(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        return await _run(lambda: _store().Inbox().post(
            payload.get("title", ""), payload.get("body", ""), payload.get("accept_prompt", ""),
            key=payload.get("key"), poster=payload.get("poster"), cwd=payload.get("cwd"),
            prompt_label=payload.get("prompt_label"), type=payload.get("type"), fields=payload.get("fields"), ask=payload.get("ask")))
    finally:
        await _changed()


@router.get("/items/{session_id}")
async def get(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    item: Optional[Dict[str, Any]] = await asyncio.to_thread(lambda: inbox.get(session_id))
    if not item:
        raise HTTPException(status_code=404, detail="not an inbox message")
    return _public(item)


@router.post("/items/{session_id}/act")
async def act(session_id: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    action = payload.get("action")
    if not isinstance(action, str) or not action:
        raise HTTPException(status_code=400, detail="action is required")
    value = payload.get("input")
    if value is not None and not isinstance(value, str):
        raise HTTPException(status_code=400, detail="input must be a string")
    try:
        item = await _run(lambda: inbox.act(session_id, action, value))
    finally:
        await _changed()
    if not item:
        _not_open(inbox, session_id)
    pub = _public(item)
    try:
        repopt_mod = _repopt()
        if getattr(repopt_mod, "is_proposal_approval_choice", lambda *_a: False)(action):
            ask_ctx: Dict[str, Any] = {
                "action": action,
                "fields": pub.get("fields") if isinstance(pub.get("fields"), dict) else {},
                "metadata": item.get("fields") if isinstance(item.get("fields"), dict) else {},
            }
            if getattr(repopt_mod, "has_proposal_spec_path", lambda _c: False)(ask_ctx):
                repopt_mod.maybe_trigger_proposal_decompose(ask_ctx, hermes_home=inbox.home)
    except Exception:
        log.debug("inbox: proposal decompose trigger failed on item act %s", session_id, exc_info=True)
    return pub


def _not_open(inbox, session_id: str):
    """404 for an unknown id, 409 for a card that is no longer open (acted on / archived)."""
    if inbox.get(session_id):
        raise HTTPException(status_code=409, detail="inbox message is no longer open")
    raise HTTPException(status_code=404, detail="not an open inbox message")


@router.post("/items/{session_id}/accept")
async def accept(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    st = _store()

    def run():
        cur = inbox.get(session_id)
        # An older Desktop shows Do it on every card: never let it run a decision card's prompt action.
        if cur and any(a["kind"] in ("resolve", "task") for a in st.item_type(cur)["actions"]):
            raise _Conflict("this card has its own actions; update Hermes Desktop to use them")
        return inbox.act(session_id, None)
    try:
        item = await _run(run)
    except _Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    finally:
        await _changed()
    if not item:
        _not_open(inbox, session_id)
    return _public(item)


class _Conflict(Exception):
    pass


@router.post("/items/{session_id}/archive")
async def archive(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    ok = await asyncio.to_thread(lambda: inbox.archive(session_id))
    await _changed()
    if not ok:
        raise HTTPException(status_code=404, detail="not an inbox message")
    return {"ok": True}


@router.post("/items/{session_id}/junk")
async def junk(session_id: str, profile: Optional[str] = None) -> Dict[str, Any]:
    """Owner marks a card as junk: archive, mute the poster family, file a five-whys Kanban card."""
    inbox = _inbox(profile)
    result = await asyncio.to_thread(lambda: inbox.junk(session_id))
    await _changed()
    if not result:
        raise HTTPException(status_code=404, detail="not an inbox message")
    return result


@router.post("/items/{session_id}/riff")
async def riff(session_id: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Revise an open Inbox card or active social session in-place without closing or un-hiding it."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    raw_input = payload.get("input")
    if not isinstance(raw_input, str) or not raw_input.strip():
        raise HTTPException(status_code=400, detail="input must be a non-empty string")
    clean = raw_input.strip()
    st = _store()
    if len(clean) > st.MAX_PROMPT:
        raise HTTPException(status_code=400, detail=f"input is {len(clean)} chars, over the max of {st.MAX_PROMPT}")
    inbox = _inbox(profile)

    def _do_riff():
        cur = inbox.get(session_id)
        if cur is not None:
            if cur.get("state") != "open":
                raise _Conflict("inbox message is no longer open")
            res = inbox.riff(session_id, clean)
            if res is None:
                raise _Conflict("inbox message is no longer open")
            return res, True
        if not inbox._can_read_sessions():
            return None, False
        db = inbox._reader()
        try:
            sess = db.get_session(session_id)
        finally:
            inbox._close(db)
        if not sess or sess.get("archived"):
            return None, False
        return {
            "session_id": session_id,
            "state": "open",
            "kind": "riff",
            "keep_in_inbox": True,
            "prompt": clean,
        }, False

    try:
        res, wrote_sidecar = await _run(_do_riff)
    except _Conflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if wrote_sidecar:
        await _changed()
    if res is None:
        raise HTTPException(status_code=404, detail="not an open inbox message or active session")
    return res


@router.post("/decide")
async def decide(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Proxy a human ask decision directly to Aurora Control Plane."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    aa = _aurora_asks()
    inbox = _inbox(profile)
    session = str(payload.get("session") or payload.get("session_id") or "").strip()
    ask_id = payload.get("askId") or payload.get("ask_id")
    card_id = payload.get("cardId") or payload.get("card_id")
    choice_id = payload.get("choiceId") or payload.get("choice_id")
    choice_action = payload.get("choiceAction") or payload.get("choice_action")
    answer_text = (
        payload.get("answerText")
        if payload.get("answerText") is not None
        else payload.get("answer_text")
    )
    idempotency_key = payload.get("idempotencyKey") or payload.get("idempotency_key")
    if not ask_id and not card_id:
        raise HTTPException(status_code=400, detail="decide requires askId or cardId")

    def _submit():
        home = inbox.home
        try:
            submit_fn = getattr(aa, "submit_decide", None)
            if callable(submit_fn):
                return submit_fn(
                    session_id=session,
                    ask_id=ask_id,
                    card_id=card_id,
                    choice_id=choice_id,
                    choice_action=choice_action,
                    answer_text=answer_text,
                    idempotency_key=idempotency_key,
                    actor="human:desktop",
                    home=home,
                )
            norm_ask_id, norm_card_id = aa.normalize_decide_ids(ask_id, card_id)
            return aa.decide(
                session_id=session,
                ask_id=norm_ask_id,
                card_id=norm_card_id,
                choice_id=choice_id,
                choice_action=choice_action,
                answer_text=answer_text,
                idempotency_key=idempotency_key,
                actor="human:desktop",
                home=home,
            )
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc

    try:
        dec_res = await asyncio.to_thread(_submit)
    finally:
        await _changed()

    try:
        repopt_mod = _repopt()
        if getattr(repopt_mod, "is_proposal_approval_choice", lambda *_a: False)(choice_id, choice_action):
            eff_card_id = (dec_res.get("card_id") if isinstance(dec_res, dict) else None) or card_id
            eff_ask_id = (dec_res.get("ask_id") if isinstance(dec_res, dict) else None) or ask_id
            ask_ctx: Dict[str, Any] = {
                **payload,
                "choice_id": choice_id,
                "choice_action": choice_action,
                "card_id": eff_card_id,
                "ask_id": eff_ask_id,
                "result": dec_res.get("result") if isinstance(dec_res, dict) else None,
            }
            home_copy = inbox.home
            if getattr(repopt_mod, "has_proposal_spec_path", lambda _c: False)(ask_ctx):
                repopt_mod.maybe_trigger_proposal_decompose(ask_ctx, hermes_home=home_copy)
            elif eff_card_id and _aurora_allowed_in_items():
                cid = str(eff_card_id).strip()

                def _bg_lookup_and_decompose() -> None:
                    try:
                        repopt_mod.maybe_trigger_card_proposal_decompose(
                            cid,
                            ask_ctx,
                            hermes_home=home_copy,
                        )
                    except Exception:
                        log.debug("inbox: background proposal decompose failed for %s", cid, exc_info=True)

                threading.Thread(
                    target=_bg_lookup_and_decompose,
                    name="inbox-proposal-lookup",
                    daemon=True,
                ).start()
    except Exception:
        log.debug("inbox: proposal decompose trigger failed on /decide", exc_info=True)

    try:
        repopt_mod = _repopt_bridge()
        if repopt_mod is not None and hasattr(repopt_mod, "invalidate_cache"):
            lane_hint = None
            if isinstance(dec_res, dict):
                card_obj = dec_res.get("card") or (dec_res.get("result") or {}).get("card") if isinstance(dec_res.get("result"), dict) else dec_res.get("card")
                lane_hint = (card_obj.get("lane") if isinstance(card_obj, dict) else None) or dec_res.get("lane")
            repopt_mod.invalidate_cache(str(lane_hint).strip() or None if lane_hint else None)
    except Exception:
        log.debug("inbox: repopt_bridge.invalidate_cache failed on /decide", exc_info=True)

    return dec_res


@router.post("/card-action")
async def card_action(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Proxy a direct human card action (release/retry/archive/undefer) to Aurora Control Plane."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    aa = _aurora_asks()
    inbox = _inbox(profile)
    card_id = str(payload.get("cardId") or payload.get("card_id") or "").strip()
    act = str(payload.get("action") or "").strip().lower()
    session = str(payload.get("session") or payload.get("session_id") or "").strip() or None
    note = payload.get("note")
    if not card_id:
        raise HTTPException(status_code=400, detail="card-action requires cardId")
    if act not in ("release", "retry", "archive", "undefer"):
        raise HTTPException(status_code=400, detail=f"Unsupported card action: {payload.get('action')}")

    def _submit():
        home = inbox.home
        try:
            submit_fn = getattr(aa, "submit_card_action", None)
            if callable(submit_fn):
                return submit_fn(
                    card_id=card_id,
                    action=act,
                    session_id=session,
                    note=note,
                    actor="human:desktop",
                    home=home,
                )
            return aa.card_action(
                card_id=card_id,
                action=act,
                session_id=session,
                note=note,
                actor="human:desktop",
                home=home,
            )
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc

    try:
        res = await asyncio.to_thread(_submit)
        try:
            repopt_mod = _repopt_bridge()
            if repopt_mod is not None and hasattr(repopt_mod, "invalidate_cache"):
                lane_hint = None
                if isinstance(res, dict):
                    card_obj = res.get("card") if isinstance(res.get("card"), dict) else None
                    lane_hint = (card_obj.get("lane") if card_obj else None) or res.get("lane")
                repopt_mod.invalidate_cache(str(lane_hint).strip() or None if lane_hint else None)
        except Exception:
            log.debug("inbox: repopt_bridge.invalidate_cache failed on /card-action", exc_info=True)
        return res
    finally:
        await _changed()


def _aurora_vetting_client(home: Path):
    aa = _aurora_asks()
    if not aa.is_configured(home=home):
        raise HTTPException(status_code=503, detail="Aurora Control Plane is not configured")
    return aa, aa.default_client(home=home)


_VETTING_SUMMARY_TTL_S = 15.0
_VETTING_SUMMARY_STALE_TTL_S = 300.0
_VETTING_SUMMARY_CACHE_MAX = 64
_VETTING_SUMMARY_CACHE_LOCK = threading.Lock()
_VETTING_SUMMARY_GEN = 0
_VETTING_SUMMARY_CACHE: dict[tuple[str, str], tuple[float, Dict[str, Any]]] = {}
_VETTING_SUMMARY_REFRESHING: set[tuple[str, str]] = set()


def _invalidate_vetting_summary_cache() -> None:
    global _VETTING_SUMMARY_GEN
    with _VETTING_SUMMARY_CACHE_LOCK:
        _VETTING_SUMMARY_GEN += 1
        _VETTING_SUMMARY_CACHE.clear()


def _fetch_vetting_summary(home: Path, rng: str) -> Dict[str, Any]:
    aa, client = _aurora_vetting_client(home)
    try:
        res = client._request("GET", "/v1/vetting/summary", query={"range": rng})
    except aa.AuroraAsksError as exc:
        code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    if not isinstance(res, dict):
        raise HTTPException(status_code=502, detail="Unexpected vetting summary response from Aurora CP")
    return res


def _refresh_vetting_summary_cache(key: tuple[str, str], home: Path, rng: str) -> Dict[str, Any]:
    with _VETTING_SUMMARY_CACHE_LOCK:
        start_gen = _VETTING_SUMMARY_GEN
    res = _fetch_vetting_summary(home, rng)
    with _VETTING_SUMMARY_CACHE_LOCK:
        if _VETTING_SUMMARY_GEN == start_gen:
            _VETTING_SUMMARY_CACHE[key] = (time.monotonic(), res)
            _cache_support().evict_oldest(_VETTING_SUMMARY_CACHE, _VETTING_SUMMARY_CACHE_MAX)
    return res


def _schedule_vetting_summary_refresh(key: tuple[str, str], home: Path, rng: str) -> None:
    with _VETTING_SUMMARY_CACHE_LOCK:
        if key in _VETTING_SUMMARY_REFRESHING:
            return
        _VETTING_SUMMARY_REFRESHING.add(key)

    def _worker() -> None:
        try:
            _refresh_vetting_summary_cache(key, home, rng)
        except Exception:
            log.debug("inbox: background vetting summary refresh failed", exc_info=True)
        finally:
            with _VETTING_SUMMARY_CACHE_LOCK:
                _VETTING_SUMMARY_REFRESHING.discard(key)

    threading.Thread(target=_worker, name="inbox-vetting-summary-refresh", daemon=True).start()


def _get_vetting_summary_cached(home: Path, rng: str) -> Dict[str, Any]:
    key = (str(home.resolve()), rng)
    now = time.monotonic()
    stale_hit: Optional[Dict[str, Any]] = None
    with _VETTING_SUMMARY_CACHE_LOCK:
        hit = _VETTING_SUMMARY_CACHE.get(key)
        if hit is not None:
            age = now - hit[0]
            if age < _VETTING_SUMMARY_TTL_S:
                return hit[1]
            if age < _VETTING_SUMMARY_STALE_TTL_S:
                stale_hit = hit[1]
    if stale_hit is not None:
        _schedule_vetting_summary_refresh(key, home, rng)
        return stale_hit
    return _refresh_vetting_summary_cache(key, home, rng)


@router.get("/vetting/summary")
async def vetting_summary(range: str = "6h", profile: Optional[str] = None) -> Dict[str, Any]:
    """Proxy GET /v1/vetting/summary to Aurora Control Plane."""
    inbox = _inbox(profile)
    rng = str(range or "6h").strip() or "6h"
    return await asyncio.to_thread(_get_vetting_summary_cached, inbox.home, rng)


@router.get("/vetting/history")
async def vetting_history(
    filter: Optional[str] = None,
    card_id: Optional[str] = None,
    range: Optional[str] = None,
    limit: int = 50,
    offset: Optional[int] = None,
    include_failed: Optional[bool] = None,
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Proxy GET /v1/vetting/history to Aurora Control Plane."""
    inbox = _inbox(profile)
    query: Dict[str, Any] = {"limit": max(1, min(int(limit or 50), 200))}
    if filter and str(filter).strip() and str(filter).strip().lower() != "all":
        query["filter"] = str(filter).strip()
    if card_id and str(card_id).strip():
        query["card_id"] = str(card_id).strip()
    if range and str(range).strip():
        query["range"] = str(range).strip()
    if offset is not None and int(offset) >= 0:
        query["offset"] = int(offset)
    if include_failed is not None:
        query["include_failed"] = "true" if include_failed else "false"

    def _fetch():
        aa, client = _aurora_vetting_client(inbox.home)
        try:
            res = client._request("GET", "/v1/vetting/history", query=query)
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        if isinstance(res, list):
            return {"runs": res, "items": res}
        if not isinstance(res, dict):
            raise HTTPException(status_code=502, detail="Unexpected vetting history response from Aurora CP")
        return res

    return await asyncio.to_thread(_fetch)


@router.post("/vetting/{run_id}/feedback")
async def vetting_feedback(
    run_id: str,
    payload: Dict[str, Any] = Body(...),
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    """Proxy POST /v1/vetting/{run_id}/feedback to Aurora Control Plane."""
    rid = str(run_id or "").strip()
    if not rid:
        raise HTTPException(status_code=400, detail="run_id is required")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    verdict = str(payload.get("verdict") or "").strip().lower()
    if verdict not in ("agree", "disagree"):
        raise HTTPException(status_code=400, detail=f"Unsupported feedback verdict: {payload.get('verdict')}")
    body: Dict[str, Any] = {"verdict": verdict, "actor": "human:desktop"}
    if payload.get("note") is not None:
        note = str(payload.get("note")).strip()
        if note:
            body["note"] = note
    recall = bool(payload.get("recall_to_inbox"))
    if recall or "recall_to_inbox" in payload:
        body["recall_to_inbox"] = recall
    inbox = _inbox(profile)

    def _submit():
        aa, client = _aurora_vetting_client(inbox.home)
        path = f"/v1/vetting/{urllib.parse.quote(rid, safe='')}/feedback"
        try:
            res = client._request("POST", path, body=body)
        except aa.AuroraAsksError as exc:
            code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        if not isinstance(res, dict):
            raise HTTPException(status_code=502, detail="Unexpected Aurora CP vetting feedback payload")
        return res

    try:
        return await asyncio.to_thread(_submit)
    finally:
        _invalidate_vetting_summary_cache()
        if recall:
            await _changed()


def _peek_message(message, content):
    return {
        "role": str(message["role"]),
        "content": content[:8000],
        "created_at": (message.get("created_at") if message.get("created_at") is not None
                       else message.get("timestamp")),
    }


@router.get("/peek")
async def peek(session: str, profile: Optional[str] = None) -> Dict[str, Any]:
    """Return the last 8 active user/assistant messages for a session (Aurora CP)."""
    sid = str(session or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session is required")
    inbox = _inbox(profile)
    st = _store()

    def _read_peek():
        found_session = False
        messages: list[Dict[str, Any]] = []
        if inbox._can_read_sessions():
            try:
                db = inbox._reader()
                try:
                    sess = db.get_session(sid)
                    if sess is not None:
                        found_session = True
                        raw_msgs = db.get_messages(sid) or []
                        active = [
                            m for m in raw_msgs
                            if isinstance(m, dict)
                            and m.get("active", 1) not in (0, False)
                            and m.get("role") in ("user", "assistant")
                        ]
                        messages = [
                            _peek_message(m, st.plain_message_text(m.get("content") or ""))
                            for m in active[-8:]
                        ]
                finally:
                    inbox._close(db)
            except Exception:
                log.debug("inbox: profile session peek failed for %s", sid, exc_info=True)

        if not found_session and _aurora_allowed_in_items():
            try:
                remote = _aurora_remote_session_reader(inbox.home, sid, limit=8)
                raw_remote = remote.get("messages") if isinstance(remote, dict) else None
                if isinstance(raw_remote, list):
                    ua = []
                    for m in raw_remote:
                        if not isinstance(m, dict):
                            continue
                        if m.get("active", 1) in (0, False):
                            continue
                        if m.get("role") not in ("user", "assistant"):
                            continue
                        clean = st.plain_message_text(m.get("content") or "")
                        if not clean.strip():
                            continue
                        ua.append((m, clean))
                    messages = [
                        _peek_message(m, clean)
                        for m, clean in ua[-8:]
                    ]
            except Exception:
                log.debug("inbox: aurora peek failed for %s", sid, exc_info=True)

        return {"ok": True, "session_id": sid, "messages": messages}

    return await asyncio.to_thread(_read_peek)


def _aurora_remote_session_reader(home: Path, sid: str, *, limit: int = 40) -> Optional[Dict[str, Any]]:
    """Read session metadata + recent messages from Aurora CP through the shared CP API."""
    if not _aurora_allowed_in_items():
        return None
    aa = _aurora_asks()
    if not aa.is_configured(home=home):
        return None
    client = aa.default_client(home=home)
    state = client.get_session_state(sid, include_lineage=False)
    if state is None:
        return {"exists": False}
    raw_remote = None
    sess_meta = state.get("session") if isinstance(state, dict) and isinstance(state.get("session"), dict) else (state if isinstance(state, dict) else {})
    if isinstance(state, dict):
        for k in ("messages", "recent_messages", "peek_messages"):
            if isinstance(state.get(k), list):
                raw_remote = state[k]
                break
    if raw_remote is None and int(limit or 0) > 0:
        # Aurora CP stores every tool result and tool-call-only assistant step as a separate row
        # and defaults to order=oldest. Request visible_only=true + order=latest (with a generous
        # raw-row fallback budget for older CP versions) so tool-heavy turns never truncate replies.
        raw_limit = max(200, min(int(limit) * 15, 1000))
        try:
            mresp = client._request(
                "GET",
                f"/v1/sessions/{urllib.parse.quote(sid, safe='')}/messages",
                query={"limit": raw_limit, "order": "latest", "visible_only": "true"},
            )
            if isinstance(mresp, dict) and isinstance(mresp.get("messages"), list):
                raw_remote = mresp["messages"]
            elif isinstance(mresp, list):
                raw_remote = mresp
        except Exception:
            raw_remote = []
    turn_state = str(sess_meta.get("active_turn_state") or "idle").strip().lower()
    return {
        "exists": True,
        "archived": bool(sess_meta.get("archived")),
        "running": turn_state not in ("", "idle") or bool(sess_meta.get("is_active_turn")),
        "cwd": str(sess_meta.get("cwd") or "").strip(),
        "messages": raw_remote if isinstance(raw_remote, list) else [],
    }


@router.get("/discuss")
async def get_discuss(target_key: str, limit: int = 40, profile: Optional[str] = None) -> Dict[str, Any]:
    """Read-only lookup of an existing per-card inline discussion session and its non-seed messages."""
    key = str(target_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="target_key is required")
    inbox = _inbox(profile)
    lim = max(1, min(int(limit or 40), 100))

    def _read():
        res = inbox.get_discussion(
            key,
            limit=lim,
            fallback_reader=lambda sid: _aurora_remote_session_reader(inbox.home, sid, limit=lim),
        )
        if not res:
            return {"ok": True, "found": False, "target_key": key, "session_id": None, "running": False, "messages": []}
        return {"ok": True, "found": True, **res}

    return await asyncio.to_thread(_read)


@router.post("/discuss")
async def ensure_discuss(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Lazily create (or resume) a hidden per-card discussion session pre-seeded with the card's context."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    key = str(payload.get("target_key") or payload.get("targetKey") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="target_key is required")
    title = str(payload.get("title") or "").strip()
    cwd = payload.get("cwd")
    model = payload.get("model")
    context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
    inbox = _inbox(profile)
    st = _store()

    def _ensure():
        extra_peek: list[Dict[str, Any]] = []
        if not context.get("peek_messages") and _aurora_allowed_in_items():
            for ref_key in ("peek_session_id", "worker_session_id", "session_id"):
                ref_sid = str(context.get(ref_key) or "").strip()
                if not ref_sid:
                    continue
                try:
                    remote = _aurora_remote_session_reader(inbox.home, ref_sid, limit=8)
                    if remote and remote.get("messages"):
                        extra_peek = inbox._format_discussion_messages(remote["messages"], limit=6)
                        break
                except Exception:
                    continue

        def _remote_cwd(ref_sid: str) -> Optional[str]:
            remote = _aurora_remote_session_reader(inbox.home, ref_sid, limit=0)
            return str(remote.get("cwd") or "").strip() if isinstance(remote, dict) else None

        return inbox.ensure_discussion(
            key,
            title=title,
            cwd=str(cwd).strip() if isinstance(cwd, str) and cwd.strip() else None,
            model=str(model).strip() if isinstance(model, str) and model.strip() else None,
            context=context,
            extra_peek_messages=extra_peek,
            fallback_cwd_fn=_remote_cwd,
        )

    res = await _run(_ensure)
    if res.get("created"):
        await _changed()

    if key.startswith("card:"):
        card_id = key[len("card:"):].strip()
        raw_msg = payload.get("message")
        mirror_text = ""
        if isinstance(raw_msg, str) and raw_msg.strip():
            mirror_text = raw_msg.strip()
        elif context:
            for ctx_key in ("message", "note", "question", "summary", "body", "title"):
                v = context.get(ctx_key)
                if isinstance(v, str) and v.strip():
                    mirror_text = v.strip()
                    break
            if not mirror_text and title:
                mirror_text = f"Started Inbox discussion: {title}"
        if card_id and mirror_text:
            home_copy = inbox.home
            def _bg_mirror() -> None:
                try:
                    _repopt().mirror_discuss_comment(home_copy, card_id, mirror_text)
                except Exception:
                    log.debug("inbox: background mirror_discuss_comment failed for %s", card_id, exc_info=True)
            threading.Thread(target=_bg_mirror, name="inbox-discuss-mirror", daemon=True).start()

    return res


@router.post("/discuss/ack-action")
async def ack_discuss_action(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    """Acknowledge and clear a Desktop-dispatched pending_action on a discussion row."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    key = str(payload.get("target_key") or payload.get("targetKey") or "").strip()
    nonce = str(payload.get("nonce") or "").strip()
    if not key or not nonce:
        raise HTTPException(status_code=400, detail="target_key and nonce are required")
    inbox = _inbox(profile)
    cleared = await asyncio.to_thread(lambda: inbox.ack_discussion_action(key, nonce))
    return {"ok": True, "cleared": cleared}


@router.get("/outcome")
async def outcome(key: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    out = await asyncio.to_thread(lambda: inbox.outcome(key))
    return dict(out, found=True) if out else {"found": False, "key": key}


@router.get("/types")
async def types(profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    return {"types": await asyncio.to_thread(lambda: inbox.types.list())}


@router.get("/types/{name}")
async def get_type(name: str, profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    unknown = _store().types_module().UnknownType
    try:
        return await asyncio.to_thread(lambda: inbox.types.get(name))
    except unknown as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/types/{name}")
async def put_type(name: str, payload: Any = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    inbox = _inbox(profile)
    spec = payload.get("spec", payload) if isinstance(payload, dict) and "spec" in payload else payload
    return await _run(lambda: inbox.types.define(name, spec))


# ── Unified Repo & Campaign Loops (repoptimizer bridge) ──────────────────────

def _run_loop_op(fn):
    import urllib.error
    try:
        return fn()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc.args[0] if exc.args else exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except urllib.error.HTTPError as exc:
        code = exc.code if 400 <= exc.code < 500 else 502
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=f"Control plane request timed out: {exc}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise HTTPException(status_code=504, detail=f"Control plane request timed out: {exc.reason}") from exc
        raise HTTPException(status_code=502, detail=f"Control plane unreachable: {exc.reason}") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/loops")
async def list_loops(profile: Optional[str] = None, window: Optional[str] = None, refresh: bool = False, revalidate: bool = False) -> Dict[str, Any]:
    inbox = _inbox(profile)
    kwargs: Dict[str, Any] = {}
    if window is not None:
        kwargs["window"] = window
    kwargs.update({"revalidate": True} if refresh or revalidate else {})  # Bounded-age SWR, never force a rebuild.
    return await _in_pool("inbox-loops-http", 4, _run_loop_op, lambda: _repopt().list_loops_and_repos(inbox.home, **kwargs))


@router.get("/loops/view")
async def loop_view(lane: str, campaign: Optional[str] = None, profile: Optional[str] = None, compact: bool = True, refresh: bool = False) -> Dict[str, Any]:
    home = _inbox(profile).home
    return await _in_pool("inbox-loops-http", 4, _run_loop_op, lambda: _repopt().read_loop_view(home, lane, campaign, compact=compact, refresh=refresh))


@router.put("/lanes/{lane}/role-frequency")
async def lane_role_frequency(lane: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    home = _inbox(profile).home
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().update_role_frequency(home, lane, payload))


@router.put("/lanes/{lane}/throttle")
async def lane_throttle(lane: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    home = _inbox(profile).home
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().update_throttle(home, lane, payload))


@router.post("/lanes/{lane}/trigger-role")
async def lane_trigger_role(lane: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    home = _inbox(profile).home
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().trigger_role(home, lane, payload))


@router.get("/lanes/{lane}/role-logs")
async def lane_role_logs(lane: str, role: str, session_id: Optional[str] = None, limit: int = 80, profile: Optional[str] = None) -> Dict[str, Any]:
    home = _inbox(profile).home
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().get_role_logs(home, lane, role, session_id, limit))


@router.post("/lanes/{lane}/ensure-session")
async def lane_ensure_session(
    lane: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
    profile: Optional[str] = None,
) -> Dict[str, Any]:
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().ensure_lane_session(_inbox(profile).home, lane, payload or {}))


@router.post("/lanes/{lane}/pause")
@router.post("/lanes/{lane}/resume")
@router.put("/loops/{lane}/governor")
async def loop_governor(request: Request, lane: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    if request.method == "POST":
        paused = request.url.path.endswith("/pause")
        epoch = payload.get("expected_epoch")
        if not paused and (type(epoch) is not int or epoch < 0):
            raise HTTPException(status_code=400, detail="expected_epoch must be a nonnegative integer")
        payload = {"paused": paused, **({"expected_epoch": epoch} if not paused else {})}
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().update_lane_governor(_inbox(profile).home, lane, payload))


@router.get("/lanes/policy/schema")
async def read_lane_policy_schema(profile: Optional[str] = None) -> Dict[str, Any]:
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().get_lane_policy(_inbox(profile).home))


@router.get("/loops/lanes/{lane}/role-policy")
async def read_lane_policy(lane: str, profile: Optional[str] = None) -> Dict[str, Any]:
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().get_lane_policy(_inbox(profile).home, lane))


@router.put("/loops/lanes/{lane}/role-policy")
@router.post("/loops/lanes/{lane}/role-policy")
async def loop_lane_role_policy(lane: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().update_lane_role_policy(_inbox(profile).home, lane, payload))


@router.put("/loops/lanes/{lane}/guardian")
async def loop_lane_guardian(lane: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().update_lane_guardian(inbox.home, lane, payload))


@router.post("/loops/lanes/{lane}/guardian/trigger")
async def loop_lane_guardian_trigger(lane: str, payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().trigger_lane_guardian(inbox.home, lane, payload))


@router.post("/loops/lanes/{lane}/guardian/suggestions/{suggestion_id}/apply")
async def loop_lane_guardian_suggestion_apply(lane: str, suggestion_id: str, payload: Optional[Dict[str, Any]] = Body(default=None), profile: Optional[str] = None) -> Dict[str, Any]:
    if payload is not None and not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().apply_lane_guardian_suggestion(inbox.home, lane, suggestion_id, payload))


@router.post("/loops/lanes/{lane}/guardian/suggestions/{suggestion_id}/dismiss")
async def loop_lane_guardian_suggestion_dismiss(lane: str, suggestion_id: str, payload: Optional[Dict[str, Any]] = Body(default=None), profile: Optional[str] = None) -> Dict[str, Any]:
    if payload is not None and not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().dismiss_lane_guardian_suggestion(inbox.home, lane, suggestion_id, payload))


@router.post("/loops/bootstrap/preview")
async def loop_bootstrap_preview(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    repo_path = str(payload.get("repo_path") or "").strip()
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().preview_bootstrap(repo_path))


@router.post("/loops/bootstrap")
async def loop_bootstrap_apply(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().apply_bootstrap(inbox.home, payload))


@router.post("/loops/idea")
async def loop_create_idea(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().create_repo_idea(inbox.home, payload))


@router.post("/loops/doctor")
async def loop_run_doctor(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().run_repo_doctor(inbox.home, payload))


@router.post("/loops/spec-decision")
async def loop_spec_decision(payload: Dict[str, Any] = Body(...), profile: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    inbox = _inbox(profile)
    return await asyncio.to_thread(_run_loop_op, lambda: _repopt().decide_proposed_spec(inbox.home, payload))
