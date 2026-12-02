"""Record the pooled credential that served each successful main-agent API call.

Hermes' ``post_api_request`` hook does not pass the agent, so we find the calling agent on the
stack (the hook runs synchronously on the agent thread) and read the dispatched credential id the
same way core's rate-limit recovery does (``agent._credential_pool_entry_id``, else
``pool.current()``). Result goes to ``$HERMES_HOME/account_usage_last.json``:
``{provider: {"entry_id", "account_id", "label", "at"}}`` (``account_id`` = the usage panel's
row id, when core can name it). Fail-open: any error is swallowed.

Each observed call also pushes ``plugin.account-usage.changed`` {feed, provider, at} to the Desktop
(at most once per provider per ``PUSH_MIN_GAP_S``), so the status-bar chips re-read usage while
quota is actually being spent instead of polling every 30 s. Only a process that already runs the
gateway server (``hermes serve`` and its turn children) pushes: a Kanban worker or CLI has no
Desktop client, and importing the server there would cost a heavy import for nothing.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import weakref

_lock = threading.Lock()
_last: dict = {}
_observed_requests: dict = {}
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


def _on_api(**kw):
    provider = _record_api(kw)  # never raises
    if provider:  # after the account_usage_last.json write, so the Desktop's /last read sees it
        _push_changed(provider)
    return None


def _record_api(kw):
    """Record the served credential; returns the provider whose usage moved (None: nothing to push here,
    e.g. the request-local observer already wrote and pushed)."""
    try:
        request_id = kw.get('api_request_id')
        with _lock:
            if request_id and (_state_path(), request_id) in _observed_requests:
                return None
        agent = _find_agent(str(kw.get("session_id") or ""))
        if agent is not None and getattr(agent, '_account_usage_observed_request', None) == kw.get('api_request_id') and kw.get('api_request_id'):
            return None  # already observed the actual request-local credential
        pool = getattr(agent, "_credential_pool", None) if agent is not None else None
        if pool is None:
            # No pool (an API key / single credential): nothing to record, but its usage still moved.
            return str(kw.get("provider") or getattr(agent, "provider", "") or "").lower() or None
        entry_id = getattr(agent, "_credential_pool_entry_id", None)
        entry = None
        if isinstance(entry_id, str) and entry_id:
            entry = next((e for e in pool.entries() if e.id == entry_id), None)
        if entry is None:
            entry = pool.current()
        provider = str(kw.get("provider") or getattr(agent, "provider", "") or "").lower()
        if not provider:
            return None
        if entry is None:
            return provider
        now = time.time()
        rec = {"entry_id": entry.id, "label": str(entry.label or ""), "at": now}
        account_id = _wire_account_id(provider, entry)
        if account_id:
            rec["account_id"] = account_id
        with _lock:
            path = _state_path()
            prev = _last.get((path, provider))
            if (prev and prev["entry_id"] == rec["entry_id"]
                    and prev.get("account_id") == rec.get("account_id") and now - prev["at"] < 20):
                return provider  # same account, written moments ago: usage still moved
            _last[(path, provider)] = rec
            try:
                with open(path) as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
            data[provider] = rec
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w") as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        return provider  # pushed after the write, so the Desktop's /last read sees it
    except Exception:
        return None


def _observe_selected(agent, snapshot):
    """Write request-specific identity synchronously, before ContextVar teardown.

    The later observer hook must not overwrite it with the unchanged shared key.
    Observation failures never change a successful provider result.
    """
    agent._account_usage_observed_request = getattr(agent, '_account_usage_request_id', None)
    try:
        pool = getattr(agent, '_credential_pool', None)
        entry = next((e for e in pool.entries() if e.id == snapshot.entry_id), None) if pool else None
        rec = dict(entry_id=snapshot.entry_id, account_id=snapshot.account_id,
                   label=str(entry.label or '') if entry else '', at=time.time())
        with _lock:
            path = _state_path()
            request_id = getattr(agent, '_account_usage_request_id', None)
            if request_id:
                _observed_requests[(path, request_id)] = time.monotonic()
                while len(_observed_requests) > 1024:
                    _observed_requests.pop(next(iter(_observed_requests)))
            try:
                with open(path) as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    data = {}
            except (OSError, ValueError):
                data = {}
            data[snapshot.provider] = rec
            _last[(path, snapshot.provider)] = rec
            tmp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
            with open(tmp, 'w') as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        _push_changed(str(snapshot.provider or ""))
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
    ctx.on_unload(integration.unload)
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
    integration.abandon()
    log.warning("account-usage: load finished after core's deadline (%.1fs, %s) %s; account selection "
                "is refused in this process until Hermes restarts", time.perf_counter() - started, where,
                " ".join(f"{k}={v}s" for k, v in phases.items()))

