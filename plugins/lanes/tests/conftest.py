"""Isolate lanes plugin unit tests from any host Aurora Control Plane config.

Without this, running pytest on a host where HERMES_AURORA_PRIMARY=1 or
~/.hermes/aurora-cp.env is present can route api.change(...) test calls
(e.g. 'nope', 'product', babybear admit_per_day=17) to the live Control Plane.
"""
import pytest


@pytest.fixture(autouse=True)
def _disable_live_aurora(monkeypatch):
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0")
    for var in (
        "HERMES_CP_API_TOKEN",
        "HERMES_AURORA_CP_TOKEN",
        "HERMES_CONTROL_PLANE_TOKEN",
        "HERMES_AURORA_CP_URL",
        "HERMES_CONTROL_PLANE_URL",
    ):
        monkeypatch.delenv(var, raising=False)
