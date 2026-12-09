"""Tests for Net Product Value / overhead separation and pool-llm headroom + val/Mtok concurrency guidance."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from throughput_under_test import (
    cards as C,
    cli as CLI,
    concurrency as CG,
    overhead as OV,
    series as SE,
    slotgate as SG,
    store as ST,
    throttle as T,
    value_scorer as VSCR,
    value_series as VSER,
    value_store as VST,
)

NOW = 1_800_000_030.0
END = int(NOW) // 60 * 60


# ── 1. Overhead classification ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "kwargs",
    [
        {"title": "Cleanup task", "lane": "meta"},
        {"title": "Independent exact-head review PR #42 @abcdef"},
        {"title": "Independent exact-head re-review PR #42"},
        {"title": "Independent exact-head delta review PR #42"},
        {"title": "Independent exact-head source review PR #42"},
        {"title": "Independent delta review PR #42"},
        {"title": "Retro exact-head reviews for sprint"},
        {"title": "PR #128 review: check diff"},
        {"title": "Delta re-review for PR #99"},
        {"title": "Replan nonconverging card t_01a1b2c3"},
        {"title": "auto_replan_prerequisite for t_999"},
        {"title": "Alarm: worker-3 disk utilization > 90%"},
        {"title": "Alert: hub gateway latency spike"},
        {"title": "pickup stalled on worker-2"},
        {"title": "pickup queue full on hub"},
        {"title": "hermes-desktop-probe live UI check"},
        {"title": "selfheal-probe worker-a1"},
        {"title": "worker-scaler drain-stuck on worker-a2"},
        {"title": "worker-scaler:canary on worker-a1"},
        {"title": "Heartbeat check for worker-2"},
        {"title": "Ship ceremony for PR #420"},
        {"title": "Merge gate verification"},
        {"title": "Stash recovery on worker-4"},
        {"title": "Sync recovery for hermes-mods"},
        {"title": "Housekeeping: prune stale worktrees"},
        {"title": "Board triage: unblock stalled queue"},
        {"title": "Canary run on worker-a2"},
        {"title": "Healthcheck gateway"},
        {"title": "Self-heal stalled runner"},
        {"title": "Coach rule violation audit"},
        {"title": "Guard check: pre-merge"},
        {"title": "Routine task", "tags": ["auto_replan_prerequisite"]},
        {"title": "Routine task", "tags": '["desktop-probe", "ops"]'},
        {"title": "Routine task", "tags": "worker-scaler:drain-stuck,ops"},
        {"title": "Routine task", "body": "Triggered by auto_replan_prerequisite hook"},
        {"title": "scout: session-gotchas — bounded babybear friction audit", "lane": "babybear"},
        {"title": "coglet: session-gotchas audit of current worker failures", "lane": "coglet", "role": "scout"},
        {"title": "promote: critic/promoter triage of ideas & specs [repopt:saturate:promote]", "lane": "chromax", "role": "promoter", "non_blocking": True},
        {"title": "Code retro: audit provider-health and listening-shutdown test growth"},
        {"title": "craftmax retro: audit villager router/guest subtraction", "lane": "craftmax"},
        {"title": "BB Coglet migration shepherd (M0-M8)", "lane": "babybear", "role": "shepherd"},
        {"title": "Exact-head high-risk review PR5531 monotonic reset repair 7b2b273"},
    ],
)
def test_classify_overhead_catches_hermes_meta_ceremony(kwargs):
    is_ov, reason = OV.classify_overhead_card(**kwargs)
    assert is_ov is True, f"expected overhead for {kwargs!r}"
    assert reason
    # value_scorer re-exports the unified classifier.
    assert VSCR.classify_overhead_card(**kwargs)[0] is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"title": "BabyBear: add checkout discount banner", "lane": "babybear"},
        {"title": "Coglet: fix audio replay glitch on mobile", "lane": "coglet"},
        {"title": "AskEve: improve onboarding questionnaire", "lane": "askeve"},
        {"title": "Research: benchmark MoE routing latency", "lane": "research"},
        {"title": "Games: add daily chess puzzle mode", "lane": "games"},
        {"title": "Build value ledger and REST API", "body": "Ship SQLite ledger + tests"},
        {"title": "Optimize query planner for large tables", "tags": ["perf", "sql"]},
        {"title": "Revert broken cache invalidation from t_feat"},
        # Regression #1: product cards whose bodies mention landing checklists (exact-head review / ship-only-guard)
        {
            "title": "coglet: M1 hello coglet",
            "body": "Checklist:\n- Run independent exact-head review before merge\n- Comply with ship-only-guard",
        },
        {
            "title": "coglet: full LLM gateway",
            "body": "Landing rules: independent exact-head review and ship-only-guard verified.",
        },
        {
            "title": "Land softmax-universe/babybear PR #389",
            "body": "Requires independent exact-head review on exact head commit.",
        },
        # Regression #1b: implementation cards revising work per independent review
        {
            "title": "coglet: revise ADR0016 PR80 per independent review (runtime extension catalog + renumber)",
            "body": "Address feedback from independent review.",
        },
    ],
)
def test_classify_overhead_preserves_real_product_cards(kwargs):
    is_ov, reason = OV.classify_overhead_card(**kwargs)
    assert is_ov is False, f"product card misclassified as overhead ({reason}): {kwargs!r}"
    assert reason == ""


@pytest.mark.parametrize("kwargs,expected", [
    ({"title": "Fix worker restart race", "lane": lane}, "platform")
    for lane in ("hermes", "ops", "infra", "maintenance", "system", " HERMES ")
] + [
    ({"title": "PR #42 review", "lane": "hermes"}, "ceremony"),
    ({"title": "scout: audit failures", "lane": "hermes"}, "ceremony"),
    ({"title": "Fix worker restart race", "lane": "hermes", "non_blocking": True}, "ceremony"),
    ({"title": "Ship furnace batching", "lane": "craftmax"}, "product"),
    ({"title": "Fix worker restart race", "lane": "hermes", "tags": ["hermes", "hermes:runtime"]}, "platform"),
    ({"title": "Fix worker restart race", "lane": "hermes", "tags": ["pr-review"]}, "ceremony"),
] + [
    ({"title": "Routine pass", "lane": "hermes", "role": role}, "ceremony")
    for role in OV.OVERHEAD_META_ROLES
])
def test_three_way_category_and_legacy_boolean(kwargs, expected):
    category, reason = OV.classify_card_category(**kwargs)
    assert category == expected
    assert bool(reason) == (expected != "product")
    assert OV.is_overhead_card(**kwargs) is (expected == "ceremony")
    assert OV.classify_overhead_card(**kwargs)[0] is (expected == "ceremony")


@pytest.mark.parametrize("extra", [{}, {"lane": None}, {"metadata": {}}, {"title": "", "body": ""}])
def test_legacy_overhead_with_empty_optional_metadata(extra):
    row = {"t": END - 60, "gw": "hub", "is_overhead": True, **extra}
    event, _ = C._parse_aurora_row(row, END - 3600)
    assert event.category == "ceremony"
    assert C.event_category(event.to_dict()) == "ceremony"


def test_nullable_top_level_non_blocking_does_not_mask_source_ceremony(tmp_path):
    row = {"id": "t_nb", "t": END - 60, "gw": "hub", "lane": "hermes",
           "title": "Fix restart race", "non_blocking": None,
           "metadata": {"non_blocking": True}}
    assert C.event_category(row) == "ceremony"
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    vs.set_card_categories([row])
    assert vs.get_meta("card_category:card:t_nb") == "ceremony"


def test_legacy_presplit_overhead_reason_is_not_source_taxonomy():
    rows = [{"t": END - 60, "gw": "hub", "overhead_reason": "Overhead/meta card"}]
    events = C._parse_presplit([], rows, END - 3600, None)
    assert events[0].category == "ceremony"


def test_three_way_source_metadata_survives_cards_series_and_value(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:8780")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "tok")
    rows = [
        {"id": "p", "t": END - 120, "gw": "hub", "title": "Ship furnace batching", "lane": "craftmax"},
        {"id": "h", "t": END - 110, "gw": "hub", "title": "Fix worker restart race", "lane": "hermes", "is_overhead": True},
        {"id": "r", "t": END - 100, "gw": "hub", "title": "PR #42 review", "lane": "hermes"},
        {"id": "s", "t": END - 90, "gw": "hub", "title": "Routine pass", "lane": "hermes", "metadata": {"role": "scout"}},
    ]
    monkeypatch.setattr(C, "_cp_request", lambda *a, **k: {"created": rows, "done": rows})
    events = C.Cards(tmp_path, clock=lambda: NOW).events()
    assert [e.category for e in events["done"]] == ["product", "platform", "ceremony", "ceremony"]
    assert len(events["product_done"]) == len(events["platform_done"]) == 1
    assert len(events["ceremony_done"]) == len(events["overhead_done"]) == 2
    ts = ST.Store(tmp_path / "series.sqlite")
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    vs.set_card_categories(rows)
    for row in rows:
        vs.upsert_item("card:" + row["id"], kind="card", title=row["title"], gateway="hub",
                       created_at=END - 300, completed_at=row["t"], settled_value=0.0,
                       status="settled", scorer_model="deterministic", now=NOW)
    summaries = [
        SE.build(ts, events, ["hub"], "hub", "1h", now=NOW)["product_summary"],
        VSER.build(vs, "1h", now=NOW)["summary"],
        VSER.chip_summary(vs, now=NOW),
    ]
    for summary in summaries:
        assert summary["product_cards"] == summary["platform_cards"] == 1
        assert summary["ceremony_cards"] == summary["overhead_cards"] == 2
        assert summary["total_cards"] == 4
        assert summary["ceremony_ratio_pct"] == summary["overhead_ratio_pct"] == 50.0
    # A second process/store sees source taxonomy without rewriting old deterministic scores.
    assert VST.ValueStore(vs.path).card_breakdown(END - 3600, END)["platform_cards"] == 1


# ── 2. Cards, series.build, value_series separation ───────────────────────────────────────────────

def _make_rich_replica(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path))
    c.executescript(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            title TEXT,
            body TEXT,
            lane TEXT,
            tags TEXT,
            status TEXT,
            created_at REAL,
            created_on TEXT,
            completed_at REAL
        );
        CREATE TABLE task_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT,
            kind TEXT,
            payload TEXT,
            created_at REAL
        );
        CREATE INDEX idx_events_task ON task_events(task_id, created_at);
        """
    )
    return c


def test_scorer_refreshes_taxonomy_of_already_settled_platform_without_llm(tmp_path):
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    card = {"id": "t_platform", "title": "Fix restart race", "lane": "hermes",
            "status": "done", "created_at": NOW - 600, "completed_at": NOW - 120,
            "updated_at": NOW - 120}
    vs.upsert_item("card:t_platform", kind="card", title=card["title"], gateway="hub",
                   created_at=NOW - 600, completed_at=NOW - 120, settled_value=0.0,
                   status="settled", scorer_model="deterministic", now=NOW)
    def fetch(path, params=None):
        return {"cards": [card]} if path == "/v1/cards" else {"sessions": []}
    def no_llm(*args):
        pytest.fail("Already-settled category refresh must not rescore")
    scorer = VSCR.ValueScorer(tmp_path, store=vs, llm=no_llm, clock=lambda: NOW,
                              aurora_fetcher=fetch, local_gateway=lambda: "hub")
    scorer.tick(lookback_s=3600)
    assert vs.card_breakdown(END - 3600, END)["platform_cards"] == 1
    assert vs.get_item("card:t_platform")["scorer_model"] == "deterministic"
    chip = VSER.chip_summary(vs, now=NOW)
    payload = SE.build(ST.Store(tmp_path / "series.sqlite"),
                       {"created": [], "done": [(END - 60, "hub")], "has_classification": False},
                       ["hub"], "hub", "1h", now=NOW, value_summary=chip)
    assert payload["product_summary"]["platform_cards"] == 1
    assert payload["product_summary"]["total_cards"] == 1
    assert payload["product_summary"]["ceremony_ratio_pct"] == 0.0


def test_cards_and_series_separate_product_from_overhead(tmp_path):
    rep_dir = tmp_path / "sync-shadow"
    c = _make_rich_replica(rep_dir / "default.db")
    t_base = END - 600
    rows = [
        # 2 real product cards
        ("t_p1", "BabyBear: add checkout flow", "", "babybear", "[]", "done", t_base, "hub", t_base + 60),
        ("t_p2", "Coglet: fix audio sync", "", "coglet", "[]", "done", t_base + 10, "worker-1", t_base + 120),
        # 8 Hermes/meta overhead cards (80% overhead!)
        ("t_o1", "Independent exact-head review PR #42", "", "hermes", "[]", "done", t_base + 5, "hub", t_base + 65),
        ("t_o2", "Replan nonconverging card t_p1", "", None, '["auto_replan_prerequisite"]', "done", t_base + 15, "hub", t_base + 70),
        ("t_o3", "Alarm: worker-1 disk high", "", None, "[]", "done", t_base + 20, "hub", t_base + 75),
        ("t_o4", "hermes-desktop-probe smoke test", "", None, "[]", "done", t_base + 25, "hub", t_base + 80),
        ("t_o5", "Ship ceremony for PR #99", "", None, "[]", "done", t_base + 30, "hub", t_base + 85),
        ("t_o6", "Heartbeat check worker-2", "", None, "[]", "done", t_base + 35, "hub", t_base + 90),
        ("t_o7", "Housekeeping: clean worktrees", "", "hermes", "[]", "done", t_base + 40, "hub", t_base + 95),
        ("t_o8", "Guard check: pre-merge", "", None, "[]", "done", t_base + 45, "hub", t_base + 100),
    ]
    rows.append(("t_platform", "Fix worker restart race", "", "hermes", "[]", "done", t_base, "hub", t_base + 60))
    c.executemany("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)", rows)
    for tid, *_ in rows:
        gw = "worker-1" if tid == "t_p2" else "hub"
        c.execute(
            "INSERT INTO task_events(task_id, kind, payload, created_at) VALUES (?,?,?,?)",
            (tid, "claimed", json.dumps({"holder": gw}), t_base + 50),
        )
    c.commit()
    c.close()

    cards = C.Cards(tmp_path, known=lambda: {"hub", "worker-1"}, clock=lambda: NOW, replica_dir=rep_dir)
    ev = cards.events()
    assert ev["has_classification"] is True
    assert len(ev["done"]) == 11
    assert len(ev["platform_done"]) == 1
    assert len(ev["product_done"]) == 2
    assert len(ev["overhead_done"]) == 8
    # Tuple unpacking compatibility + metadata attributes on CardEvent.
    t0, gw0 = ev["done"][0]
    assert isinstance(t0, float) and isinstance(gw0, str)
    assert any(e.is_overhead and e.lane == "hermes" and e.overhead_reason for e in ev["done"])
    assert any((not e.is_overhead) and e.lane == "babybear" for e in ev["done"])

    st = ST.Store(tmp_path / "series.sqlite")
    st.put("hub", "tokens_io", [(END - 60, 1_000_000.0)])
    val_sum = {"net": 8.0, "net_product_value": 8.0, "val_per_mtok": 8.0}
    payload = SE.build(st, ev, ["hub", "worker-1"], "hub", "1h", now=NOW, value_summary=val_sum)

    # Preserve exact 6 legacy keys in payload["series"].
    assert set(payload["series"]) == {"tokens_io", "tokens_cache", "sess_in", "sess_out", "cards_in", "cards_out"}
    assert sum(payload["series"]["cards_out"]["hub"]) + sum(payload["series"]["cards_out"]["worker-1"]) == 11
    assert sum(payload["product_cards_out"]["hub"]) == 1
    assert sum(payload["product_cards_out"]["worker-1"]) == 1
    assert sum(payload["overhead_cards_out"]["hub"]) == 8
    assert sum(payload["overhead_cards_out"]["worker-1"]) == 0

    ps = payload["product_summary"]
    assert ps["product_cards"] == 2
    assert ps["overhead_cards"] == 8
    assert ps["total_cards"] == 11
    assert ps["platform_cards"] == 1
    assert ps["overhead_ratio_pct"] == ps["ceremony_ratio_pct"] == pytest.approx(72.7)
    assert ps["product_cards_per_min"] == pytest.approx(2 / 60.0, rel=1e-3)
    assert ps["overhead_cards_per_min"] == pytest.approx(8 / 60.0, rel=1e-3)
    assert ps["net_value"] == pytest.approx(8.0)
    assert ps["val_per_mtok"] == pytest.approx(8.0)


def test_value_series_excludes_overhead_from_headline_and_reports_ratio(tmp_path):
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    ts = ST.Store(tmp_path / "series.sqlite")
    ts.put("hub", "tokens_io", [(END - 300, 2_000_000.0)])

    # 3 product cards + 22 overhead cards => 88.0% overhead (matches live audit evidence).
    for i in range(3):
        iid = f"card:t_prod_{i}"
        vs.upsert_item(
            iid, kind="card", title=f"BabyBear feature #{i}", gateway="hub",
            created_at=NOW - 1200, completed_at=NOW - 300 + i,
            est_value=4.0, settled_value=4.0, delivery_factor=1.0,
            status="settled", scorer_model="fake-fast", now=NOW,
        )
        vs.record_event(
            f"settled:{iid}", item_id=iid, item_kind="card", event_kind="settled",
            delta=4.0, raw_score=4.0, gateway="hub", title=f"BabyBear feature #{i}",
            rationale="Delivered", created_at=NOW - 300 + i,
        )
    for i in range(22):
        iid = f"card:t_meta_{i}"
        title = f"Independent exact-head review PR #{100 + i}"
        vs.upsert_item(
            iid, kind="card", title=title, gateway="hub",
            created_at=NOW - 1100, completed_at=NOW - 200 + i,
            est_value=0.0, settled_value=0.0, delivery_factor=1.0,
            status="settled", scorer_model="deterministic", now=NOW,
        )
    # Even if an old overhead card had a stray positive event, value_series must exclude it from product value!
    vs.record_event(
        "stray:card:t_meta_0", item_id="card:t_meta_0", item_kind="card", event_kind="settled",
        delta=9.0, raw_score=9.0, gateway="hub", title="Independent exact-head review PR #100",
        rationale="Stray legacy event", created_at=NOW - 200,
    )

    out = VSER.build(vs, "1h", machines=["hub"], local="hub", token_store=ts, now=NOW)
    s = out["summary"]
    assert s["net"] == pytest.approx(12.0)  # 3 * 4.0, stray overhead 9.0 excluded!
    assert s["net_product_value"] == pytest.approx(12.0)
    assert s["val_per_mtok"] == pytest.approx(6.0)  # 12.0 / 2.0 Mtok
    assert s["product_cards"] == 3
    assert s["overhead_cards"] == 22
    assert s["overhead_ratio_pct"] == pytest.approx(88.0)

    chip = VSER.chip_summary(vs, token_store=ts, now=NOW)
    assert chip["net_product_value"] == pytest.approx(12.0)
    assert chip["val_per_mtok"] == pytest.approx(6.0)
    assert chip["product_cards"] == 3
    assert chip["overhead_cards"] == 22
    assert chip["overhead_ratio_pct"] == pytest.approx(88.0)


def test_open_skipped_overhead_cards_do_not_inflate_completion_ratio_and_upgrade_on_completion(tmp_path):
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    iso_start = "2027-01-15T07:40:00+00:00"
    iso_done = "2027-01-15T07:55:00+00:00"
    now = VSCR.parse_ts("2027-01-15T08:00:00+00:00")

    ov_card = {
        "id": "t_ov_lifecycle",
        "title": "scout: session-gotchas — bounded audit",
        "lane": "babybear",
        "metadata": {"role": "scout"},
        "status": "ready",
        "created_at": iso_start,
        "updated_at": iso_start,
    }
    prod_card = {
        "id": "t_prod_done",
        "title": "BabyBear: ship voice note",
        "lane": "babybear",
        "status": "done",
        "created_at": iso_start,
        "completed_at": iso_done,
        "updated_at": iso_done,
        "result": "Merged",
    }

    def fake_aurora(path, params=None):
        params = dict(params or {})
        if path == "/v1/cards":
            if params.get("include_terminal") == "false":
                return {"cards": [dict(ov_card)] if ov_card["status"] != "done" else []}
            if params.get("status") == "done":
                return {"cards": [dict(prod_card)] + ([dict(ov_card)] if ov_card["status"] == "done" else [])}
            return {"cards": []}
        if path == "/v1/sessions":
            return {"sessions": []}
        return {}

    scorer = VSCR.ValueScorer(
        tmp_path,
        store=vs,
        llm=lambda s, u: (json.dumps({"score": 6, "delivery_factor": 1.0, "is_self_regression": False, "caused_by": None, "rationale": "Shipped"}), "fake"),
        local_gateway=lambda: "hub",
        clock=lambda: now,
        aurora_fetcher=fake_aurora,
    )
    scorer.tick(lookback_s=3600)
    # While ov_card is still open ('skipped'), it must NOT count as a completed overhead card!
    assert vs.get_item("card:t_ov_lifecycle")["status"] == "skipped"
    bd1 = vs.card_breakdown(now - 3600, now + 60)
    assert bd1 == {"product_cards": 1, "platform_cards": 0, "ceremony_cards": 0, "overhead_cards": 0, "total_cards": 1, "ceremony_ratio_pct": 0.0, "overhead_ratio_pct": 0.0}

    # Once ov_card completes, tick upgrades it from 'skipped' -> 'settled' with completed_at, and card_breakdown counts it!
    ov_card["status"] = "done"
    ov_card["completed_at"] = iso_done
    ov_card["updated_at"] = iso_done
    scorer.tick(lookback_s=3600)
    assert vs.get_item("card:t_ov_lifecycle")["status"] == "settled"
    bd2 = vs.card_breakdown(now - 3600, now + 60)
    assert bd2 == {"product_cards": 1, "platform_cards": 0, "ceremony_cards": 1, "overhead_cards": 1, "total_cards": 2, "ceremony_ratio_pct": 50.0, "overhead_ratio_pct": 50.0}


def test_aurora_enriched_cards_and_bare_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:8780")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "tok")

    def fake_cp(base_url, token, method, endpoint, payload=None, params=None, timeout=15.0):
        return {
            "created": [
                {"t": END - 120, "gw": "hub", "lane": "babybear", "title": "Ship feature"},
                {"t": END - 110, "gw": "hub", "lane": "hermes", "title": "PR #10 review"},
            ],
            "done": [
                {"t": END - 60, "gw": "worker-1", "lane": "babybear", "title": "Ship feature"},
                {"t": END - 55, "gw": "hub", "lane": "hermes", "title": "PR #10 review"},
            ],
        }

    monkeypatch.setattr(C, "_cp_request", fake_cp)
    ev = C.Cards(tmp_path, clock=lambda: NOW).events()
    assert ev["has_classification"] is True
    assert len(ev["product_done"]) == 1
    assert len(ev["overhead_done"]) == 1
    assert ev["product_done"][0].gw == "worker-1"
    assert ev["overhead_done"][0].is_overhead is True


# ── 3. Concurrency steering regimes + live pool-llm headroom + hysteresis ─────────────────────────

def _hr(pct: float | None, healthy: int = 2, cooled: int = 0, total: int = 2, source: str = "llm_pacing_v2") -> dict:
    return {
        "headroom_pct": pct,
        "healthy_routes": healthy,
        "cooled_down_routes": cooled,
        "total_routes": total,
        "providers": {},
        "source": source,
    }


def test_concurrency_expand_healthy_headroom_and_positive_value():
    g = CG.compute_guidance(
        pool_llm_headroom=_hr(85.0),
        val_per_mtok=4.5,
        overhead_ratio_pct=20.0,
        now=NOW,
    )
    assert g["state"] == "expand"
    assert 10 <= g["recommended_max_in_progress"] <= 16
    assert g["hysteresis_applied"] is False


def test_concurrency_contracts_on_zero_or_negative_val_per_mtok():
    g_neg = CG.compute_guidance(
        pool_llm_headroom=_hr(90.0),
        val_per_mtok=-2.5,
        overhead_ratio_pct=10.0,
        now=NOW,
    )
    assert g_neg["state"] == "contract_negative_value"
    assert g_neg["recommended_max_in_progress"] == 2

    g_zero = CG.compute_guidance(
        pool_llm_headroom=_hr(90.0),
        val_per_mtok=0.0,
        overhead_ratio_pct=10.0,
        now=NOW,
    )
    assert g_zero["state"] == "contract_negative_value"
    assert g_zero["recommended_max_in_progress"] <= 4


def test_concurrency_contracts_on_critical_or_low_pool_llm_headroom():
    g_crit = CG.compute_guidance(
        pool_llm_headroom=_hr(10.0, healthy=1, cooled=1, total=2),
        val_per_mtok=6.0,
        overhead_ratio_pct=10.0,
        now=NOW,
    )
    assert g_crit["state"] == "contract_critical_headroom"
    assert g_crit["recommended_max_in_progress"] == 2

    g_all_cooled = CG.compute_guidance(
        pool_llm_headroom=_hr(50.0, healthy=0, cooled=2, total=2),
        val_per_mtok=6.0,
        overhead_ratio_pct=10.0,
        now=NOW,
    )
    assert g_all_cooled["state"] == "contract_critical_headroom"
    assert g_all_cooled["recommended_max_in_progress"] == 2

    g_low = CG.compute_guidance(
        pool_llm_headroom=_hr(22.0),
        val_per_mtok=6.0,
        overhead_ratio_pct=10.0,
        now=NOW,
    )
    assert g_low["state"] == "contract_low_headroom"
    assert g_low["recommended_max_in_progress"] == 4


def test_concurrency_caps_expansion_on_high_overhead_ratio():
    # 88.2% Hermes/meta overhead (audit baseline) must NOT scale to 16 slots even with ample headroom!
    g_88 = CG.compute_guidance(
        pool_llm_headroom=_hr(85.0),
        val_per_mtok=5.0,
        overhead_ratio_pct=88.2,
        now=NOW,
    )
    assert g_88["state"] == "cap_high_overhead"
    assert g_88["recommended_max_in_progress"] == 4

    g_78 = CG.compute_guidance(
        pool_llm_headroom=_hr(85.0),
        val_per_mtok=5.0,
        overhead_ratio_pct=78.0,
        now=NOW,
    )
    assert g_78["state"] == "cap_high_overhead"
    assert g_78["recommended_max_in_progress"] == 6


def test_concurrency_respects_zero_cap_and_slotgate_allowance():
    g_zero_cap = CG.compute_guidance(
        pool_llm_headroom=_hr(90.0),
        val_per_mtok=5.0,
        overhead_ratio_pct=10.0,
        cap_per_s=0.0,
        prev_state={"recommended": 12, "at": NOW - 60},
        now=NOW,
    )
    assert g_zero_cap["state"] == "hold_zero_cap"
    assert g_zero_cap["recommended_max_in_progress"] == 0

    g_sg = CG.compute_guidance(
        pool_llm_headroom=_hr(90.0),
        val_per_mtok=5.0,
        overhead_ratio_pct=10.0,
        slotgate_allowed=5,
        now=NOW,
    )
    assert g_sg["recommended_max_in_progress"] == 5
    assert g_sg["slotgate_cap"] == 5


def test_concurrency_hysteresis_prevents_4_to_16_oscillation():
    # Starting from 4 slots with a strong expand signal (raw_target >= 14), must ramp smoothly by +2/step.
    steps = []
    prev = {"recommended": 4, "at": NOW - 60}
    for tick in range(6):
        g = CG.compute_guidance(
            pool_llm_headroom=_hr(95.0),
            val_per_mtok=6.0,
            overhead_ratio_pct=10.0,
            prev_state=prev,
            now=NOW + tick * 60,
        )
        steps.append(g["recommended_max_in_progress"])
        prev = {"recommended": g["recommended_max_in_progress"], "at": NOW + tick * 60}
    assert steps == [6, 8, 10, 12, 14, 16]

    # Deadband: 1-slot difference stays put when not a critical contraction.
    g_dead = CG.compute_guidance(
        pool_llm_headroom=_hr(35.0),  # steady raw_target=6
        val_per_mtok=2.0,
        overhead_ratio_pct=20.0,
        prev_state={"recommended": 7, "at": NOW - 60},
        now=NOW,
    )
    assert g_dead["recommended_max_in_progress"] == 7
    assert g_dead["hysteresis_applied"] is True


def test_read_pool_llm_headroom_v2_and_runway_and_aurora_cooldowns(tmp_path, monkeypatch):
    pacing_path = tmp_path / "llm_pacing.json"
    # v2 format: anthropic (u7=20, u5=10 -> 0.8*0.9=72%), openai-codex (u7=50, u5=0 -> 50%) => avg 61.0%
    pacing_path.write_text(
        json.dumps(
            {
                "v2": {
                    "computed_at": NOW - 30,
                    "pools": {
                        "anthropic": {
                            "read_at": NOW - 30,
                            "at_reserve": False,
                            "accounts": [
                                {"id": "a1", "kind": "seven_day", "used": 20.0},
                                {"id": "a1", "kind": "five_hour", "used": 10.0},
                            ],
                        },
                        "openai-codex": {
                            "read_at": NOW - 30,
                            "at_reserve": False,
                            "accounts": [
                                {"id": "o1", "kind": "seven_day", "used": 50.0},
                                {"id": "o1", "kind": "five_hour", "used": 0.0},
                            ],
                        },
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    hr = CG.read_pool_llm_headroom(tmp_path, NOW, probe_http=False, pacing_file=pacing_path)
    assert hr["source"] == "llm_pacing_v2"
    assert hr["headroom_pct"] == pytest.approx(61.0)
    assert hr["healthy_routes"] == 2
    assert hr["cooled_down_routes"] == 0

    # Apply Aurora cooldown marking anthropic cooled down -> 1 healthy, 1 cooled, headroom drops to 25.0%
    cooled = CG._apply_aurora_cooldowns(
        hr,
        {"cooldowns": [{"provider": "anthropic", "until": NOW + 300, "active": True}]},
        NOW,
    )
    assert cooled["healthy_routes"] == 1
    assert cooled["cooled_down_routes"] == 1
    assert cooled["headroom_pct"] == pytest.approx(25.0)

    # HTTP /v1/router/status parser handles open circuit breaker.
    parsed_http = CG._parse_pool_llm_status(
        {
            "pools": {
                "anthropic": {"headroom_pct": 80.0, "stale": False, "accounts": 2, "at_reserve": False},
                "openai-codex": {"headroom_pct": 60.0, "stale": False, "accounts": 2, "at_reserve": False},
            },
            "circuit_breaker": {"anthropic": {"open": True, "remaining_s": 120.0}},
        }
    )
    assert parsed_http["source"] == "pool_llm_http"
    assert parsed_http["healthy_routes"] == 1
    assert parsed_http["cooled_down_routes"] == 1
    assert parsed_http["headroom_pct"] == pytest.approx(30.0)


# ── 4. fleet-limit.json compatibility, API endpoints, and CLI ─────────────────────────────────────

def test_fleet_limit_preserves_v1_keys_and_adds_concurrency_guidance(tmp_path):
    st = ST.Store(tmp_path / "series.sqlite")
    st.set_meta("me", "hub")
    for k in range(1, 16):
        st.put("hub", "tokens_io", [(END - 60 * k, 60_000.0)])
    (tmp_path / "llm_pacing.json").write_text(
        json.dumps(
            {
                "v2": {
                    "computed_at": NOW - 20,
                    "pools": {
                        "anthropic": {
                            "read_at": NOW - 20,
                            "at_reserve": False,
                            "accounts": [{"id": "a1", "kind": "seven_day", "used": 20.0}],
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    vs = VST.ValueStore(VST.value_path(tmp_path))
    vs.upsert_item(
        "card:t_1", kind="card", title="BabyBear checkout", gateway="hub",
        created_at=NOW - 600, completed_at=NOW - 120,
        est_value=6.0, settled_value=6.0, delivery_factor=1.0,
        status="settled", scorer_model="fake", now=NOW,
    )
    vs.record_event(
        "settled:card:t_1", item_id="card:t_1", item_kind="card", event_kind="settled",
        delta=6.0, raw_score=6.0, gateway="hub", title="BabyBear checkout",
        rationale="Shipped", created_at=NOW - 120,
    )

    out = SG.write_fleet_limit(tmp_path, st.path, None, NOW)
    saved = json.loads(SG.fleet_limit_path(tmp_path).read_text())
    assert saved == out
    # Backward-compatible v1 keys for hermes_worker_scaler.py:
    for key in ("version", "at", "cap_per_s", "rate_per_s", "holding", "mode", "pacing"):
        assert key in out
    assert out["version"] == 1
    assert out["cap_per_s"] is None
    # New concurrency guidance fields:
    assert out["concurrency_state"] == "expand"
    assert out["recommended_max_in_progress"] > CG.DEFAULT_BASE_SLOTS
    assert out["pool_llm_headroom_pct"] == pytest.approx(80.0)
    assert out["val_per_mtok"] > 0
    assert out["overhead_ratio_pct"] == pytest.approx(0.0)
    assert CG.guidance_path(tmp_path).is_file()


def test_api_endpoints_and_cli_expose_product_split_and_concurrency_guidance(tmp_path, monkeypatch, local_api_stores):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_VALUE_SCORER_OFF", "1")
    monkeypatch.setattr(SG, "active_runs", lambda: 2)

    (tmp_path / "llm_pacing.json").write_text(
        json.dumps(
            {
                "v2": {
                    "computed_at": NOW - 20,
                    "pools": {
                        "anthropic": {
                            "read_at": NOW - 20,
                            "at_reserve": False,
                            "accounts": [{"id": "a1", "kind": "seven_day", "used": 25.0}],
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    api_path = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("throughput_net_val_api_test", api_path)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    local_api_stores(api.pkg())
    # Prevent background sampler thread from racing with the read-only API assertion.
    sampler_mod, _ = api._services()
    monkeypatch.setattr(sampler_mod, "start", lambda *a, **k: None)

    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/throughput")
    client = TestClient(app)

    r_series = client.get("/api/plugins/throughput/v1/series?range=1h")
    assert r_series.status_code == 200
    s_body = r_series.json()
    assert "product_summary" in s_body
    assert "product_cards_out" in s_body
    assert "overhead_cards_out" in s_body
    assert "concurrency_guidance" in s_body

    r_val = client.get("/api/plugins/throughput/v1/value?range=1h")
    assert r_val.status_code == 200
    v_body = r_val.json()
    assert "concurrency_guidance" in v_body
    assert "product_cards" in v_body["summary"]
    assert "overhead_cards" in v_body["summary"]

    r_thr = client.get("/api/plugins/throughput/v1/throttle")
    assert r_thr.status_code == 200
    assert "concurrency_guidance" in r_thr.json()

    r_cg = client.get("/api/plugins/throughput/v1/concurrency")
    assert r_cg.status_code == 200
    cg_body = r_cg.json()
    assert isinstance(cg_body["recommended_max_in_progress"], int)
    assert cg_body["pool_llm_headroom"]["source"] in ("llm_pacing_v2", "llm_pacing_runway", "unavailable")

    # Read-only UI API requests must NOT write/advance persisted hysteresis state!
    assert not CG.guidance_path(tmp_path).exists()

    # CLI output includes concurrency + product split.
    t_lines = "\n".join(CLI.status_lines(now=NOW))
    assert "concurrency:" in t_lines
    v_lines = "\n".join(CLI.value_status_lines("1h", now=NOW))
    assert "product split:" in v_lines
    assert "concurrency:" in v_lines


# ── 5. Review regressions (SQL body truncation, rework penalties, Aurora pre-split, HTTP probe, 6h fallback) ──

def test_cards_sql_truncates_body_with_substr(tmp_path, monkeypatch):
    """Regression #2: Cards._build must truncate body in SQL via SUBSTR rather than transferring full bodies."""
    rep_dir = tmp_path / "sync-shadow"
    c = _make_rich_replica(rep_dir / "default.db")
    huge_body = ("x" * 2000) + " auto_replan_prerequisite"
    c.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?)",
        ("t_big", "BabyBear feature", huge_body, "babybear", "[]", "done", END - 120, "hub", END - 60),
    )
    c.commit()
    c.close()

    seen_sql: list[str] = []
    real_batch = C.batch_rows

    def spy_batch(conn, sql, width, params=()):
        seen_sql.append(sql)
        return real_batch(conn, sql, width, params)

    monkeypatch.setattr(C, "batch_rows", spy_batch)
    ev = C.Cards(tmp_path, clock=lambda: NOW, replica_dir=rep_dir).events()
    assert any("SUBSTR(COALESCE(body, ''), 1, 256)" in s for s in seen_sql)
    # Marker past byte 256 was not transferred, and the product card stays product.
    assert len(ev["product_done"]) == 1 and len(ev["overhead_done"]) == 0


def test_nonconverging_replan_rework_penalty_preserved_in_net_value(tmp_path):
    """Regression #3: -1.5 rework penalty booked on a product card with a 'Replan nonconverging card' title must NOT be dropped."""
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    ts = ST.Store(tmp_path / "series.sqlite")
    ts.put("hub", "tokens_io", [(END - 300, 1_000_000.0)])

    vs.upsert_item(
        "card:t_prod", kind="card", title="BabyBear feature", gateway="hub",
        created_at=NOW - 1200, completed_at=NOW - 300,
        est_value=6.0, settled_value=6.0, delivery_factor=1.0,
        status="settled", scorer_model="fake-fast", now=NOW,
    )
    vs.record_event(
        "settled:card:t_prod", item_id="card:t_prod", item_kind="card", event_kind="settled",
        delta=6.0, raw_score=6.0, gateway="hub", title="BabyBear feature",
        rationale="Delivered", created_at=NOW - 300,
    )
    # Non-converging replan penalty targeting the product card t_prod (booked by value_scorer.py).
    vs.record_event(
        "rework:card:t_prod:nonconverging:t_replan",
        item_id="card:t_prod", item_kind="card", event_kind="rework",
        delta=-1.5, raw_score=1.5, gateway="hub",
        title="Replan nonconverging card t_prod",
        rationale="Non-converging card triggered replan (t_replan)",
        created_at=NOW - 240,
    )

    out = VSER.build(vs, "1h", machines=["hub"], local="hub", token_store=ts, now=NOW)
    assert out["summary"]["gross"] == pytest.approx(6.0)
    assert out["summary"]["lost"] == pytest.approx(1.5)
    assert out["summary"]["net"] == pytest.approx(4.5)
    assert out["summary"]["net_product_value"] == pytest.approx(4.5)
    assert out["summary"]["val_per_mtok"] == pytest.approx(4.5)

    chip = VSER.chip_summary(vs, token_store=ts, now=NOW)
    assert chip["lost"] == pytest.approx(1.5)
    assert chip["net_product_value"] == pytest.approx(4.5)
    assert chip["val_per_mtok"] == pytest.approx(4.5)


def test_aurora_presplit_arrays_honored_alongside_bare_done(tmp_path, monkeypatch):
    """Regression #4: when /v1/cards/throughput returns bare done/created PLUS product_*/overhead_*, use the pre-split arrays."""
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:8780")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "tok")

    def fake_cp(base_url, token, method, endpoint, payload=None, params=None, timeout=15.0):
        return {
            "created": [[END - 180, "hub"], [END - 170, "hub"]],
            "done": [[END - 120, "worker-1"], [END - 110, "hub"], [END - 100, "hub"]],
            "product_created": [[END - 180, "hub"]],
            "overhead_created": [[END - 170, "hub"]],
            "product_done": [[END - 120, "worker-1"]],
            "overhead_done": [[END - 110, "hub"], [END - 100, "hub"]],
        }

    monkeypatch.setattr(C, "_cp_request", fake_cp)
    ev = C.Cards(tmp_path, clock=lambda: NOW).events()
    assert ev["has_classification"] is True
    assert len(ev["product_created"]) == 1
    assert len(ev["overhead_created"]) == 1
    assert len(ev["product_done"]) == 1 and ev["product_done"][0].gw == "worker-1"
    assert len(ev["overhead_done"]) == 2 and all(e.is_overhead for e in ev["overhead_done"])


def test_chip_summary_6h_fallback_reports_360m_card_window_and_series_uses_it(tmp_path):
    """6h fallback in chip_summary reports card_window_min=360 and excludes pre-6h lookback events."""
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    # Put 1 product card 3 hours ago (outside 60m trailing, inside 6h span) and 1 overhead card 6.5h ago (outside 6h span).
    vs.upsert_item(
        "card:t_3h", kind="card", title="BabyBear feature", gateway="hub",
        created_at=NOW - 4 * 3600, completed_at=NOW - 3 * 3600,
        est_value=5.0, settled_value=5.0, delivery_factor=1.0,
        status="settled", scorer_model="fake", now=NOW,
    )
    vs.upsert_item(
        "card:t_3h_ov", kind="card", title="Independent exact-head review PR #9", gateway="hub",
        created_at=NOW - 4 * 3600, completed_at=NOW - 3 * 3600,
        est_value=0.0, settled_value=0.0, delivery_factor=1.0,
        status="settled", scorer_model="deterministic", now=NOW,
    )
    vs.upsert_item(
        "card:t_65h_ov", kind="card", title="Independent exact-head review PR #1", gateway="hub",
        created_at=NOW - 7 * 3600, completed_at=NOW - int(6.5 * 3600),
        est_value=0.0, settled_value=0.0, delivery_factor=1.0,
        status="settled", scorer_model="deterministic", now=NOW,
    )

    chip = VSER.chip_summary(vs, now=NOW)
    assert chip["product_cards"] == 1
    assert chip["overhead_cards"] == 1
    assert chip["card_window_min"] == 360

    st = ST.Store(tmp_path / "series.sqlite")
    bare_events = {"created": [], "done": [(END - 60, "hub")], "has_classification": False}
    payload = SE.build(st, bare_events, ["hub"], "hub", "1h", now=NOW, value_summary=chip)
    assert payload["product_summary"]["product_cards_per_min"] == pytest.approx(round(1 / 360.0, 4))
    assert payload["product_summary"]["overhead_cards_per_min"] == pytest.approx(round(1 / 360.0, 4))


def test_pool_llm_http_probe_fast_breaks_on_connection_error_and_retries_only_on_404(tmp_path, monkeypatch):
    from urllib.error import HTTPError

    monkeypatch.setenv("HERMES_POOL_LLM_URL", "http://127.0.0.1:18765")
    seen_urls: list[str] = []

    def fail_conn(req, timeout=0.5):
        seen_urls.append(req.full_url)
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(CG, "urlopen", fail_conn)
    assert CG._probe_pool_llm_http(tmp_path) is None
    assert seen_urls == ["http://127.0.0.1:18765/v1/router/status"]

    # On 404 from /v1/router/status, falls through to /status (never /v1/status).
    seen_urls.clear()

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"pools": {"anthropic": {"headroom_pct": 70.0, "stale": False}}}).encode()

    def four_oh_four_then_ok(req, timeout=0.5):
        seen_urls.append(req.full_url)
        if req.full_url.endswith("/v1/router/status"):
            raise HTTPError(req.full_url, 404, "not found", {}, None)
        return _Resp()

    monkeypatch.setattr(CG, "urlopen", four_oh_four_then_ok)
    res = CG._probe_pool_llm_http(tmp_path)
    assert res is not None and "pools" in res
    assert seen_urls == ["http://127.0.0.1:18765/v1/router/status", "http://127.0.0.1:18765/status"]


def test_read_pool_llm_headroom_falls_back_to_aurora_headroom_and_live_availability(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    fresh_z = datetime.fromtimestamp(NOW - 30, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh_offset = datetime.fromtimestamp(NOW - 20, tz=timezone.utc).isoformat()
    fresh_naive = datetime.fromtimestamp(NOW - 10, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    stale_z = datetime.fromtimestamp(NOW - CG.PACING_STALE_S - 60, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Verify naive ISO timestamps parse as UTC (matching Z / +00:00)
    assert CG._parse_iso_ts(fresh_naive) == pytest.approx(NOW - 10, abs=1.0)
    assert CG._parse_iso_ts(fresh_z) == pytest.approx(NOW - 30, abs=1.0)

    # Stale pool-llm HTTP (headroom_pct=null, live_availability) + fresh Aurora /v1/routes/cooldowns headroom
    stale_http = {
        "pools": {
            "anthropic": {"headroom_pct": None, "stale": True, "accounts": "bad-int", "live_availability": 0.9091, "at_reserve": False, "pace_state": "open"},
            "openai-codex": {"headroom_pct": None, "stale": True, "accounts": 12, "live_availability": 80.0, "at_reserve": False, "pace_state": "held"},
            "xai-oauth": {"headroom_pct": None, "stale": True, "accounts": 1, "live_availability": 1.0, "at_reserve": False, "pace_state": "open"},
        },
        "circuit_breaker": {"xai-oauth:primary": {"open": True}},
    }
    aurora_cd = {
        "cooldowns": [],
        "headroom": [
            {"provider": "anthropic", "headroom": 0.098, "updated_at": fresh_z, "raw_json": {"account_count": 10, "at_reserve": False, "pace_state": "open"}},
            {"provider": "openai-codex", "headroom": 38.1667, "updated_at": fresh_offset, "raw_json": {"account_count": 12, "at_reserve": False, "pace_state": "open"}},
            {"provider": "xai-oauth", "headroom": 0.9, "updated_at": fresh_naive, "raw_json": {"account_count": "not-a-num", "at_reserve": False, "pace_state": "held"}},
        ],
    }
    http_calls = 0
    aurora_calls = 0

    def fake_http(root, timeout=0.5):
        nonlocal http_calls
        http_calls += 1
        return stale_http

    def fake_aurora(root, timeout=0.5):
        nonlocal aurora_calls
        aurora_calls += 1
        return aurora_cd

    monkeypatch.setattr(CG, "_probe_pool_llm_http", fake_http)
    monkeypatch.setattr(CG, "_probe_aurora_cooldowns", fake_aurora)

    hr = CG.read_pool_llm_headroom(tmp_path, now=NOW, probe_http=True)
    assert http_calls == 1 and aurora_calls == 1
    assert hr["source"] == "aurora_headroom"
    assert hr["healthy_routes"] == 2
    assert hr["cooled_down_routes"] == 1
    assert hr["providers"]["anthropic"]["headroom_pct"] == 9.8
    assert hr["providers"]["openai-codex"]["headroom_pct"] == 38.2
    # pace_state == "held" caps eff_hr to INTERACTIVE_FLOOR_PCT even when at_reserve is False,
    # and malformed account_count defaults gracefully to 1.
    assert hr["providers"]["xai-oauth"]["headroom_pct"] == CG.INTERACTIVE_FLOOR_PCT
    assert hr["providers"]["xai-oauth"]["accounts"] == 1
    assert hr["providers"]["xai-oauth"]["cooled_down"] is True

    # Stale Aurora headroom falls through to pool-llm live_availability (open breaker -> 0.0, held -> <= 20.0)
    stale_aurora_cd = {
        "cooldowns": [],
        "headroom": [
            {"provider": "anthropic", "headroom": 0.5, "updated_at": stale_z, "raw_json": {"account_count": 10}},
        ],
    }
    monkeypatch.setattr(CG, "_probe_aurora_cooldowns", lambda root, timeout=0.5: stale_aurora_cd)
    hr2 = CG.read_pool_llm_headroom(tmp_path, now=NOW, probe_http=True)
    assert hr2["source"] == "pool_llm_live_availability"
    assert hr2["healthy_routes"] == 1
    assert hr2["cooled_down_routes"] == 2
    assert hr2["providers"]["anthropic"]["accounts"] == 1
    assert hr2["providers"]["openai-codex"]["headroom_pct"] == CG.INTERACTIVE_FLOOR_PCT
    assert hr2["providers"]["xai-oauth"]["headroom_pct"] == 0.0
    assert hr2["providers"]["xai-oauth"]["breaker_open"] is True


def test_aurora_unclassified_bare_rows_omit_false_product_split_while_metadata_rows_classify(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:8780")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "tok")

    # 1. Unclassified 2-tuples from older /v1/cards/throughput must not fabricate 100%-product time-series.
    monkeypatch.setattr(
        C, "_cp_request",
        lambda *a, **k: {"created": [[END - 180, "hub"]], "done": [[END - 120, "worker-1"]]},
    )
    ev_bare = C.Cards(tmp_path, clock=lambda: NOW).events()
    assert ev_bare["has_classification"] is False
    assert "product_done" not in ev_bare and "overhead_done" not in ev_bare

    st = ST.Store(tmp_path / "series.sqlite")
    payload_bare = SE.build(
        st, ev_bare, ["hub", "worker-1"], "hub", "1h", now=NOW,
        value_summary={"product_cards": 3, "overhead_cards": 1, "card_window_min": 60},
    )
    assert "product_cards_out" not in payload_bare
    assert "overhead_cards_out" not in payload_bare
    assert payload_bare["product_summary"]["overhead_ratio_pct"] == pytest.approx(25.0)

    # 2. Enriched /v1/cards/throughput rows with title/lane + optional role/non_blocking metadata classify accurately.
    monkeypatch.setattr(
        C, "_cp_request",
        lambda *a, **k: {
            "created": [
                [END - 180, "hub", "Ship Craftmax furnace batching", "craftmax"],
                [END - 170, "hub", "Craftmax pass", "craftmax", "", {"role": "retro"}],
            ],
            "done": [
                [END - 120, "worker-1", "Ship Craftmax furnace batching", "craftmax"],
                [END - 110, "worker-1", "Craftmax pass", "craftmax", "", {"role": "retro"}],
                {"t": END - 100, "gw": "hub", "title": "Sweep", "lane": "craftmax", "metadata": {"non_blocking": True}},
            ],
        },
    )
    ev_meta = C.Cards(tmp_path, clock=lambda: NOW).events()
    assert ev_meta["has_classification"] is True
    assert len(ev_meta["product_done"]) == 1 and len(ev_meta["overhead_done"]) == 2
    payload_meta = SE.build(st, ev_meta, ["hub", "worker-1"], "hub", "1h", now=NOW)
    assert sum(payload_meta["product_cards_out"]["worker-1"]) == 1
    assert sum(payload_meta["overhead_cards_out"]["worker-1"]) == 1
    assert sum(payload_meta["overhead_cards_out"]["hub"]) == 1


def test_efficiency_ledger_cache_window_failure_and_mutation_isolation(tmp_path):
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    calls = []
    def fetch(path, params):
        calls.append((path, params))
        return {"cards_by_id": {}, "totals": {"total_tokens": 100}}
    assert vs.efficiency_ledger(3600, fetcher=fetch, clock=lambda: 0)["totals"]["total_tokens"] == 100
    hit = vs.efficiency_ledger(3600, fetcher=fetch, clock=lambda: 59)
    hit["totals"]["total_tokens"] = -1
    assert vs.efficiency_ledger(3600, fetcher=fetch, clock=lambda: 59)["totals"]["total_tokens"] == 100
    assert len(calls) == 1
    vs.efficiency_ledger(86400, fetcher=fetch, clock=lambda: 59)
    vs.efficiency_ledger(3600, fetcher=fetch, clock=lambda: 60)
    assert len(calls) == 3
    def failed(*args):
        calls.append("failed")
        raise OSError("older CP / unavailable")
    assert vs.efficiency_ledger(3600, fetcher=failed, clock=lambda: 120) is None
    assert vs.efficiency_ledger(3600, fetcher=failed, clock=lambda: 179) is None
    assert calls.count("failed") == 1
    assert vs.efficiency_ledger(3600, fetcher=fetch, clock=lambda: 180) is not None


def test_sink_priority_is_global_before_token_candidate_cutoff(tmp_path, monkeypatch):
    vs = VST.ValueStore(tmp_path/'value.sqlite')
    candidates = [dict(card_id=f't_positive_{i}', total_tokens=10000-i) for i in range(100)]
    for row in candidates:
        vs.record_event(row['card_id'], item_id='card:'+row['card_id'], item_kind='card',
            event_kind='settled', delta=1, raw_score=1, gateway='hub', title='Ship feature',
            rationale='', created_at=END-100)
    evidence = {row['card_id']: {'total_tokens': row['total_tokens']} for row in candidates}
    evidence['t_hidden_waste'] = {'total_tokens': 100}
    ledger = dict(cards_by_id=evidence, totals={}, by_lane=[], top_sinks=candidates)
    monkeypatch.setattr(vs, 'efficiency_ledger', lambda *a, **k: ledger)
    out = VSER.efficiency_summary(vs, END-1000, END)
    assert len(out['top_token_sinks']) == 25
    assert out['top_token_sinks'][0]['card_id'] == 't_hidden_waste'
    assert out['top_token_sinks'][0]['net_value'] == 0


def test_efficiency_value_joins_lane_totals_and_prioritizes_nonpositive_sinks(tmp_path, monkeypatch):
    vs = VST.ValueStore(tmp_path / "value.sqlite")
    cards = [dict(id="t_good", lane="hermes", title="Ship feature"),
             dict(id="t_zero", lane="hermes", title="No result"),
             dict(id="t_bad", lane="craftmax", title="Failed feature")]
    vs.set_card_categories(cards)
    for tid, delta in (("t_good", 5), ("t_bad", -2)):
        vs.record_event(tid, item_id="card:" + tid, item_kind="card", event_kind="settled" if delta > 0 else "failure",
                        delta=delta, raw_score=abs(delta), gateway="hub", title="Feature",
                        rationale="", created_at=END-100)
    # Historical credit must not leak into the selected window.
    vs.record_event("old", item_id="card:t_bad", item_kind="card", event_kind="settled",
                    delta=10, raw_score=10, gateway="hub", title="Feature", rationale="", created_at=END-90000)
    ledger = dict(cards_by_id={}, totals=dict(waste_token_share_pct=40, merged_prs_per_mtok=.5),
                  by_lane=[dict(lane="hermes", total_tokens=2_000_000, waste_token_share_pct=20, merged_pr_count=1),
                           dict(lane="craftmax", total_tokens=1_000_000, waste_token_share_pct=80, merged_pr_count=0)],
                  top_sinks=[dict(card_id="t_good", total_tokens=2_000_000),
                             dict(card_id="t_zero", total_tokens=500_000),
                             dict(card_id="t_bad", total_tokens=1_000_000)])
    monkeypatch.setattr(vs, "efficiency_ledger", lambda *a, **k: ledger)
    out = VSER.build(vs, "24h", now=NOW)
    assert out["summary"]["waste_token_share_pct"] == out["waste_token_share_pct"] == 40
    assert out["merged_prs_per_mtok"] == .5
    assert out["by_lane"] == [dict(lane="hermes", tokens=2_000_000, waste_token_share_pct=20,
                                    merged_prs=1, net_value=5, val_per_mtok=2.5),
                               dict(lane="craftmax", tokens=1_000_000, waste_token_share_pct=80,
                                    merged_prs=0, net_value=-2, val_per_mtok=-2)]
    assert [r["card_id"] for r in out["top_token_sinks"]] == ["t_bad", "t_zero", "t_good"]
    assert [r["net_value"] for r in out["top_token_sinks"]] == [-2, 0, 5]
    monkeypatch.setattr(vs, "efficiency_ledger", lambda *a, **k: None)
    unavailable = VSER.build(vs, "24h", now=NOW)
    assert unavailable["net"] == out["net"]
    assert unavailable["waste_token_share_pct"] is None
    assert unavailable["by_lane"] == unavailable["top_token_sinks"] == []
