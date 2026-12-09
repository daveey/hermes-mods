"""Tokens per slot for control-plane workers, and the /v1/throttle merge.

Stateless EC2 workers run cards from Aurora, not the Board replicas ``slots.payload`` reads, so the Gateway Workers
popover showed ``TOK/SLOT -`` for every busy worker. ``slots.control_plane_payload`` measures them from the control
plane's busy slot-seconds and this gateway's token series.
"""
import importlib.util
import threading
from pathlib import Path

import pytest

from throughput_under_test import slots as SL
from throughput_under_test.store import Store

M = 1_800_000_000 // 60 * 60
API = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


class CP:
    def __init__(self, workers):
        self.workers = workers
        self.calls = []

    def __call__(self, path, params=None):
        self.calls.append((path, params))
        assert path == "/v1/workers/usage"
        return {"at": "2027-01-15T08:00:00+00:00", "workers": self.workers}


def worker(name, busy):
    return {"worker_id": name, "host_type": "ec2-asg", "busy_s_window": busy}


def test_cost_per_slot_measured_from_control_plane_busy_time(tmp_path):
    st = Store(tmp_path / "s.sqlite")
    now = M + 30 * 60 + 5
    until = int(now) // 60 * 60
    st.put("worker-a3", "tokens_io", [(until - 600, 90_000.0), (until - 300, 90_000.0)])
    st.put("hub", "tokens_io", [(until - 60, 100.0)])
    cp = CP([worker("worker-a3", 1800.0),   # 180k tokens over 1800 busy s = 100 tok/s per slot
             worker("worker-a4", 900.0),    # busy, no token observation in the window: not measured, never 0
             worker("worker-a5", 0.0)])     # idle
    got = SL.control_plane_payload(st, cp, None, now)
    assert set(got["gateways"]) == {"worker-a3"}
    row = got["gateways"]["worker-a3"]
    assert row["tokens_per_slot_per_s"] == 100.0 and row["cost_source"] == "measured"
    assert got["source"] == "control_plane" and got["pacing"] is None
    assert cp.calls == [("/v1/workers/usage", {"window_s": SL.throttle.SHARE_WINDOW_S})]


def test_nothing_busy_is_no_payload(tmp_path):
    st = Store(tmp_path / "s.sqlite")
    assert SL.control_plane_payload(st, CP([worker("worker-a3", 0.0)]), None, M) is None
    assert SL.control_plane_payload(st, CP([]), None, M) is None


@pytest.fixture
def api(local_api_stores):
    pytest.importorskip("fastapi")
    spec = importlib.util.spec_from_file_location("throughput_api_cp_under_test", API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    local_api_stores(mod.pkg())
    return mod


def test_control_plane_resolution_never_deadlocks_and_is_cached(api, tmp_path, monkeypatch):
    """Regression: resolving the getter took the module lock and then called pkg(), which takes it too."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    sampler, _ = api._services()
    out = []
    t = threading.Thread(target=lambda: out.append(api._control_plane(sampler, tmp_path)), daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "_control_plane deadlocked"
    assert len(out) == 1 and callable(out[0])
    assert "cp" in api._state and api._control_plane(sampler, tmp_path) is out[0]

# Consumer tests inject an explicit reference CP backend; production is Aurora-only.
import pytest as _pytest
pytestmark = _pytest.mark.usefixtures("sqlite_stores")
