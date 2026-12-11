"""Throughput: per-minute tokens (`hermes-llm`), cards (Aurora CP), and Net Product Value for Desktop HUD.

Token pacing and routing live in `hermes-llm`; this plugin contributes the dashboard REST API
(`dashboard/plugin_api.py`), CLI commands (`hermes throttle`, `hermes value`), and background value scorer.
"""
import logging

log = logging.getLogger("hermes.plugins.throughput")


def _advisory_lifecycle(action: str) -> None:
    import sys
    from . import advisory
    getattr(advisory, action)()
    dashboard = sys.modules.get("hermes_throughput_plugin.advisory")
    if dashboard is not None and dashboard is not advisory:
        getattr(dashboard, action)()


def _stop_advisory() -> None:
    _advisory_lifecycle("stop")


def register(ctx):
    from . import store
    _advisory_lifecycle("start")
    on_unload = getattr(ctx, "on_unload", None)
    if callable(on_unload):
        on_unload(_stop_advisory)
    register_cli = getattr(ctx, "register_cli_command", None)
    if callable(register_cli):
        try:
            from . import cli
            register_cli("throttle", "Read or set hermes-llm fleet token pacing (tokens/min)", cli.setup, cli.handler)
            register_cli("value", "Inspect, backfill or override Value Throughput scores", cli.setup_value, cli.handler_value)
        except Exception:
            log.debug("throughput: CLI command registration failed", exc_info=True)
    if store.eligible_process():
        try:
            from . import value_scorer
            value_scorer.start()
        except Exception:
            log.exception("throughput: value scorer failed to start")
        if callable(on_unload):
            try:
                from . import value_scorer
                on_unload(value_scorer.stop)
            except Exception:
                pass
    return None
