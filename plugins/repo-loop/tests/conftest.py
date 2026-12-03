"""Load the plugin package under a fixed name (its directory is not on sys.path as a package)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NAME = "repo_loop_under_test"

if NAME not in sys.modules:
    spec = importlib.util.spec_from_file_location(NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[NAME] = mod
    spec.loader.exec_module(mod)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "lane_snapshot.json"


@pytest.fixture(scope="session")
def snapshot():
    """Sanitized real control-plane read of one busy lane (see make_fixture.py)."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    for k in ("HERMES_AURORA_PRIMARY", "HERMES_AURORA_KANBAN", "HERMES_AURORA_THROUGHPUT", "HERMES_AURORA_SESSIONS",
              "HERMES_AURORA_CP_TOKEN", "HERMES_CP_API_TOKEN", "HERMES_CONTROL_PLANE_TOKEN"):
        monkeypatch.delenv(k, raising=False)
