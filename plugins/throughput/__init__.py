"""Throughput: per-minute tokens, sessions and cards by gateway for the Desktop throughput chip + panel.

The sampler (sampler.py) runs in one long-lived server process per Hermes root (gateway, Desktop serve or
dashboard; a file lock picks one). The REST API is dashboard/plugin_api.py. No agent tools or hooks.
"""
import logging

log = logging.getLogger("hermes.plugins.throughput")


def _register_throttle(ctx):
    """Every Hermes process on this root holds its model calls while the fleet's throttle says so (throttle.py)."""
    register_middleware = getattr(ctx, "register_middleware", None)
    if not callable(register_middleware):
        return  # an older core without middleware: the throttle is display-only there
    from . import sampler, throttle
    root = sampler.hermes_root()
    gate = throttle.Gate(root, sampler.series_path(root), hub_db=throttle.hub_db_path())
    register_middleware("llm_execution", gate.middleware)
    register_hook = getattr(ctx, "register_hook", None)
    if callable(register_hook):
        try:
            register_hook("kanban_start_gate", gate.start_gate)  # the dispatcher: no card starts over the cap
        except Exception:  # a core without the start gate: cards start as before, their calls are still paced
            log.info("throughput: this core has no kanban_start_gate hook; card starts are not throttled")
    # Not in a long-lived server process: core fires this hook synchronously for async callers too, so a hold
    # there would freeze the server's event loop, and with it the panel route that lowers the level.
    if callable(register_hook) and not sampler.eligible_process():
        try:
            register_hook("pre_auxiliary_call", gate.aux_hold)
        except Exception:  # a core without that hook: auxiliary calls are not held there
            log.info("throughput: this core has no pre_auxiliary_call hook; auxiliary calls are not throttled")


def _advisory_lifecycle(action):
    # Dashboard loads this plugin under a separate private package name. Own both
    # copies on plugin reload; do not import/start a dashboard just to stop it.
    import sys
    from . import advisory
    getattr(advisory, action)()
    dashboard = sys.modules.get("hermes_throughput_plugin.advisory")
    if dashboard is not None and dashboard is not advisory:
        getattr(dashboard, action)()


def _stop_advisory():
    _advisory_lifecycle("stop")


def _register_error_counter(ctx):
    """Every Hermes process counts its rate-limited model calls (errors.py); the sampler stores them per minute."""
    register_hook = getattr(ctx, "register_hook", None)
    if not callable(register_hook):
        return
    from . import errors, sampler
    try:
        register_hook("api_request_error", errors.hook(sampler.hermes_root()))
    except Exception:  # a core without the hook: churn still counts quota_exhausted runs
        log.info("throughput: this core has no api_request_error hook; 429s are not counted")


def register(ctx):
    from . import sampler
    _advisory_lifecycle("start")
    on_unload = getattr(ctx, "on_unload", None)
    if callable(on_unload):
        on_unload(_stop_advisory)
    try:
        _register_throttle(ctx)
    except Exception:  # never break plugin loading
        log.exception("throughput: throttle failed to register")
    try:
        _register_error_counter(ctx)
    except Exception:  # never break plugin loading
        log.exception("throughput: error counter failed to register")
    register_cli = getattr(ctx, "register_cli_command", None)
    if callable(register_cli):
        try:
            from . import cli
            register_cli("throttle", "Read or set the fleet's token cap (tokens/min)", cli.setup, cli.handler)
            register_cli("value", "Inspect, backfill or override Value Throughput scores", cli.setup_value, cli.handler_value)
        except Exception:  # never break plugin loading
            log.debug("throughput: CLI command registration failed", exc_info=True)
    if sampler.eligible_process():
        try:
            sampler.start()
        except Exception:  # never break plugin loading
            log.exception("throughput: sampler failed to start")
        try:
            from . import value_scorer
            value_scorer.start()
        except Exception:  # never break plugin loading
            log.exception("throughput: value scorer failed to start")
        on_unload = getattr(ctx, "on_unload", None)
        if callable(on_unload):
            try:
                on_unload(sampler.stop)
            except Exception:
                pass
            try:
                from . import value_scorer
                on_unload(value_scorer.stop)
            except Exception:
                pass
    return None
