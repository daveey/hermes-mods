"""Repo loop: server-side view model of a lane's repo-optimization loop for the Desktop /loops page.

The REST API lives in dashboard/plugin_api.py (dashboard / Desktop serve process). This agent-side half registers
nothing: no tools, hooks or per-turn work.
"""


def register(ctx):  # noqa: ARG001 -- dashboard-only plugin
    return None
