"""Token cost per slot and the slots each limit allows, against hand-computed fixtures and replica-shaped sqlite."""
import json
import sqlite3

import pytest

from throughput_under_test import slots as S
from throughput_under_test import throttle as T
from throughput_under_test.store import Store

NOW = 1_800_000_030
END = NOW // 60 * 60
START = END - T.SHARE_WINDOW_S  # 900 s

SCHEMA = """
CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT, current_run_id INTEGER);
CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, started_at REAL, ended_at REAL);
CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT, payload TEXT,
                          created_at REAL);
"""


def _replica(tmp_path, runs, name="default.db"):
    """runs: (task, status, started, ended, claim payload dict or None, is_current_run)."""
    db = tmp_path / name
    c = sqlite3.connect(db)
    c.executescript(SCHEMA)
    for n, (task, status, started, ended, claim, current) in enumerate(runs, 1):
        c.execute("INSERT OR REPLACE INTO tasks VALUES (?,?,?)", (task, status, n if current else None))
        c.execute("INSERT INTO task_runs VALUES (?,?,?,?)", (n, task, started, ended))
        if claim is not None:
            c.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?,?,?,?)",
                      (task, "claimed", json.dumps(claim), started - 1))
    c.commit()
    c.close()
    return db








def test_plan_hand_computed():
    # 900 s window. worker-1: 900k tokens over 9000 busy slot-seconds = 100 tokens per slot-second, 10 busy slots.
    # hub: 100k over 1000 = 100. worker-a1: 20k tokens but only 120 busy seconds: no cost of its own -> median 100.
    usage = {"worker-1": 900_000.0, "hub": 100_000.0, "worker-a1": 20_000.0}
    busy = {"worker-1": 9000.0, "hub": 1000.0, "worker-a1": 120.0}
    got = S.plan(1000.0, usage, busy)
    total, even = 1_020_000.0, 1 / 3
    share_w1 = T.EVEN_SHARE * even + (1 - T.EVEN_SHARE) * 900_000.0 / total
    assert got["worker-1"]["share"] == pytest.approx(share_w1, abs=1e-4)
    assert got["worker-1"]["tokens_per_slot_per_s"] == 100.0 and got["worker-1"]["cost_source"] == "measured"
    assert got["worker-1"]["by_throttle"] == int(share_w1 * 1000.0 / 100.0) == 7
    assert got["worker-1"]["avg_busy"] == 10.0 and "by_pacing" not in got["worker-1"]
    assert got["worker-1"]["allowed"] == 7
    assert got["worker-a1"]["cost_source"] == "fleet_median" and got["worker-a1"]["tokens_per_slot_per_s"] == 100.0
    assert sum(g["share"] for g in got.values()) == pytest.approx(1.0, abs=1e-3)


def test_plan_no_cap_zero_cap_and_unknown_cost():
    usage, busy = {"worker-1": 900_000.0}, {"worker-1": 9000.0}
    assert S.plan(None, usage, busy)["worker-1"]["allowed"] is None            # throttle off: nothing crossed out
    zero = S.plan(0.0, usage, busy)["worker-1"]
    assert (zero["by_throttle"], zero["allowed"]) == (0, 0)                    # level 100 %: every slot crossed out
    assert S.plan(1000.0, usage, busy)["worker-1"]["allowed"] == 10            # 1000 tokens/s / 100 per slot
    cold = S.plan(1000.0, {"worker-a3": 0.0}, {})["worker-a3"]                 # nothing measured anywhere
    assert cold["tokens_per_slot_per_s"] is None and cold["cost_source"] is None and cold["allowed"] is None







# Consumer tests inject an explicit reference CP backend; production is Aurora-only.
import pytest as _pytest
pytestmark = _pytest.mark.usefixtures("sqlite_stores")
