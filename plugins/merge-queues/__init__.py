"""Merge queues: native GitHub merge queues, merge trains and PR queues of configured repos, for the Desktop MQ chip.

The collector loop and REST API live in dashboard/plugin_api.py (loaded by the dashboard / Desktop serve process);
this agent-side half registers nothing: no tools, hooks or per-turn work.
"""


def register(ctx):  # noqa: ARG001 -- dashboard-only plugin
    return None
