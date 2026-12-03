"""RepoLoopView: classification, queue sections, dependency tree and limiter."""
from __future__ import annotations

import pytest

from repo_loop_under_test import view as V

NOW = V.parse_ts("2026-01-10T12:00:00+00:00")


def iso(delta_s: float) -> str:
    return V.iso(NOW + delta_s)


def card(cid, status="ready", **kw):
    base = {"id": cid, "title": f"Card {cid}", "status": status, "priority": 0, "created_at": iso(-3600),
            "updated_at": iso(-60), "waits": [], "holds": [], "metadata": {}, "available_actions": [],
            "unmet_dependencies": 0, "run_count": 0, "version": 1}
    base.update(kw)
    return base


def build(cards, *, edges=(), asks=(), workers=None, lane=None, counts=None, loop=None):
    lane = lane or {"name": "alpha", "max_concurrent_runs": 2, "paused": False, "capped": False,
                    "target_share_pct": 50}
    slug = {"counts": counts or {}, "zoomed_out": [], "zoomed_in": [], "high_pressure_cards": []}
    return V.build_view("alpha", lane=lane, slug=slug, cards=list(cards), cards_truncated=False,
                        edges=None if edges is None else list(edges), asks=list(asks), workers=workers,
                        loop=loop, now=NOW)


def edge(dep, pre, status="running", met=False, lane="alpha"):
    return {"dependent_id": dep, "prereq_id": pre, "prereq_status": status, "prereq_lane": lane,
            "dependent_lane": "alpha", "prereq_title": f"Card {pre}", "met": met}


# ── classification ──────────────────────────────────────────────────────────


def test_running_lease_health_and_phases():
    fresh = card("a", "running", current_run_id="r1", current_run_started_at=iso(-30), last_heartbeat_at=None,
                 lease_expires_at=iso(60))
    working = card("b", "running", current_run_id="r2", current_run_started_at=iso(-900),
                   last_heartbeat_at=iso(-40), lease_expires_at=iso(50))
    lost = card("c", "running", current_run_id="r3", current_run_started_at=iso(-900),
                last_heartbeat_at=iso(-200), lease_expires_at=iso(-5))
    reported = card("d", "running", current_run_id="r4", current_run_started_at=iso(-900),
                    last_heartbeat_at=iso(-5), lease_expires_at=iso(80),
                    current_run_phase={"value": "testing", "at": iso(-120)})
    stale_report = card("e", "running", current_run_id="r5", current_run_started_at=iso(-3000),
                        last_heartbeat_at=iso(-5), lease_expires_at=iso(80),
                        current_run_phase={"value": "testing", "at": iso(-2000)})
    rows = {r["card_id"]: r for r in build([fresh, working, lost, reported, stale_report])["active"]}
    assert rows["a"]["phase"] == "starting" and rows["a"]["lease"]["health"] == "ok"
    assert rows["b"]["phase"] == "working" and rows["b"]["lease"]["health"] == "late"
    assert rows["c"]["lease"]["health"] == "lost"
    assert (rows["d"]["phase"], rows["d"]["phase_source"]) == ("testing", "reported")
    assert rows["d"]["phase_since"] == iso(-120)
    assert (rows["e"]["phase"], rows["e"]["phase_source"]) == ("working", "derived")
    assert rows["b"]["wip"] == {"branch": "wip/b"}


def test_groups_needs_you_manager_pr_merge_queue_review():
    cards = [
        card("h", "blocked", block_kind="human", blocked_at=iso(-500)),
        card("held", "scheduled", holds=[{"state": "active", "clear_authority": "human", "kind": "x"}]),
        card("m", "blocked", block_kind="owning_session"),
        card("mq", "scheduled", waits=[{"state": "waiting", "kind": "merge_queue", "pr_number": 7,
                                         "repo": "example/repo"}]),
        card("pr", "scheduled", waits=[{"state": "waiting", "kind": "github_pr_checks", "pr_number": 8}]),
        card("rv", "review"),
        card("done-wait", "scheduled", waits=[{"state": "satisfied", "kind": "merge_queue"}]),
    ]
    v = build(cards, asks=[{"id": "ask1", "card_id": "h", "choices": [{"id": "ok", "label": "OK"}],
                            "ask_kind": "decision"}])
    groups = {r["card_id"]: r["group"] for r in v["active"]}
    assert groups == {"h": "needs_you", "held": "needs_you", "m": "manager", "mq": "merge_queue",
                      "pr": "pr_ci", "rv": "pr_ci"}
    order = [r["card_id"] for r in v["active"]]
    assert order.index("h") < order.index("m") < order.index("pr") < order.index("mq")
    h = next(r for r in v["active"] if r["card_id"] == "h")
    assert h["ask"]["id"] == "ask1" and h["ask"]["choices"] == [{"id": "ok", "label": "OK"}]
    mq = next(r for r in v["active"] if r["card_id"] == "mq")
    assert mq["pr"]["url"] == "https://github.com/example/repo/pull/7"
    assert [r["card_id"] for r in v["queue"]["parked"]["rows"]] == ["done-wait"]


def test_t1_sorts_first_within_group():
    a = card("a", "blocked", block_kind="human", blocked_at=iso(-900))
    b = card("b", "blocked", block_kind="human", blocked_at=iso(-10), metadata={"source": "T1"})
    assert [r["card_id"] for r in build([a, b])["active"]] == ["b", "a"]


# ── queue sections ──────────────────────────────────────────────────────────


def test_next_up_order_conflicts_and_gates():
    workers = [{"status": "online", "max_slots": 2, "active_slots": 0, "capabilities": ["linux"]}]
    cards = [
        card("lo", priority=1, created_at=iso(-10), metadata={"subsystem": "ui"}),
        card("hi", priority=5, metadata={"subsystem": "ui"}),
        card("old", priority=1, created_at=iso(-99999)),
        card("cap", required_capabilities=["macos"]),
        card("todo", "todo"),
        card("tri", "triage"),
    ]
    v = build(cards, workers=workers)
    nu = v["queue"]["next_up"]
    assert [r["card_id"] for r in nu] == ["hi", "old", "lo"]
    assert [r["position"] for r in nu] == [1, 2, 3]
    assert nu[0]["conflicts"] == ["lo"] and nu[1]["conflicts"] == []
    gated = {r["card_id"]: r["wait_for"]["kind"] for r in v["queue"]["gated"]}
    assert gated == {"cap": "capability", "todo": "not_promoted"}
    assert [r["card_id"] for r in v["queue"]["triage"]] == ["tri"]
    assert v["header"]["concurrency"]["free_worker_slots"] == 2
    assert v["header"]["concurrency"]["limiter"]["kind"] == "lane_gate"


def test_paused_lane_gates_ready_cards_and_banners():
    lane = {"name": "alpha", "max_concurrent_runs": 2, "paused": True, "capped": False}
    v = build([card("r")], lane=lane, loop={"lane": "alpha", "pass": {"cron_job_id": None}})
    assert v["queue"]["next_up"] == []
    assert v["queue"]["gated"][0]["wait_for"]["kind"] == "lane_paused"
    kinds = {b["kind"] for b in v["header"]["banners"]}
    assert {"paused", "no_cron"} <= kinds


def test_ready_with_unmet_dependency_waits_not_next_up():
    v = build([card("a", unmet_dependencies=1), card("p", "running", current_run_id="r")],
              edges=[edge("a", "p")])
    assert v["queue"]["next_up"] == []
    w = v["queue"]["waiting"][0]
    assert w["card_id"] == "a" and w["prereq"]["section"] == "active" and w["prereq_state"] == "running"
    assert v["header"]["concurrency"]["limiter"]["kind"] == "none"


@pytest.mark.parametrize("lane,running,free,kind", [
    ({"paused": True}, 0, 5, "paused"),
    ({"capped": True}, 0, 5, "daily_cap"),
    ({"max_concurrent_runs": 2}, 2, 5, "concurrency"),
    ({"max_concurrent_runs": 4}, 2, 0, "fleet_full"),
    ({"max_concurrent_runs": 4}, 2, None, "unknown"),
])
def test_limiter_order(lane, running, free, kind):
    assert V.limiter(lane=lane, ready=3, running=running, free_slots=free)["kind"] == kind


def test_parked_reasons_and_next_wake():
    cards = [
        card("t1", "scheduled", metadata={"scheduled_until": iso(600)}),
        card("t2", "scheduled", waits=[{"state": "waiting", "kind": "clock", "wake_deadline_at": iso(60)}]),
        card("p", "scheduled", waits=[{"state": "waiting", "kind": "named_probe", "probe_name": "x"}]),
        card("x", "scheduled", waits=[{"state": "waiting", "kind": "deploy"}]),
    ]
    p = build(cards)["queue"]["parked"]
    assert p["count"] == 4
    assert p["by_reason"] == {"timer": 2, "wake_check": 1, "external_watch": 1}
    assert p["next_wake_at"] == iso(60)
    assert [r["card_id"] for r in p["rows"]][:2] == ["t2", "t1"]


# ── dependency tree ─────────────────────────────────────────────────────────


def test_tree_nests_each_card_once_under_one_prereq():
    cards = [card("run", "running", current_run_id="r"), card("b", "blocked", block_kind="dependency"),
             card("c", "blocked", block_kind="dependency"), card("d", "todo", unmet_dependencies=2)]
    edges = [edge("b", "run"), edge("c", "b", status="blocked"), edge("d", "b", status="blocked"),
             edge("d", "run"), edge("d", "zz", status="done", met=True)]
    rows = build(cards, edges=edges)["queue"]["waiting"]
    assert [r["card_id"] for r in rows].count("d") == 1
    by = {r["card_id"]: r for r in rows}
    assert by["b"]["depth"] == 0 and by["b"]["parent"] is None
    assert by["c"]["parent"] == "b" and by["c"]["depth"] == 1
    # d has a running prereq: that one is chosen, so d is a root that names the running card.
    assert by["d"]["prereq"]["card_id"] == "run" and by["d"]["unmet"] == 2
    assert "+1 more" in by["d"]["wait_for"]["text"]
    order = [r["card_id"] for r in rows]
    assert order.index("b") < order.index("c")


def test_tree_cycle_and_depth_cap():
    chain = [card(f"c{i}", "blocked", block_kind="dependency") for i in range(6)]
    edges = [edge(f"c{i + 1}", f"c{i}", status="blocked") for i in range(5)]
    edges.append(edge("x", "y", status="blocked"))
    cyc = [card("x", "blocked", block_kind="dependency"), card("y", "blocked", block_kind="dependency")]
    edges.append(edge("y", "x", status="blocked"))
    rows = build(chain + cyc, edges=edges)["queue"]["waiting"]
    assert len(rows) == 8 and len({r["card_id"] for r in rows}) == 8
    assert max(r["depth"] for r in rows) == V.MAX_TREE_DEPTH
    assert {r["card_id"] for r in rows if r["depth"] == 0} >= {"c0"}
    assert any(r["card_id"] in ("x", "y") and r["parent"] is None for r in rows)


def test_without_edges_waiting_is_flat_with_banner():
    v = build([card("a", "blocked", block_kind="dependency", unmet_dependencies=3)], edges=None)
    r = v["queue"]["waiting"][0]
    assert r["depth"] == 0 and r["wait_for"]["text"] == "Waits on 3 card(s)"
    assert "no_dependency_edges" in {b["kind"] for b in v["header"]["banners"]}


# ── the real-shaped lane snapshot ───────────────────────────────────────────


def _snapshot_view(snapshot):
    ts = [V.parse_ts(c.get("updated_at")) for c in snapshot["cards"]]
    now = max(t for t in ts if t is not None) + 5
    return V.build_view("alpha", lane=snapshot["lane"], slug=snapshot["slug"], cards=snapshot["cards"],
                        cards_truncated=snapshot["cards_truncated"], edges=snapshot["edges"],
                        asks=snapshot["asks"], workers=snapshot["workers"], loop=None, now=now)


def test_snapshot_every_card_lands_in_exactly_one_place(snapshot):
    v = _snapshot_view(snapshot)
    q = v["queue"]
    placed = ([r["card_id"] for r in v["active"]] + [r["card_id"] for r in q["next_up"]]
              + [r["card_id"] for r in q["gated"]] + [r["card_id"] for r in q["waiting"]]
              + [r["card_id"] for r in q["triage"]])
    assert len(placed) == len(set(placed))
    assert len(placed) + q["parked"]["count"] == len(snapshot["cards"])
    assert sum(q["parked"]["by_reason"].values()) == q["parked"]["count"]
    assert len(q["parked"]["rows"]) == min(q["parked"]["count"], V.PARKED_ROWS)


def test_snapshot_counts_are_hub_values_not_row_counts(snapshot):
    v = _snapshot_view(snapshot)
    assert v["header"]["counts"] == snapshot["slug"]["counts"]
    # The hub's scheduled count includes merge-queue waits that the view shows as Active.
    assert v["header"]["counts"]["scheduled"] != v["queue"]["parked"]["count"]
    assert v["header"]["pipeline"]["merge_queue"] > 0
    assert v["header"]["pipeline"]["waiting"] == len(v["queue"]["waiting"]) > 20
    assert v["queue"]["parked"]["count"] > V.PARKED_ROWS


def test_snapshot_tree_and_needs_you(snapshot):
    v = _snapshot_view(snapshot)
    rows = v["queue"]["waiting"]
    ids = [r["card_id"] for r in rows]
    for i, r in enumerate(rows):
        if r["parent"] is not None:
            assert r["parent"] in ids[:i]
    assert any(r["prereq"] and r["prereq"]["lane"] != "alpha" for r in rows)  # cross-lane prereq is named
    needs = [r for r in v["active"] if r["group"] == "needs_you"]
    assert needs and needs[0]["ask"] is not None
