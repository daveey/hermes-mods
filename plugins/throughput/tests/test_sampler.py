"""Sampler deltas: normal, counter reset, missing sample, deleted session; local state.db sampling."""
import sqlite3

import pytest

from throughput_under_test import sampler as S
from throughput_under_test.store import Store, counter_delta, spread

M = 1_800_000_000 // 60 * 60  # a minute boundary


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "series.sqlite")


def rows(store, gw, metric):
    with sqlite3.connect(store.path) as c:
        return c.execute("SELECT minute, value FROM minutes WHERE gateway=? AND metric=? ORDER BY minute",
                         (gw, metric)).fetchall()


def test_counter_delta_normal_and_reset():
    assert counter_delta(100, 250) == 150
    assert counter_delta(250, 40) == 0  # reset (or deleted rows): never negative
    assert counter_delta(5, 5) == 0


def test_spread_one_minute_short_gap_long_gap():
    assert spread(M, M + 60, 7) == [(M, 7)]
    assert spread(M, M + 180, 9) == [(M, 3), (M + 60, 3), (M + 120, 3)]
    long = spread(M, M + 600, 100)  # 10 minutes > SPREAD_MAX_MIN: missing, never 0
    assert long == [(M + 60 * i, None) for i in range(10)]
    assert spread(M, M, 5) == []


def test_observe_counter_normal(store):
    store.observe_counter("worker-1", "tokens_io", M, 1000, at=1)
    assert rows(store, "worker-1", "tokens_io") == []  # first reading is only a baseline
    store.observe_counter("worker-1", "tokens_io", M + 60, 1600, at=2)
    store.observe_counter("worker-1", "tokens_io", M + 120, 1700, at=3)
    assert rows(store, "worker-1", "tokens_io") == [(M, 600.0), (M + 60, 100.0)]


def test_observe_counter_reset_is_zero(store):
    store.observe_counter("worker-1", "sess_in", M, 500, at=1)
    store.observe_counter("worker-1", "sess_in", M + 60, 3, at=2)  # gateway restarted / counter reset
    store.observe_counter("worker-1", "sess_in", M + 120, 10, at=3)
    assert rows(store, "worker-1", "sess_in") == [(M, 0.0), (M + 60, 7.0)]


def test_missing_sample_is_null_not_zero(store):
    store.observe_counter("hub", "tokens_io", M, 0, at=1)
    store.observe_counter("hub", "tokens_io", M + 60, 10, at=2)
    # the machine stops reporting: the same report time comes back, nothing is written
    store.observe_counter("hub", "tokens_io", M + 120, 10, at=2)
    assert rows(store, "hub", "tokens_io") == [(M, 10.0)]
    # it comes back 20 minutes later: the gap is stored as missing
    store.observe_counter("hub", "tokens_io", M + 60 * 21, 500, at=3)
    r = rows(store, "hub", "tokens_io")
    assert r[0] == (M, 10.0)
    assert r[1:] == [(M + 60 * i, None) for i in range(1, 21)]
    b = store.bucketed(M, M + 60 * 21, 60)[("hub", "tokens_io")]
    assert b[0] == 10.0 and b[1:] == [None] * 20


def test_short_gap_is_spread(store):
    store.observe_counter("hub", "tokens_io", M, 0, at=1)
    store.observe_counter("hub", "tokens_io", M + 180, 90, at=2)
    assert rows(store, "hub", "tokens_io") == [(M, 30.0), (M + 60, 30.0), (M + 120, 30.0)]


def test_gap_fill_never_erases_data(store):
    store.put("hub", "tokens_io", [(M + 60, 5.0)])
    store.record_delta("hub", "tokens_io", M, M + 600, None)
    assert dict(rows(store, "hub", "tokens_io"))[M + 60] == 5.0





def make_state_db(path, sessions):
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, source TEXT, started_at REAL NOT NULL, "
              "ended_at REAL, input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, "
              "cache_read_tokens INTEGER DEFAULT 0, cache_write_tokens INTEGER DEFAULT 0)")
    c.executemany("INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?)", sessions)
    c.commit()
    c.close()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t








def test_registry_counters_skip_self_and_bad_values(tmp_path):
    st = Store(tmp_path / "s.sqlite")
    clock = Clock(M + 2)
    metrics = {"at": 1, "tokens_io_total": 100, "tokens_cache_total": -5, "sessions_started_total": True,
               "sessions_ended_total": "7"}
    reg = {"me": "hub", "machines": {"hub": {"metrics": {"at": 1, "tokens_io_total": 1}},
                                     "worker-2": {"metrics": metrics}}}
    smp = S.Sampler(tmp_path / "nohome", st, registry=lambda: reg, clock=clock)
    smp.tick()
    metrics.update(at=2, tokens_io_total=160)
    clock.t = M + 62
    smp.tick()
    assert rows(st, "worker-2", "tokens_io") == [(M, 60.0)]
    for bad in ("tokens_cache", "sess_in", "sess_out"):
        assert rows(st, "worker-2", bad) == []
    assert rows(st, "hub", "tokens_io") == []  # the local gateway comes from its state.db, not the registry





def test_eligible_process():
    assert S.eligible_process(["hermes", "gateway", "run"], {})
    assert S.eligible_process(["hermes", "serve", "--isolated"], {})
    assert S.eligible_process(["main.py", "--quiet", "dashboard"], {})
    assert not S.eligible_process(["hermes", "chat", "-q", "hi"], {})
    assert not S.eligible_process(["hermes"], {})
    assert not S.eligible_process(["hermes", "gateway", "run"], {"HERMES_KANBAN_TASK": "t_1"})
    assert not S.eligible_process(["hermes", "gateway", "run"], {"HERMES_CONTROL_PLANE_RUN_ID": "run-1"})
    assert not S.eligible_process(["hermes", "gateway", "run"], {"HERMES_WORKER_RUN_ID": "run-2"})
    assert not S.eligible_process(["hermes", "gateway", "run"], {"HERMES_VETTER_RUN": "1"})
    assert not S.eligible_process(["hermes", "gateway", "run", "--quiet", "--idle-exit"], {})
    assert not S.eligible_process(
        ["hermes", "gateway", "run"],
        {"HERMES_HOME": "/Users/daveey/Library/Caches/hermes-worker/work/01e72b01/.hermes"},
    )
    assert S.eligible_process(["hermes", "gateway", "run"], {"HERMES_DISABLE_LAZY_INSTALLS": "1"})


def test_one_sampler_per_root(tmp_path, monkeypatch):
    """Two sampler threads on one root: the file lock lets only one tick."""
    import threading
    import time
    ticks = []
    monkeypatch.setattr(S.Sampler, "tick", lambda self: ticks.append(threading.current_thread().ident))
    stops = [threading.Event(), threading.Event()]
    threads = [threading.Thread(target=S._loop, args=(ev, tmp_path), daemon=True) for ev in stops]
    for t in threads:
        t.start()
    time.sleep(0.5)
    assert len(set(ticks)) == 1
    for ev in stops:
        ev.set()
    for t in threads:
        t.join(5)
    assert not any(t.is_alive() for t in threads)


def test_tick_writes_the_fleet_limit_file_for_the_worker_autoscaler(tmp_path, monkeypatch):
    """Each sampler minute rewrites cache/throughput/fleet-limit.json (slotgate.write_fleet_limit), read by the
    hub's worker autoscaler; a gateway without a hub link still writes its own view."""
    import json
    from throughput_under_test import slotgate, throttle
    monkeypatch.setenv("HERMES_HUB_STATE", str(tmp_path / "no-hub"))
    root = tmp_path / "home"
    root.mkdir()
    throttle.write_cap(root, 300.0, M - 10)
    st = Store(tmp_path / "s.sqlite")
    S.Sampler(root, st, registry=lambda: {"me": "hub", "machines": {}}, clock=Clock(M + 2)).tick()
    data = json.loads(slotgate.fleet_limit_path(root).read_text())
    assert data["at"] == M + 2 and data["cap_per_s"] == 300.0 and data["version"] == 1
pytestmark = pytest.mark.usefixtures("sqlite_stores")
