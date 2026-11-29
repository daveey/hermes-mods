"""Mixed-board retry decisions retain the real lane through later cap denials."""
import json

import pytest

from test_self_heal_one_card import sh, env, defect, fill, Board, OPEN, NOW  # noqa: F401

DAY = int(NOW) // 86400 * 86400


@pytest.mark.parametrize("budgeted", [True, False])
def test_backport_after_pacing_then_another_board_cap(env, monkeypatch, budgeted):
    e = env
    monkeypatch.setattr(sh, "lane_config", lambda: {"backlog_ranked": True, "daily_card_cap": 5})
    monkeypatch.setattr(sh, "remote_verify", lambda: False)
    monkeypatch.setattr(sh, "home_runs_on_argv", lambda *a, **kw: [])
    monkeypatch.setattr(sh, "_dupe_check", lambda *a, **kw: None)
    monkeypatch.setattr(sh, "refresh_backlog_report", lambda *a, **kw: None)
    monkeypatch.setattr(sh, "backlog_classify", lambda d: {**d, "backlog_severity_ready": True})
    clock = [1000.0]
    monkeypatch.setattr(sh.time, "monotonic", lambda: clock[0])
    bbdir = e.root / "kanban" / "boards" / "bb"
    bbdir.mkdir(parents=True)
    (bbdir / "board.json").write_text(json.dumps({"slug": "bb"}))
    bb = Board(bbdir / "kanban.db", DAY + 300)
    fill(e.board, 5, now=DAY + 60)
    fill(bb, 1, now=DAY + 60)
    # Highest priority: paced bb, capped default, ordinary bb, then backport bb.
    ds = [defect(symptom=name, component=component, backlog_severity=severity,
                 p_defect=prob, at=DAY + 100)
          for name, component, severity, prob in (
              ("paced alpha", "bb", 4, .99), ("capped beta", "desktop", 4, .9),
              ("paced gamma", "bb", 3, .8), ("old runtime delta", "bb", 1, .5))]
    special = ds[-1]["fingerprint"]
    for d in ds:
        sh._defer_investigation(sh.backlog_classify(d), {"retry_at": sh._iso(DAY + 200)}, e.store)
    sh.LaneState(e.store.root).update(special, status="fixed", card="t_old", fix_card="t_oldfix",
                                    fixed_at=DAY - 86400, fix_shas=["a" * 40], gen=1,
                                    filed_day="2026-11-01")
    monkeypatch.setattr(sh, "stale_checkout", lambda d, shas:
                        {"checkout": "/opt/pinned/core", "sha": "a" * 40, "head": "b" * 40}
                        if d["fingerprint"] == special else None)
    sh._save_json_state(e.store, sh.BACKLOG_ATTEMPT_STATE,
                        {d["fingerprint"]: DAY + i for i, d in enumerate(ds)})
    seen = []

    def runner(argv, **kw):
        board = bb if "--board" in argv and argv[argv.index("--board") + 1] == "bb" else e.board
        return board(argv, **kw)

    def filer(d, **kw):
        seen.append(d["fingerprint"])
        clock[0] += 200
        return sh.file_defect(d, store=e.store, m="live", runner=runner, now=kw["now"],
                              budget_fn=OPEN, backlog_drain=kw.get("backlog_drain", False))

    results = sh.retry_deferred(e.store, now=DAY + 300, filer=filer,
                                **({"seconds": 600} if budgeted else {}))
    assert results[0]["why"] == "intraday pacing"
    assert results[1]["over_cap"]
    if budgeted:
        assert seen == [ds[0]["fingerprint"], ds[1]["fingerprint"], special]
    else:
        assert seen == [d["fingerprint"] for d in ds]
    assert any("backport" in a[a.index("create") + 1] for a in bb.creates())
    assert not e.board.creates()
