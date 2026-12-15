"""Fail-closed boundary for the retired opt-in Board replica transport.

No network credentials, owner writes, board imports, or live-state claims.
"""
from __future__ import annotations


def enabled():
    try:
        from hermes_cli.config import load_config
        cfg = load_config() or {}
    except ImportError:  # standalone plugin tests / older non-core hosts
        return False
    return (cfg.get("session_mentions") or {}).get("task_transport") == "board_replica"


def handle(args):
    """Refuse the retired transport before opening any authority or replica."""
    return {"ok": False, "rejection": "replica_transport_retired",
            "error": "Board replica transport has been retired. Select an explicitly supported "
                     "task transport; this request was not read, written, or rerouted."}
