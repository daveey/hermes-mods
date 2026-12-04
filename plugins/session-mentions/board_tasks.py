"""Fail-closed boundary for the retired opt-in Board replica transport.

No network credentials, owner writes, board imports, or live-state claims.
"""
from __future__ import annotations

import re


def enabled():
    try:
        from hermes_cli.config import load_config
    except ImportError:  # standalone plugin tests / older non-core hosts
        return False
    return load_config().get("session_mentions", {}).get("task_transport") == "board_replica"


def target_parts(args):
    target = str(args.get("target") or "").strip()
    board, gateway = args.get("board"), args.get("gateway")
    if target.startswith("@task:"):
        match = re.fullmatch(r"@task:([a-zA-Z0-9_-]+)(?:@([a-zA-Z0-9_.-]+))?/(t_[a-zA-Z0-9]+)", target)
        if not match:
            raise ValueError("Invalid task reference")
        b, g, target = match.groups()
        if board and board != b or gateway and g and gateway != g:
            raise ValueError("Conflicting board/gateway selectors")
        board, gateway = b, g or gateway
    elif ":" in target:
        g, target = target.split(":", 1)
        if gateway and gateway != g:
            raise ValueError("Conflicting gateway selectors")
        gateway = g
    if target and not re.fullmatch(r"t_[a-zA-Z0-9]+", target):
        raise ValueError("Invalid task id")
    return board, gateway, target


def handle(args):
    """Refuse the retired transport before opening any authority or replica."""
    return {"ok": False, "rejection": "replica_transport_retired",
            "error": "Board replica transport has been retired. Select an explicitly supported "
                     "task transport; this request was not read, written, or rerouted."}
