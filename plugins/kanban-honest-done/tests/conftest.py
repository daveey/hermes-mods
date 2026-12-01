"""Legacy tests exercise SQLite; remote tests opt in explicitly."""
import pytest


@pytest.fixture(autouse=True)
def storage_mode(monkeypatch):
    # A worker's inherited deployment mode must not select its live CP endpoint
    # in unit tests. Explicit zeroes also override runtime aurora-cp.env defaults.
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    monkeypatch.setenv('HERMES_AURORA_KANBAN', '0')
