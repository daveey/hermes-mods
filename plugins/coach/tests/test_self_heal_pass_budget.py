"""The hub pass yields each early phase at its budget, so the queue drain, backstop and liveness still run."""
import json

import pytest

from test_self_heal_one_card import sh, env, defect, events, NOW  # noqa: F401 -- env is a fixture


def seed(e, n):
    fps = []
    for i in range(n):
        d = {**defect(symptom=f"separate failure {i}", at=NOW - 60), "fingerprint": f"budget-{i:04d}"}
        sh._defer_investigation(d, {"retry_at": sh._iso(NOW - 1)}, e.store)
        fps.append(d["fingerprint"])
    return fps


@pytest.fixture
def backlog(env, monkeypatch):
    monkeypatch.setattr(sh, "lane_config", lambda: {})
    monkeypatch.setattr(sh, "fold_pending_keys", lambda *a: None)
    clock = [1000.0]
    monkeypatch.setattr(sh.time, "monotonic", lambda: clock[0])
    return env, clock


def pending(e):
    with sh.contextlib.closing(sh._pending_db(e.store)) as db:
        return db.execute("SELECT count(*) FROM pending").fetchone()[0]


def capped_filer(seen, clock, cost):
    def filer(d, **kw):
        seen.append(d["fingerprint"])
        clock[0] += cost
        return {"action": "queued", "over_cap": True, "stop_pass": False}
    return filer


def test_retry_stops_at_budget_and_keeps_unvisited_rows(backlog):
    e, clock = backlog
    fps = seed(e, 6)
    seen = []
    sh.retry_deferred(e.store, now=NOW, filer=capped_filer(seen, clock, 250), seconds=600)
    assert len(seen) == 3  # started at 0, 250 and 500 s; the row in flight at the deadline finishes
    (stop,) = [r for r in events(e.store, "selfheal_pass_stopped") if r.get("why") == "time_budget"]
    assert (stop["visited"], stop["left"]) == (3, 3)
    assert pending(e) == 6
    assert set(json.loads((e.store.root / sh.BACKLOG_ATTEMPT_STATE).read_text())) == set(seen) <= set(fps)


def test_capped_tail_rotates_so_every_row_is_visited(backlog):
    e, clock = backlog
    fps = seed(e, 6)
    first, second = [], []
    sh.retry_deferred(e.store, now=NOW, filer=capped_filer(first, clock, 250), seconds=600)
    sh.retry_deferred(e.store, now=NOW + 3600, filer=capped_filer(second, clock, 250), seconds=600)
    # The head row is retried in priority order (it is what learns the cap); the rest go least-recently-attempted
    # first, so the two rows after it are ones the first pass never reached.
    assert second[0] == first[0]
    assert not set(second[1:]) & set(first)
    assert len(set(first) | set(second)) == 5
    third = []
    sh.retry_deferred(e.store, now=NOW + 7200, filer=capped_filer(third, clock, 250), seconds=600)
    assert set(first) | set(second) | set(third) == set(fps)


def test_order_is_priority_until_the_cap_denies(backlog):
    e, clock = backlog
    seed(e, 6)
    plain, budgeted = [], []
    uncapped = lambda seen: lambda d, **kw: seen.append(d["fingerprint"]) or {"action": "deferred", "stop_pass": False}
    sh.retry_deferred(e.store, now=NOW, filer=uncapped(plain))
    assert not (e.store.root / sh.BACKLOG_ATTEMPT_STATE).exists()  # unbounded callers keep no ordering state
    sh.retry_deferred(e.store, now=NOW, filer=capped_filer([], clock, 0), seconds=600)  # stamps every row
    sh.retry_deferred(e.store, now=NOW + 1, filer=uncapped(budgeted), seconds=600)
    assert budgeted == plain and len(plain) == 6


def test_attempt_state_drops_rows_that_left_the_queue(backlog):
    e, clock = backlog
    fps = seed(e, 3)
    sh.retry_deferred(e.store, now=NOW, filer=capped_filer([], clock, 0), seconds=600)
    with sh.contextlib.closing(sh._pending_db(e.store)) as db, db:
        db.execute("DELETE FROM pending WHERE fp=?", (fps[0],))
    sh.retry_deferred(e.store, now=NOW + 3600, filer=capped_filer([], clock, 0), seconds=600)
    assert set(json.loads((e.store.root / sh.BACKLOG_ATTEMPT_STATE).read_text())) == set(fps[1:])


@pytest.fixture
def lanes(env, monkeypatch):
    lane = sh.LaneState(env.store.root)
    fps = [f"lane-{i}" for i in range(5)]
    for i, fp in enumerate(fps):
        lane.update(fp, status="approved", fix_card=f"t_fix{i}", adopt_card=f"t_fix{i}", adopt_via="session")
    clock = [1000.0]
    monkeypatch.setattr(sh.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sh, "_follow_owner_fix", lambda *a, **kw: None)
    monkeypatch.setattr(sh, "_revalidate_adoption", lambda *a, **kw: None)
    seen = []
    cost = [400.0]

    def read(lane, store, fp, st, runner, now, via=""):
        seen.append(fp)
        clock[0] += cost[0]
        return None
    monkeypatch.setattr(sh, "_reconcile_fp", read)
    return env, fps, seen, cost


def test_reconcile_yields_at_budget_and_resumes_after_cursor(lanes):
    e, fps, seen, _ = lanes
    assert sh.reconcile(e.store, now=NOW, seconds=900) == []
    assert seen == fps[:3]
    (ev,) = events(e.store, "selfheal_reconcile_budget")
    assert (ev["visited"], ev["left"], ev["after"]) == (3, 2, fps[2])
    sh.reconcile(e.store, now=NOW + 300, seconds=900)
    assert seen == fps[:3] + fps[3:] + fps[:1]  # wraps: no lane waits more than a cycle
    assert json.loads((e.store.root / sh.RECONCILE_CURSOR_STATE).read_text()) == {"after": fps[0]}


def test_reconcile_full_cycle_clears_cursor(lanes):
    e, fps, seen, cost = lanes
    sh.reconcile(e.store, now=NOW, seconds=900)
    cost[0] = 0.0
    del seen[:]
    sh.reconcile(e.store, now=NOW + 300, seconds=900)
    assert seen == fps[3:] + fps[:3]
    assert json.loads((e.store.root / sh.RECONCILE_CURSOR_STATE).read_text()) == {}
    del seen[:]
    sh.reconcile(e.store, now=NOW + 600, seconds=900)
    assert seen == fps


def test_reconcile_reads_one_lane_even_when_the_first_exceeds_the_budget(lanes):
    e, fps, seen, cost = lanes
    cost[0] = 5000.0
    sh.reconcile(e.store, now=NOW, seconds=900)
    sh.reconcile(e.store, now=NOW + 300, seconds=900)
    assert seen == fps[:2]


def test_reconcile_unbounded_ignores_cursor(lanes):
    e, fps, seen, _ = lanes
    sh._save_json_state(e.store, sh.RECONCILE_CURSOR_STATE, {"after": fps[2]})
    sh.reconcile(e.store, now=NOW)
    assert seen == fps
    assert not events(e.store, "selfheal_reconcile_budget")


def test_vanished_cursor_lane_starts_from_the_top(lanes):
    e, fps, seen, cost = lanes
    cost[0] = 0.0
    sh._save_json_state(e.store, sh.RECONCILE_CURSOR_STATE, {"after": "lane-gone"})
    sh.reconcile(e.store, now=NOW, seconds=900)
    assert seen == fps


@pytest.mark.parametrize("cfg,want", [({}, (600, 900)),
                                      ({"retry_seconds": 120, "reconcile_seconds": "300"}, (120, 300)),
                                      ({"retry_seconds": 0, "reconcile_seconds": "soon"}, (600, 900))])
def test_cron_bounds_both_phases_and_reaches_the_drain(env, monkeypatch, cfg, want):
    monkeypatch.setattr(sh, "lane_config", lambda: cfg)
    monkeypatch.setattr(sh, "mode", lambda: "live")
    monkeypatch.setattr(sh, "remote_verify", lambda: None)
    monkeypatch.setattr(sh, "note_pull", lambda *a: None)
    got, phases = {}, []
    monkeypatch.setattr(sh, "retry_deferred", lambda *a, **kw: got.update(retry=kw.get("seconds")) or [])
    monkeypatch.setattr(sh, "sync", lambda *a, **kw: got.update(sync=kw.get("seconds")) or [])
    monkeypatch.setattr(sh, "drain", lambda *a: phases.append("drain") or [])
    sh.cron(env.root, store=env.store, now=NOW, pull_fn=lambda _: None,
            backstop_fn=lambda *a: phases.append("backstop") or [],
            liveness_fn=lambda *a, **kw: phases.append("liveness") or {"action": "ok"})
    assert (got["retry"], got["sync"]) == want
    assert phases == ["drain", "backstop", "liveness"]
