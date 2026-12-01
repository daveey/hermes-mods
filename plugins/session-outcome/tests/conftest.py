"""Never inherit a worker's live Aurora configuration in library tests."""
import pytest


@pytest.fixture(autouse=True)
def isolated_aurora(tmp_path, monkeypatch):
    # The adapter also discovers aurora-cp.env under HERMES_HOME. Individual
    # Aurora tests opt in only after installing a fake client.
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0")
