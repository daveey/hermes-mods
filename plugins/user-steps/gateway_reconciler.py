"""Background outbox reconciler for ``hermes gateway run`` local-platform sessions.

On split-process deployments (e.g. ``hermes-hub``), ``always_on_dashboard`` (`:9147`)
accepts HTTP decision clicks and commits ``dispatchState='pending'`` to ``ActionStore``,
while ``hermes gateway run`` owns ``local-*`` sessions and publishes
``plugins._published_gateway_message_injector`` without mounting the dashboard router.
This reconciler drains ``local-*`` / gateway-owned pending decisions inside the live
gateway process (including restoring ``startup_orphan_reap`` local sessions via
``gateway_delivery.call``) while remaining inert in CLI, worker, and dashboard processes.
"""
from __future__ import annotations

import contextvars
import importlib.util
import logging
import os
import threading
from pathlib import Path

log = logging.getLogger("user-steps")
GATEWAY_RECONCILE_INTERVAL_S = 5.0
RETRY_MAX_ATTEMPTS = 240


def _retry_interval_s() -> float:
    return float(os.environ.get("HERMES_USER_STEPS_RETRY_S", "15"))


def _load_owned_sibling(name: str, cache: dict):
    """Load a sibling module into a caller-owned dict (never mutating global sys.modules)."""
    if name in cache:
        return cache[name]
    if __package__:
        import importlib
        mod = importlib.import_module("." + name, __package__)
        cache[name] = mod
        cache["_package_owned"] = True
        return mod
    spec = importlib.util.spec_from_file_location(
        f"_user_steps_gw_priv_{name}_{id(cache)}",
        Path(__file__).with_name(name + ".py"),
    )
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    cache[name] = mod
    return mod


def _profile_live() -> bool:
    """Return False once the pinned Hermes profile home has been deleted/tombstoned."""
    try:
        from hermes_constants import assert_named_profile_home_live, get_hermes_home
    except ImportError:
        return True
    try:
        assert_named_profile_home_live(get_hermes_home())
    except FileNotFoundError:
        return False
    return True


def _has_store(core_mod) -> bool:
    is_aurora = getattr(core_mod, "is_aurora_actions", None)
    if callable(is_aurora) and is_aurora():
        return True
    h = core_mod.home()
    if (h / "user-steps" / "actions.sqlite3").is_file():
        return True
    req_db_fn = getattr(core_mod, "requests_db_path", None)
    req_db = req_db_fn(h) if callable(req_db_fn) else (h / "state" / "user-steps" / "requests.db")
    return Path(req_db).is_file()


def reconcile_once(*, core_mod=None, cards_mod=None, mirror_mod=None, gateway_mod=None,
                   min_retry_interval: float | None = None,
                   max_attempts: int = RETRY_MAX_ATTEMPTS,
                   _module_cache: dict | None = None) -> int:
    """Run one gateway-local outbox reconciliation pass when a gateway host is published."""
    try:
        from hermes_cli import plugins
    except ImportError:
        return 0
    if getattr(plugins, "_published_gateway_message_injector", None) is None:
        return 0
    if not _profile_live():
        return 0

    ephemeral_cache = _module_cache is None
    cache = {} if _module_cache is None else _module_cache
    try:
        core_mod = core_mod or _load_owned_sibling("core", cache)
        if not _has_store(core_mod):
            return 0

        # Scan read-only first so idle 5s ticks never open writable WAL/DDL transactions.
        ro_store = core_mod.ActionStore(read_only=True)
        pending = ro_store.pending_owners()
        if not pending:
            return 0

        gateway_mod = gateway_mod or _load_owned_sibling("gateway_delivery", cache)
        state_db = core_mod._state_db()
        eligible = []
        for recorded_owner in pending:
            sid = str((recorded_owner or {}).get("storedSessionId") or "")
            if not sid:
                continue
            try:
                if core_mod.server_owner(sid) != recorded_owner:
                    continue
                if not (sid.startswith("local-") or gateway_mod.owns_session(sid)):
                    continue
                if not core_mod._row(state_db, sid):
                    continue
            except Exception:
                continue
            eligible.append(recorded_owner)

        if not eligible:
            return 0

        cards_mod = cards_mod or _load_owned_sibling("cards", cache)
        mirror_mod = mirror_mod or _load_owned_sibling("kanban_mirror", cache)

        eff_interval = max(1.0, _retry_interval_s() or 15.0) if min_retry_interval is None else float(min_retry_interval)
        st = core_mod.ActionStore()
        mirror = mirror_mod.Mirror(core_mod, st)
        receiver = mirror_mod.Delivery(mirror, cards_mod.DecisionDelivery())
        done = 0
        for own in eligible:
            try:
                done += len(st.reconcile(own, receiver, max_attempts=max_attempts, min_retry_interval=eff_interval))
            except Exception:
                log.debug("Gateway decision outbox pass deferred for %s", own.get("storedSessionId"), exc_info=True)
        return done
    finally:
        if ephemeral_cache and not cache.get("_package_owned"):
            priv_mirror = cache.get("kanban_mirror")
            if priv_mirror is not None and hasattr(priv_mirror, "close_pool"):
                priv_mirror.close_pool()


def start(ctx, *, core_mod=None, cards_mod=None, mirror_mod=None,
          interval: float = GATEWAY_RECONCILE_INTERVAL_S,
          allow_in_tests: bool = False):
    """Attach a daemon reconciler to ``ctx`` that activates once ``_published_gateway_message_injector`` is set."""
    on_unload = getattr(ctx, "on_unload", None)
    if not callable(on_unload):
        return None
    if any(os.environ.get(k) for k in (
        "HERMES_KANBAN_TASK",
        "HERMES_KANBAN_WORKER_TASK",
        "HERMES_MANAGED_WORKER",
        "HERMES_USER_STEPS_OFF",
    )):
        return None
    if not allow_in_tests and os.environ.get("PYTEST_CURRENT_TEST"):
        return None

    stop = threading.Event()
    wake = threading.Event()
    owned_modules: dict = {}
    eff_wait = max(0.05 if allow_in_tests else 1.0, float(interval))
    captured_ctx = contextvars.copy_context()

    def is_live() -> bool:
        return captured_ctx.run(_profile_live)

    def loop():
        while not stop.is_set():
            wake.wait(eff_wait)
            wake.clear()
            if stop.is_set() or not is_live():
                return
            try:
                reconcile_once(
                    core_mod=core_mod,
                    cards_mod=cards_mod,
                    mirror_mod=mirror_mod,
                    _module_cache=owned_modules,
                )
            except Exception:
                log.exception("Gateway user-steps reconciler pass failed")

    thread = threading.Thread(
        target=lambda: captured_ctx.run(loop),
        name="user-steps-gateway-reconcile",
        daemon=True,
    )

    def unload():
        stop.set()
        wake.set()
        if thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=5.0)
        if not owned_modules.get("_package_owned"):
            priv_mirror = owned_modules.get("kanban_mirror")
            if priv_mirror is not None and hasattr(priv_mirror, "close_pool"):
                priv_mirror.close_pool()

    on_unload(unload)
    thread.start()
    return {"thread": thread, "stop": stop, "wake": wake, "unload": unload, "owned_modules": owned_modules}
