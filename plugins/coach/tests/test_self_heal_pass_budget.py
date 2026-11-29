"""The hub pass yields each early phase at its budget, so the queue drain, backstop and liveness still run."""
import json
import subprocess
from types import SimpleNamespace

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


# ── review 6100817912: the loops after reconcile, pacing/cross-board order, the hub's real wiring, hint files ──
class Shows:
    """Runner for `hermes kanban show/comment`: counts calls and charges the fake clock per subprocess."""

    def __init__(self, clock, cost, tasks):
        self.clock, self.cost, self.tasks, self.shown, self.comments = clock, cost, tasks, [], []

    def __call__(self, argv, capture_output=True, text=True, input=None, timeout=None):
        argv = list(argv)
        self.clock[0] += self.cost
        if "show" in argv:
            tid = argv[argv.index("show") + 1]
            self.shown.append(tid)
            task = self.tasks.get(tid)
            if task is None:
                return SimpleNamespace(returncode=1, stdout="", stderr="database is locked")
            return SimpleNamespace(returncode=0, stdout=json.dumps({"task": {"id": tid, **task}}), stderr="")
        if "comment" in argv:
            self.comments.append(argv[argv.index("comment") + 1])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr=f"unexpected {argv[:4]}")


OLD_STEP = '6. Post the result: `env HERMES_HOME="$HOME/.hermes" hermes inbox post --type selfheal-result --body -`'


@pytest.fixture
def open_lanes(env, monkeypatch):
    lane = sh.LaneState(env.store.root)
    fps = [f"lane-{i:02d}" for i in range(12)]
    for i, fp in enumerate(fps):
        lane.update(fp, status="approved", fix_card=f"t_fix{i:02d}")
    clock = [1000.0]
    monkeypatch.setattr(sh.time, "monotonic", lambda: clock[0])
    return env, fps, clock, lane


def test_sweep_records_a_clean_or_ended_card_and_never_shows_it_again(open_lanes):
    e, fps, clock, lane = open_lanes
    tasks = {f"t_fix{i:02d}": {"status": "running", "body": "current brief"} for i in range(12)}
    tasks["t_fix00"]["status"] = "done"  # clean ended bodies are definitive too, not tried forever
    tasks["t_fix01"] = {"status": "done", "body": OLD_STEP}  # ended: no note, but it may be reopened
    tasks["t_fix02"] = {"status": "running", "body": OLD_STEP}
    del tasks["t_fix03"]  # unreadable: not definitive
    r = Shows(clock, 0, tasks)
    assert sh.sweep_inbox_steps(e.store, r) == [("lane-02", "t_fix02")]
    assert len(r.shown) == 12 and r.comments == ["t_fix02"]
    assert lane.get("lane-00")["inbox_step_clean"] == "t_fix00"
    assert not any("inbox_step_clean" in lane.get(f"lane-0{i}") for i in (1, 2, 3))
    del r.shown[:]
    assert sh.sweep_inbox_steps(e.store, r) == []
    assert sorted(r.shown) == ["t_fix01", "t_fix03"] and r.comments == ["t_fix02"]  # the two not definitive
    tasks["t_fix01"]["status"] = "running"  # reopened with the retired step still in its body
    assert sh.sweep_inbox_steps(e.store, r) == [("lane-01", "t_fix01")]
    del tasks["t_fix01"]
    lane.update("lane-00", fix_card="t_fix99")  # a new owner card is a new read
    tasks["t_fix99"] = {"status": "running", "body": OLD_STEP}
    del r.shown[:]
    assert sh.sweep_inbox_steps(e.store, r) == [("lane-00", "t_fix99")]
    assert sorted(r.shown) == ["t_fix03", "t_fix99"]


def test_sweep_does_not_let_refused_comments_or_unreachable_cards_hold_the_head(open_lanes, monkeypatch):
    """Review 6100965741 point 2: three cards whose comment is refused, ahead of six that need the note."""
    e, fps, clock, lane = open_lanes
    monkeypatch.setattr(sh, "_this_gateway_names", lambda: {"this-host"})
    lane.update("lane-11", board="elsewhere:default")  # another gateway's card: unreachable from here
    tasks = {f"t_fix{i:02d}": {"status": "running", "body": OLD_STEP} for i in range(9)}

    class Refusing(Shows):
        def __call__(self, argv, **kw):
            argv = list(argv)
            if "comment" in argv and argv[argv.index("comment") + 1] in ("t_fix00", "t_fix01", "t_fix02"):
                self.clock[0] += self.cost
                return SimpleNamespace(returncode=1, stdout="", stderr="refused")
            return super().__call__(argv, **kw)
    r = Refusing(clock, 20, tasks)
    for _ in range(5):
        sh.sweep_inbox_steps(e.store, r, seconds=120)
    assert sorted(r.comments) == [f"t_fix{i:02d}" for i in range(3, 9)]
    assert "inbox_step_tried" in lane.get("lane-00") and "inbox_step_tried" in lane.get("lane-11")
    assert "inbox_step_clean" not in lane.get("lane-11")


def test_sweep_stops_at_its_deadline_and_reaches_every_card_over_passes(open_lanes):
    e, fps, clock, lane = open_lanes
    r = Shows(clock, 50, {})  # every card unreadable: the worst case, nothing becomes definitive
    seen = []
    for _ in range(4):
        del r.shown[:]
        sh.sweep_inbox_steps(e.store, r, seconds=120)
        assert len(r.shown) == 3  # started at 0, 50 and 100 s
        seen += r.shown
    assert sorted(seen) == sorted(f"t_fix{i:02d}" for i in range(12))  # least-recently-tried first: no repeats
    assert [(x["visited"], x["left"]) for x in events(e.store, "selfheal_inbox_sweep_budget")] == [(3, 9)] * 4


def test_sync_budget_bounds_reconcile_and_the_sweep_on_the_first_and_later_passes(open_lanes, monkeypatch):
    """The reviewer's probe: 12 approved lanes, 300 s per show, sync(seconds=900), two passes. Real sync, real
    reconcile loop and real sweep; only the per-lane owner read is replaced by one that costs a show."""
    e, fps, clock, lane = open_lanes
    monkeypatch.setattr(sh, "lane_config", lambda: {})
    monkeypatch.setattr(sh, "_follow_owner_fix", lambda *a, **kw: None)
    read = []

    def owner_read(lane, store, fp, st, runner, now, via=""):
        read.append(fp)
        clock[0] += 300
    monkeypatch.setattr(sh, "_reconcile_fp", owner_read)
    r = Shows(clock, 300, {f"t_fix{i:02d}": {"status": "running", "body": "current brief"} for i in range(12)})
    t0 = clock[0]
    sh.sync(e.store, runner=r, now=NOW, seconds=900)
    assert read == fps[:3]  # sync forwards the budget to reconcile
    assert len(r.shown) == 1  # 300 s per show against the sweep's 120 s
    assert clock[0] - t0 == 1200
    t1 = clock[0]
    sh.sync(e.store, runner=r, now=NOW + 3600, seconds=900)
    assert read == fps[:6] and len(r.shown) == 2 and len(set(r.shown)) == 2
    assert clock[0] - t1 == 1200
    assert len(events(e.store, "selfheal_inbox_sweep_budget")) == 2


def test_sync_without_a_budget_reads_every_lane(open_lanes, monkeypatch):
    e, fps, clock, lane = open_lanes
    monkeypatch.setattr(sh, "lane_config", lambda: {})
    monkeypatch.setattr(sh, "_follow_owner_fix", lambda *a, **kw: None)
    read = []
    monkeypatch.setattr(sh, "_reconcile_fp", lambda lane, store, fp, *a, **kw: read.append(fp))
    r = Shows(clock, 300, {})
    sh.sync(e.store, runner=r, now=NOW)
    assert read == fps and len(r.shown) == 12
    assert not events(e.store, "selfheal_inbox_sweep_budget")


def test_sync_budget_bounds_the_proposed_loop_and_rotates(env, monkeypatch):
    lane = sh.LaneState(env.store.root)
    fps = [f"prop-{i}" for i in range(5)]
    for fp in fps:
        lane.update(fp, status="proposed", card=f"t_{fp}")
    clock = [1000.0]
    monkeypatch.setattr(sh.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(sh, "lane_config", lambda: {})
    asked = []

    def outcome(fp, runner=None):
        asked.append(fp)
        clock[0] += 50
        return {"state": "open"}
    monkeypatch.setattr(sh, "inbox_outcome", outcome)
    sh.sync(env.store, runner=None, now=NOW, auto=False, seconds=900)
    assert asked == fps[:3]
    sh.sync(env.store, runner=None, now=NOW + 3600, auto=False, seconds=900)
    assert asked[3:] == fps[3:] + fps[:1]  # least-recently-checked first
    assert [(x["visited"], x["left"]) for x in events(env.store, "selfheal_proposed_budget")] == [(3, 2), (3, 2)]
    del asked[:]
    sh.sync(env.store, runner=None, now=NOW + 7200, auto=False)
    assert asked == fps  # unbudgeted: lane order, no stop


def paced_filer(seen, clock, cost):
    def filer(d, **kw):
        seen.append(d["fingerprint"])
        clock[0] += cost
        return {"action": "queued", "why": "intraday pacing", "stop_pass": False}
    return filer


def test_pacing_denial_rotates_the_tail_like_the_cap(backlog):
    """Reviewer probe 2: 8 rows, 600 s budget, four hourly passes that pacing denies."""
    e, clock = backlog
    fps = seed(e, 8)
    seen = []
    for hour in range(4):
        sh.retry_deferred(e.store, now=NOW + hour * 3600, filer=paced_filer(seen, clock, 250), seconds=600)
    assert len(seen) == 12 and set(seen) == set(fps)


def test_pacing_denial_keeps_rows_pacing_does_not_apply_to_in_priority_order(backlog):
    e, clock = backlog
    seed(e, 5)
    urgent = {**defect(symptom="dispatcher down", component="kanban", at=NOW - 60), "fingerprint": "budget-urgent",
              "source": "digest", "p_defect": 0.1}  # lowest priority, but exempt from pacing (backlog_bypass)
    sh._defer_investigation(urgent, {"retry_at": sh._iso(NOW - 1)}, e.store)
    sh.retry_deferred(e.store, now=NOW, filer=capped_filer([], clock, 0), seconds=600)  # stamp every row
    with sh.contextlib.closing(sh._pending_db(e.store)) as db:
        assert db.execute("SELECT count(*) FROM pending").fetchone()[0] == 6
    plain, seen = [], []

    def filer(d, **kw):
        seen.append(d["fingerprint"])
        clock[0] += 250
        if d["fingerprint"] == "budget-urgent":
            return {"action": "deferred", "stop_pass": False}
        return {"action": "queued", "why": "intraday pacing", "stop_pass": False}
    sh.retry_deferred(e.store, now=NOW + 1, filer=lambda d, **kw: plain.append(d["fingerprint"]) or
                      {"action": "deferred", "stop_pass": False})
    assert plain[-1] == "budget-urgent"
    sh.retry_deferred(e.store, now=NOW + 3600, filer=filer, seconds=600)
    assert seen[:2] == [plain[0], "budget-urgent"]  # the one row that can still file comes next


def test_cap_on_one_board_keeps_priority_order_for_rows_of_another_board(backlog, monkeypatch):
    """Reviewer probe 3: default board at its cap, bb rows file on their own board in priority order."""
    e, clock = backlog
    monkeypatch.setattr(sh, "remote_verify", lambda: False)  # bb rows route to the bb board
    seed(e, 3)
    bb = []
    for i, p in enumerate((0.3, 0.9, 0.6)):
        d = {**defect(symptom=f"bb failure {i}", component="bb", at=NOW - 60, p_defect=p),
             "fingerprint": f"budget-bb-{i}"}
        sh._defer_investigation(d, {"retry_at": sh._iso(NOW - 1)}, e.store)
        bb.append(d["fingerprint"])
    plain = []
    sh.retry_deferred(e.store, now=NOW, filer=lambda d, **kw: plain.append(d["fingerprint"]) or
                      {"action": "deferred", "stop_pass": False})
    want = [fp for fp in plain if fp in bb]

    def filer_for(seen):
        def filer(d, **kw):
            seen.append(d["fingerprint"])
            if d["component"] == "bb":
                return {"action": "deferred", "stop_pass": False}
            return {"action": "queued", "over_cap": True, "stop_pass": False}
        return filer
    # Stamp the bb rows unevenly, so an attempt-ordered re-sort would visit them in a different order.
    sh._save_json_state(e.store, sh.BACKLOG_ATTEMPT_STATE, {want[0]: NOW - 10, want[1]: NOW - 500, want[2]: NOW - 90})
    seen = []
    sh.retry_deferred(e.store, now=NOW + 3600, filer=filer_for(seen), seconds=600)
    assert [fp for fp in seen if fp in bb] == want
    tail = seen[next(i for i, fp in enumerate(seen) if fp not in bb) + 1:]  # after the default board's denial
    later_bb = [fp for fp in tail if fp in bb]
    assert later_bb and tail[:len(later_bb)] == later_bb  # they go before the capped board's remaining rows


def test_ranked_rollout_forwards_the_budget(env, monkeypatch):
    """The hub runs backlog_ranked: retry_deferred's locked path must pass `seconds` on."""
    seed(env, 6)
    monkeypatch.setattr(sh, "lane_config", lambda: {"backlog_ranked": True})
    monkeypatch.setattr(sh, "fold_pending_keys", lambda *a: None)
    monkeypatch.setattr(sh, "refresh_backlog_report", lambda *a: None)
    monkeypatch.setattr(sh, "dupe_model", lambda: ("fixture", "fixture"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout='{"severity": 3}'))
    clock = [1000.0]
    monkeypatch.setattr(sh.time, "monotonic", lambda: clock[0])
    seen = []
    sh.retry_deferred(env.store, now=NOW, filer=capped_filer(seen, clock, 250), seconds=600)
    assert len(seen) == 3 and pending(env) == 6
    assert [r["why"] for r in events(env.store, "selfheal_pass_stopped")] == ["time_budget"]


def test_cursor_write_failure_does_not_leave_the_pass(lanes, monkeypatch):
    e, fps, seen, _ = lanes
    real = sh._save_json_state

    def failing(store, name, state):
        if name == sh.RECONCILE_CURSOR_STATE:
            raise OSError(28, "No space left on device")
        return real(store, name, state)
    monkeypatch.setattr(sh, "_save_json_state", failing)
    assert sh.reconcile(e.store, now=NOW, seconds=900) == []  # yields
    assert seen == fps[:3]
    (a,) = events(e.store, "selfheal_hint_write_error")
    assert a["state"] == sh.RECONCILE_CURSOR_STATE and "No space" in a["error"]


def test_attempt_write_failure_keeps_rows_and_results(backlog, monkeypatch):
    e, clock = backlog
    seed(e, 3)
    monkeypatch.setattr(sh, "_save_json_state", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
    seen = []
    assert len(sh.retry_deferred(e.store, now=NOW, filer=capped_filer(seen, clock, 0), seconds=600)) == 3
    assert pending(e) == 3 and events(e.store, "selfheal_hint_write_error")


def test_malformed_attempt_stamp_sorts_as_never_attempted(backlog):
    e, clock = backlog
    fps = seed(e, 4)
    seen = []
    sh.retry_deferred(e.store, now=NOW, filer=capped_filer(seen, clock, 0), seconds=600)
    order = list(seen)
    sh._save_json_state(e.store, sh.BACKLOG_ATTEMPT_STATE,
                        {order[1]: NOW, order[2]: "last tuesday", order[3]: [1], order[0]: NOW})
    del seen[:]
    sh.retry_deferred(e.store, now=NOW + 3600, filer=capped_filer(seen, clock, 0), seconds=600)
    assert seen == [order[0], order[2], order[3], order[1]] and pending(e) == 4
    assert set(fps) == set(seen)


def test_sweep_does_not_let_ended_cards_with_the_step_hold_the_head(open_lanes):
    e, fps, clock, lane = open_lanes
    tasks = {f"t_fix{i:02d}": {"status": "done" if i < 6 else "running", "body": OLD_STEP} for i in range(12)}
    r = Shows(clock, 20, tasks)
    for _ in range(3):
        sh.sweep_inbox_steps(e.store, r, seconds=120)
    assert sorted(r.comments) == [f"t_fix{i:02d}" for i in range(6, 12)]


# ── review 6100965741: the can-file judgement ──
def paced_except(seen, clock, cost, free=()):
    def filer(d, **kw):
        seen.append(d["fingerprint"])
        clock[0] += cost
        if d["fingerprint"] in free:
            return {"action": "deferred", "stop_pass": False}
        return {"action": "queued", "why": "intraday pacing", "stop_pass": False}
    return filer


def priority_order(e):
    plain = []
    sh.retry_deferred(e.store, now=NOW + 1, filer=lambda d, **kw: plain.append(d["fingerprint"]) or
                      {"action": "deferred", "stop_pass": False})
    return plain


@pytest.mark.parametrize("action,keeps", [("stale_runtime", True), ("not_deployed", True), ("file", False),
                                          ("skip", False)])
def test_pacing_keeps_a_backport_or_undeployed_row_in_priority_order(backlog, monkeypatch, action, keeps):
    e, clock = backlog
    seed(e, 5)
    sh.retry_deferred(e.store, now=NOW, filer=capped_filer([], clock, 0), seconds=600)  # stamp every row
    plain = priority_order(e)
    special = plain[2]
    sh._save_json_state(e.store, sh.BACKLOG_ATTEMPT_STATE, {fp: NOW - i for i, fp in enumerate(plain)})
    asked = []
    monkeypatch.setattr(sh, "decide", lambda d, st, now, cfg=None: asked.append(d["fingerprint"]) or
                        {"action": action if d["fingerprint"] == special else "file"})
    seen = []
    sh.retry_deferred(e.store, now=NOW + 3600, filer=paced_except(seen, clock, 0, free=(special,)), seconds=600)
    assert sorted(asked) == sorted(plain[1:])  # every remaining row is judged, once
    # Rows pacing denies go least-recently-attempted first: the stamps above reverse their priority order.
    assert seen == ([plain[0], special, plain[4], plain[3], plain[1]] if keeps else [plain[0]] + plain[:0:-1])


def test_can_file_judgement_reads_the_lane_file_once_and_ends_at_the_deadline(backlog, monkeypatch):
    """Review 6100965741 point 1: 200 rows, 5 s per decide(), one pacing denial, seconds=600."""
    e, clock = backlog
    seed(e, 200)
    reads = []
    real = sh.LaneState.read
    monkeypatch.setattr(sh.LaneState, "read", lambda self: reads.append(1) or real(self))
    judged = []

    def slow_decide(d, st, now, cfg=None):
        judged.append(d["fingerprint"])
        clock[0] += 5
        return {"action": "file"}
    monkeypatch.setattr(sh, "decide", slow_decide)
    t0 = clock[0]
    seen = []
    sh.retry_deferred(e.store, now=NOW, filer=paced_except(seen, clock, 0), seconds=600)
    assert len(seen) == 1 and len(judged) == 120 and clock[0] - t0 == 600
    assert len(reads) == 1
    assert pending(e) == 200


def test_cap_after_pacing_on_the_same_board_moves_the_exempt_rows_too(backlog):
    e, clock = backlog
    seed(e, 4)
    urgent = {**defect(symptom="dispatcher down", component="kanban", at=NOW - 60), "fingerprint": "budget-urgent",
              "source": "digest", "p_defect": 0.1}
    sh._defer_investigation(urgent, {"retry_at": sh._iso(NOW - 1)}, e.store)
    second = {**urgent, "symptom": "gateway down", "component": "gateway", "fingerprint": "budget-urgent-2",
              "p_defect": 0.05}
    sh._defer_investigation(second, {"retry_at": sh._iso(NOW - 1)}, e.store)
    plain = priority_order(e)
    assert plain[-2:] == ["budget-urgent", "budget-urgent-2"]
    # Oldest stamp on the last paced row, newest on the second exempt row.
    sh._save_json_state(e.store, sh.BACKLOG_ATTEMPT_STATE,
                        {**{fp: NOW - i for i, fp in enumerate(plain)}, "budget-urgent-2": NOW + 5})
    seen = []

    def filer(d, **kw):
        seen.append(d["fingerprint"])
        if d["fingerprint"].startswith("budget-urgent"):  # exempt from pacing, but the board reached its cap
            return {"action": "queued", "over_cap": True, "stop_pass": False}
        return {"action": "queued", "why": "intraday pacing", "stop_pass": False}
    sh.retry_deferred(e.store, now=NOW + 3600, filer=filer, seconds=600)
    # Pacing keeps both exempt rows next; the cap then denies the second one too and it goes behind the rest.
    assert seen == [plain[0], "budget-urgent"] + plain[3:0:-1] + ["budget-urgent-2"]


@pytest.mark.parametrize("broken", ["route", "decide", "lanes"])
def test_a_row_that_cannot_be_judged_keeps_its_priority_place(backlog, monkeypatch, broken):
    e, clock = backlog
    seed(e, 5)
    plain = priority_order(e)
    sh._save_json_state(e.store, sh.BACKLOG_ATTEMPT_STATE, {fp: NOW - i for i, fp in enumerate(plain)})
    odd = plain[2]
    boom = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("unreadable"))
    if broken == "route":
        real = sh.route
        monkeypatch.setattr(sh, "route", lambda d, cfg=None: boom() if d["fingerprint"] == odd else real(d, cfg))
    elif broken == "decide":
        monkeypatch.setattr(sh, "decide", lambda d, st, now, cfg=None:
                            boom() if d["fingerprint"] == odd else {"action": "file"})
    else:
        monkeypatch.setattr(sh.LaneState, "read", boom)
    seen = []
    sh.retry_deferred(e.store, now=NOW + 3600, filer=paced_except(seen, clock, 0), seconds=600)
    rest = [fp for fp in plain[1:] if fp != odd]
    want = {"route": [plain[0], odd] + rest[::-1], "decide": [plain[0], odd] + rest[::-1], "lanes": plain}[broken]
    assert seen == want


def test_unbudgeted_pass_never_reorders_across_boards_or_denials(backlog, monkeypatch):
    e, clock = backlog
    monkeypatch.setattr(sh, "remote_verify", lambda: False)
    seed(e, 4)
    for i in range(2):
        d = {**defect(symptom=f"bb failure {i}", component="bb", at=NOW - 60), "fingerprint": f"budget-bb-{i}"}
        sh._defer_investigation(d, {"retry_at": sh._iso(NOW - 1)}, e.store)
    plain = priority_order(e)
    sh._save_json_state(e.store, sh.BACKLOG_ATTEMPT_STATE, {fp: NOW - i for i, fp in enumerate(plain)})
    for filer in (capped_filer, paced_filer):
        seen = []
        sh.retry_deferred(e.store, now=NOW + 3600, filer=filer(seen, clock, 0))
        assert seen == plain
