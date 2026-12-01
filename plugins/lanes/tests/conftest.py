"""Never let host Aurora enrollment route fixture tests to the control plane."""
import os

import pytest

# Some suites import plugin_api during collection, before fixtures execute.
os.environ['HERMES_AURORA_KANBAN'] = '0'
os.environ['HERMES_AURORA_PRIMARY'] = '0'


@pytest.fixture(autouse=True)
def _disable_live_aurora(monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_KANBAN', '0')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    for var in (
        'HERMES_CP_API_TOKEN',
        'HERMES_AURORA_CP_TOKEN',
        'HERMES_CONTROL_PLANE_TOKEN',
        'HERMES_AURORA_CP_URL',
        'HERMES_CONTROL_PLANE_URL',
    ):
        monkeypatch.delenv(var, raising=False)
