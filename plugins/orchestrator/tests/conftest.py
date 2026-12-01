"""Isolate orchestrator unit tests from ambient host ~/.hermes config and Aurora env."""
import os
import pytest


@pytest.fixture(autouse=True)
def _isolate_orchestrator_env(monkeypatch, tmp_path):
    for key in tuple(os.environ):
        if key.startswith('HERMES_AURORA_') or key.startswith('HERMES_CP_') or key.startswith('HERMES_CONTROL_PLANE_'):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
