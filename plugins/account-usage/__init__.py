"""Observe served credentials without doing persistence or notification I/O in a turn.

Request-local identity is captured before selection ContextVar teardown; the legacy
post_api_request hook finds the agent on its stack and snapshots the local pool.
A bounded, lossy in-memory buffer coalesces by home/provider. A daemon flushes every
15 seconds to account_usage_last.json, then notifies an already-loaded Desktop
server (still throttled to PUSH_MIN_GAP_S). Failed writes retry on later ticks at
most three times. No shutdown flush: short-lived processes may lose observations.
Manual selection ownership/consume remains synchronous and fail-closed.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import weakref

_lock = threading.Lock()
_observed_requests: dict = {}
# Latest observation wins per home/provider; telemetry is intentionally lossy.
FLUSH_INTERVAL_S = 15.0
MAX_PENDING = 256
MAX_FLUSH_ATTEMPTS = 3
_pending: dict = {}
_worker = None
_stop = threading.Event()
PLUGIN_ID = "account-usage"
PUSH_MIN_GAP_S = 60.0
_pushed: dict = {}  # provider -> monotonic time of its last push


def _push_changed(provider: str) -> bool:
    """Tell the Desktop this provider's usage moved (throttled per provider). True when a push was sent."""
    try:
        if not provider or "tui_gateway.server" not in sys.modules:
            return False
        now = time.monotonic()
        with _lock:
            if now - _pushed.get(provider, -PUSH_MIN_GAP_S) < PUSH_MIN_GAP_S:
                return False
            _pushed[provider] = now
        import socket
        from hermes_cli.plugin_events import broadcast_plugin_event
        broadcast_plugin_event(PLUGIN_ID, "changed", {"feed": f"{socket.gethostname()}:{os.getpid()}",
                                                      "provider": provider, "at": time.time()})
        return True
    except Exception:
        return False


def _state_path() -> str:
    try:
        from hermes_constants import get_hermes_home
        return os.path.join(str(get_hermes_home()), "account_usage_last.json")
    except Exception:
        return os.path.expanduser("~/.hermes/account_usage_last.json")


_agents: "weakref.WeakValueDictionary[str, object]" = weakref.WeakValueDictionary()


def _agent_in(frame, session_id: str, max_depth: int = 40):
    for _ in range(max_depth):
        if frame is None:
            return None
        loc = frame.f_locals
        for key in ("agent", "self"):
            cand = loc.get(key)
            if cand is not None and hasattr(cand, "_credential_pool") and (
                    not session_id or getattr(cand, "session_id", None) == session_id):
                return cand
        frame = frame.f_back
    return None


def _find_agent(session_id: str):
    """The hook may run on a bounded worker thread while the agent thread blocks waiting on it,
    so look at our own stack first, then every thread's stack, for the agent of this session."""
    cached = _agents.get(session_id) if session_id else None
    if cached is not None:
        return cached
    found = _agent_in(sys._getframe(1), session_id)
    if found is None:
        me = threading.get_ident()
        for tid, frame in sys._current_frames().items():
            if tid != me and (found := _agent_in(frame, session_id)) is not None:
                break
    if found is not None and session_id:
        try:
            _agents[session_id] = found
        except TypeError:
            pass
    return found


def _wire_account_id(provider, entry):
    """The usage panel's ``accounts[].id`` for this pool row, or None when core cannot name it.

    Labels are not unique, so the panel marks the "in use" row by this id.
    """
    try:
        from agent.account_usage_cache import _identity_id_for
        found = _identity_id_for(provider, entry)
        return found if isinstance(found, str) and found else None
    except Exception:
        return None


def _enqueue(path, provider, record, request_id=None):
    """Capture only; no disk, network, sleep, or wait for the flusher lock."""
    global _worker
    if not provider or not _lock.acquire(blocking=False):
        return
    try:
        if _stop.is_set():
            return
        if request_id:
            _observed_requests[(path, request_id)] = None
            while len(_observed_requests) > 1024:
                _observed_requests.pop(next(iter(_observed_requests)))
        key = (path, provider)
        if key not in _pending and len(_pending) >= MAX_PENDING:
            _pending.pop(next(iter(_pending)))
        if record is None and key in _pending:
            # A notification-only observation must not erase captured identity.
            record = _pending[key][0]
        _pending[key] = (record, 0)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_flush_loop, name="account-usage-flush", daemon=True)
            _worker.start()
    finally:
        _lock.release()


def _write_batch(path, records):
    """Coordinate background writers sharing a home; contention retries next tick.

    Keep the lock file (never unlink it): replacing/unlinking the lock inode would
    let two processes enter different locks for the same JSON path.
    """
    import fcntl
    with open(path + '.lock', 'a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _write_batch_locked(path, records)


def _write_batch_locked(path, records):
    """One atomic JSON replacement; delayed batches may not regress newer records."""
    try:
        with open(path) as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, ValueError):
        data = {}
    for provider, record in records.items():
        previous = data.get(provider)
        if (isinstance(previous, dict) and isinstance(previous.get('at'), (int, float))
                and previous['at'] > record['at']):
            continue
        data[provider] = record
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _flush_pending():
    with _lock:
        batch = dict(_pending)
        _pending.clear()
    homes = {}
    for (path, provider), item in batch.items():
        homes.setdefault(path, {})[provider] = item
    for path, items in homes.items():
        if _stop.is_set():
            return
        try:
            records = {p: rec for p, (rec, _) in items.items() if rec is not None}
            if records:
                _write_batch(path, records)
            # Never notify before the corresponding /last read can see the write.
            for provider in items:
                _push_changed(provider)
        except Exception:
            # Retry next tick, at most three attempts. New observations always win.
            with _lock:
                for provider, (record, attempts) in items.items():
                    key = (path, provider)
                    if (not _stop.is_set() and attempts + 1 < MAX_FLUSH_ATTEMPTS
                            and key not in _pending and len(_pending) < MAX_PENDING):
                        _pending[key] = (record, attempts + 1)


def _flush_loop():
    while not _stop.wait(FLUSH_INTERVAL_S):
        try:
            _flush_pending()
        except Exception:
            # A broken telemetry adapter must neither kill turns nor spin a retry loop.
            pass


def _stop_observation():
    # Unload is non-blocking too: do not join a worker stuck in external I/O.
    _stop.set()
    with _lock:
        _pending.clear()
        _observed_requests.clear()


def _pool_entry(pool, entry_id):
    """Snapshot core's in-memory pool without waiting behind credential refresh I/O.

    Older/custom pools without this layout are not observed: guessing later on a
    worker could attribute a completed call to a newly rotated credential.
    """
    lock = getattr(pool, '_lock', None)
    if lock is None or not lock.acquire(blocking=False):
        return None
    try:
        chosen = entry_id or getattr(pool, '_current_id', None)
        return next((e for e in pool._entries if e.id == chosen), None)
    finally:
        lock.release()


def _on_api(**kw):
    try:
        _record_api(kw)
    except Exception:
        pass
    return None


def _record_api(kw):
    """Snapshot the served credential; all persistence and notifications are deferred."""
    try:
        path = _state_path()
        request_id = kw.get('api_request_id')
        if request_id and (path, request_id) in _observed_requests:
            return
        agent = _find_agent(str(kw.get("session_id") or ""))
        if agent is not None and request_id and getattr(agent, '_account_usage_observed_request', None) == request_id:
            return
        provider = str(kw.get("provider") or getattr(agent, "provider", "") or "").lower()
        pool = getattr(agent, "_credential_pool", None) if agent is not None else None
        entry = _pool_entry(pool, getattr(agent, '_credential_pool_entry_id', None)) if pool else None
        record = None
        if entry is not None:
            record = {"entry_id": entry.id, "label": str(entry.label or ""), "at": time.time()}
            account_id = _wire_account_id(provider, entry)
            if account_id:
                record["account_id"] = account_id
        _enqueue(path, provider, record)
    except Exception:
        pass


def _observe_selected(agent, snapshot):
    """Capture request-local identity before ContextVar teardown; never persist here."""
    try:
        request_id = getattr(agent, '_account_usage_request_id', None)
        agent._account_usage_observed_request = request_id
        pool = getattr(agent, '_credential_pool', None)
        entry = _pool_entry(pool, snapshot.entry_id) if pool else None
        rec = dict(entry_id=snapshot.entry_id, account_id=snapshot.account_id,
                   label=str(entry.label or '') if entry else '', at=time.time())
        _enqueue(_state_path(), str(snapshot.provider or ""), rec, request_id)
    except Exception:
        pass


# A load slower than this is logged with pid + process role (core's own timeout
# warning names neither), well before core's 10 s plugins.load_timeout_seconds.
_SLOW_LOAD_SECS = 4.0


def _process_role() -> str:
    if os.environ.get("HERMES_KANBAN_TASK"):
        return f"kanban-worker:{os.environ['HERMES_KANBAN_TASK']}"
    if os.environ.get("HERMES_DESKTOP"):
        return "desktop-backend"
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    known = {"serve", "gateway", "dashboard", "chat", "cron", "acp", "mcp", "kanban", "tui"}
    return next((a for a in args if a in known), "cli")


def _load_selection():
    """The ONE module identity shared with the REST API (dashboard/plugin_api.py loads the same
    sys.modules name). Loaded directly: importing plugin_api here pulled fastapi + pydantic into
    every process, ~4 s of a 10 s load deadline on a loaded host."""
    import importlib.util
    from pathlib import Path
    name = "account_usage_selection"
    mod = sys.modules.get(name)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(name)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "selection.py")
                module = importlib.util.module_from_spec(spec)
                module._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
                mod = module
    return mod


def _load_sibling(stem: str):
    """Load ``<plugin>/<stem>.py`` by path (hyphenated plugin dir has no importable package).
    Registered in sys.modules only after exec, so another thread never sees a half-loaded module."""
    import importlib.util
    from pathlib import Path
    name = f"account_usage_{stem}"
    mod = sys.modules.get(name)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
            mod = sys.modules.get(name)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{stem}.py")
                module = importlib.util.module_from_spec(spec)
                module._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
                mod = module
    return mod


def register(ctx):
    import logging
    log = logging.getLogger(__name__)
    started = time.perf_counter()
    phases = {}

    def mark(phase, since=[started]):
        now = time.perf_counter()
        phases[phase] = round(now - since[0], 2)
        since[0] = now

    ctx.register_hook("post_api_request", _on_api)
    try:  # xAI Grok sign-in has no core usage fetcher; add a status-only one (fail-open).
        _load_sibling("xai_status").install()
    except Exception:
        log.debug("account-usage: xai status fetcher not installed", exc_info=True)
    try:  # Gemini AI Studio API keys: status-only fetcher (key valid / rejected), fail-open.
        _load_sibling("gemini_status").install()
    except Exception:
        log.debug("account-usage: gemini status fetcher not installed", exc_info=True)
    selection = _load_selection()
    if not hasattr(selection, 'ExecutionIntegration'):
        # The earlier API-only version may already be cached in this gateway.
        # It installed no factories or middleware. Upgrade that inert module IN
        # PLACE so existing mounted API handlers retain the same module object.
        # Never replace/re-execute an execution-capable module with live contexts.
        selection.__spec__.loader.exec_module(selection)
    mark("selection")
    integration = selection.ExecutionIntegration(observe=_observe_selected)
    mark("core-imports")
    try:
        integration.install()
    except Exception:
        # Preserve observation and a fail-closed refusal path for queued intents.
        # Never emit raw loader exceptions: custom factories may carry secrets.
        if integration.core_unimportable:
            # A bare interpreter (hermes-sync's plugin-cache warm, a stale venv) that cannot
            # import core's agent runtime never serves a turn: nothing to refuse, nothing to
            # warn about. Name the type and module only (never the message).
            kind, where, _ = integration.failure
            log.info("account-usage: selection inactive here, install raised %s at %s", kind, where)
        else:
            prev_error = getattr(selection, "_install_failures", {}).get(integration.home)
            integration.disable()
            if integration.error != prev_error:
                log.warning(integration.error)
            else:
                log.debug(integration.error)
    mark("install")
    where = f"pid={os.getpid()} role={_process_role()}"
    if getattr(ctx, "_load_abandoned", False):
        return _abandoned(integration, log, where, started, phases)
    def unload():
        _stop_observation()
        integration.unload()

    ctx.on_unload(unload)
    ctx.register_middleware('llm_execution', integration.middleware)
    if getattr(ctx, "_load_abandoned", False):
        # Core's deadline fired between the check above and these calls, which
        # it then ignored (or swept): same as abandoned before them.
        return _abandoned(integration, log, where, started, phases)
    elapsed = time.perf_counter() - started
    if elapsed > _SLOW_LOAD_SECS:
        log.warning("account-usage: slow plugin load %.1fs (%s) %s", elapsed, where,
                    " ".join(f"{k}={v}s" for k, v in phases.items()))


def _abandoned(integration, log, where, started, phases):
    # Core timed this load out: middleware/on_unload never land, so the patched
    # seams would serve no one and a queued choice would be ignored silently.
    # Undo the patches and make this process refuse selections visibly.
    _stop_observation()
    integration.abandon()
    log.warning("account-usage: load finished after core's deadline (%.1fs, %s) %s; account selection "
                "is refused in this process until Hermes restarts", time.perf_counter() - started, where,
                " ".join(f"{k}={v}s" for k, v in phases.items()))

