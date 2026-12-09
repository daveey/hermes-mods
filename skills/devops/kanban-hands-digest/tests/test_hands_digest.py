"""Tests for hands_digest.py (stdlib + pytest). Run:
uv run --with pytest python -m pytest -q -p no:cacheprovider skills/devops/kanban-hands-digest/tests
"""
import datetime as dt
import importlib.util
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("hands_digest", HERE.parent / "scripts" / "hands_digest.py")
hd = importlib.util.module_from_spec(spec)
sys.modules["hands_digest"] = hd
spec.loader.exec_module(hd)

SCHEMA = """
create table tasks (id text primary key, title text not null, body text, assignee text, status text not null,
  priority integer default 0, created_at integer not null, block_kind text);
create table task_events (id integer primary key autoincrement, task_id text not null, run_id integer,
  kind text not null, payload text, created_at integer not null);
"""
T0 = 1_792_200_000  # 2026-10-16 ~18:20 PDT


TEST_CARDS = []


def make_board(path: Path, cards):
    # Canonical card responses, not a dormant board file. Historical directory
    # labels map to lanes only inside this explicit test service.
    board = 'default' if path.parent.name not in ('other', '_archived') else path.parent.name
    for i, c in enumerate(cards):
        if board == '_archived' or c.get('status', 'blocked') != 'blocked':
            continue
        row = dict(id=c['id'], title=c.get('title', c['id']), lane=board,
            priority=c.get('priority', 0), created_at=T0, blocked_at=T0+i,
            block_kind=c.get('kind'), blocking_question=c.get('reason') or '')
        if c.get('initial'):
            row['holds'] = [{'ask_kind': 'free_text', 'question': hd.initial_reason(c.get('body', ''))}]
        TEST_CARDS.append(row)


@pytest.fixture(autouse=True)
def canonical_cards(tmp_path, monkeypatch):
    import types
    TEST_CARDS.clear()
    monkeypatch.setattr(hd, 'hermes_home', lambda: tmp_path)
    module = types.ModuleType('hermes_cli.aurora_kanban')
    class Client:
        def __init__(self, **kw):
            pass
        def list_cards(self, *, status, limit, offset):
            assert status == 'blocked'
            return TEST_CARDS[offset:offset+limit]
    module.AuroraKanbanClient = Client
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_kanban', module)
    return Client


CFG = {
    "groups": [
        {"name": "Alex", "keywords": ["alex"], "weight": 4},
        {"name": "Watch", "keywords": ["watch"]},
        {"name": "iPhone", "keywords": ["iphone", "phone"]},
        {"name": "mini", "keywords": ["mini", "screen lock"]},
    ],
    "shared_steps": [{
        "id": "ios-install", "sentence": "(?i)\\binstall", "value": "(?:ios-app-)?(\\d{3,4})\\b", "agg": "max",
        "group": "iPhone", "label": "Install iOS build >= {max}", "check": "build {max}",
    }],
    "rules": [{"match": "(?i)her invite", "group": "Alex", "check": "invite alex", "action": "Get Alex to open her invite"}],
    "checks": {},
}


def cfg(**kw):
    c = hd.load_config(None)
    c.update(json.loads(json.dumps(CFG)))
    c.update(kw)
    return c


@pytest.fixture
def home(tmp_path):
    make_board(tmp_path / "kanban.db", [
        {"id": "t_a", "title": "Card A", "kind": "needs_input", "priority": 0,
         "reason": "Code is shipped (hub deployed). Install ios-app-298 on the iPhone by tapping the banner (it's on 290 now). "
                   "Then after 07:00 PT, run the morning script on the Watch. Unblock afterwards."},
        {"id": "t_b", "title": "Card B", "kind": "needs_input", "priority": 2,
         "reason": "Everything is built. He needs to install ios-app-295 from the iPhone banner, then say items 1-7 on the watch."},
        {"id": "t_c", "title": "Card C", "kind": "capability",
         "reason": "Alex hasn't used her invite yet; it expires 2026-10-18 19:55. Unblock once she has opened it."},
        {"id": "t_d", "title": "Card D", "kind": "transient", "reason": "network flaked"},
        {"id": "t_e", "title": "Card E", "kind": None, "initial": True, "reason": "",
         "body": "Goal: x\n\nBlocked until: Sam says which Mac and when Alex is available.\n"},
        {"id": "t_f", "title": "Card F", "kind": "needs_input",
         "reason": "ACTION: turn off screen lock on the mini DEVICE: mini UNBLOCKS-WHEN: sysadminctl says off CHECK: lock_off"},
        {"id": "t_g", "title": "Running", "status": "running", "kind": None},
    ])
    make_board(tmp_path / "kanban/boards/other/kanban.db", [
        {"id": "t_x", "title": "Other board", "kind": "needs_input", "reason": "ACTION: plug the watch in"}])
    make_board(tmp_path / "kanban/boards/_archived/kanban.db", [
        {"id": "t_z", "title": "Archived", "kind": "needs_input", "reason": "ACTION: ignore me"}])
    return tmp_path


def now():
    return dt.datetime(2026, 10, 17, 8, 0, tzinfo=hd.tz(cfg()))


def test_collect_filters_human_blocks_and_boards(home):
    cards = hd.collect(cfg(), home)
    ids = sorted((c["board"], c["id"]) for c in cards)
    assert ids == [("default", "t_a"), ("default", "t_b"), ("default", "t_c"), ("default", "t_e"),
                   ("default", "t_f"), ("other", "t_x")]
    e = next(c for c in cards if c["id"] == "t_e")
    assert e["reason"] == "Sam says which Mac and when Alex is available."


def test_parse_structured_single_line():
    st = hd.parse_structured("ACTION: tap the bear DEVICE: EchoEar UNBLOCKS-WHEN: hub sees tap CHECK: tapped 3 "
                             "DEADLINE: 2026-10-18T19:55-07:00")
    assert st == {"actions": ["tap the bear"], "device": "EchoEar", "unblocks_when": "hub sees tap",
                  "check": "tapped 3", "deadline": "2026-10-18T19:55-07:00"}
    multi = hd.parse_structured("Built.\nACTION: one\nACTION: two\nUNBLOCKS-WHEN: x")
    assert multi["actions"] == ["one", "two"]
    assert hd.parse_structured("no keys here: just text") == {}


def test_shared_step_dedupes_and_keeps_rest_of_sentence(home):
    d = hd.build(hd.collect(cfg(), home), cfg(), now=now())
    shared = [i for i in d["items"] if i["kind"] == "shared"]
    assert len(shared) == 1
    s = shared[0]
    assert s["action"] == "Install iOS build >= 298" and s["check"] == "build 298"
    assert sorted(c["id"] for c in s["cards"]) == ["t_a", "t_b"]
    b = next(i for i in d["items"] if i["kind"] == "card" and i["cards"][0]["id"] == "t_b")
    assert b["action"] == "Say items 1-7 on the watch."
    assert b["group"] == "Watch"
    a = next(i for i in d["items"] if i["kind"] == "card" and i["cards"][0]["id"] == "t_a")
    assert "install" not in a["action"].lower() and "shipped" not in a["action"].lower()
    assert a["action"].startswith("After 07:00 PT, run the morning script")
    assert a["windows"] == ["after 07:00 PT"]
    assert a["unblocks_when"] == "Unblock afterwards."


def test_rules_deadline_and_ordering(home):
    d = hd.build(hd.collect(cfg(), home), cfg(), now=now())
    first = d["items"][0]
    assert first["cards"][0]["id"] == "t_c" and first["urgent"]
    assert first["action"] == "Get Alex to open her invite" and first["check"] == "invite alex"
    assert first["deadline"] == dt.datetime(2026, 10, 18, 19, 55, tzinfo=hd.tz(cfg()))
    # beyond the horizon -> not urgent
    d2 = hd.build(hd.collect(cfg(deadline_horizon_hours=12), home), cfg(deadline_horizon_hours=12), now=now())
    assert not next(i for i in d2["items"] if i["cards"][0]["id"] == "t_c")["urgent"]
    groups = [i["group"] for i in d["items"]]
    # group order follows config after the urgent block; shared step leads its group
    assert groups.index("Alex") < groups.index("Watch") < groups.index("iPhone") < groups.index("mini")
    iphone = [i for i in d["items"] if i["group"] == "iPhone"]
    assert iphone[0]["kind"] == "shared"


def test_structured_reason_wins(home):
    d = hd.build(hd.collect(cfg(), home), cfg(), now=now())
    f = next(i for i in d["items"] if i["cards"][0]["id"] == "t_f")
    assert (f["action"], f["group"], f["unblocks_when"], f["check"]) == (
        "turn off screen lock on the mini", "mini", "sysadminctl says off", "lock_off")


def test_summarize_drops_status_and_lead_in():
    a, w = hd.summarize_action("Everything else has shipped (BB Pod 918). Sam: on the iPhone 8, open Settings and "
                               "turn ON UI Automation. Unblock and I'll do the proof.")
    assert a == "On the iPhone 8, open Settings and turn ON UI Automation."
    assert w == "Unblock and I'll do the proof."
    a, _ = hd.summarize_action("The rest needs Sam's hands, in this order (before 22:00 PT): 1) plug the phone in; "
                               "2) lock it.")
    assert a.startswith("1) plug the phone in")


def test_pick_group_scores_keywords():
    g = cfg()["groups"]
    assert hd.pick_group("open the app on the watch, then the watch again, phone", g) == "Watch"
    assert hd.pick_group("ask Alex on her iPhone", g) == "Alex"
    assert hd.pick_group("nothing matches", g) == "Other"


def _script(path: Path, body: str) -> str:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_checks_auto_unblock_end_to_end(home, tmp_path):
    log = tmp_path / "hermes.log"
    fake = _script(tmp_path / "hermes", f'echo "$@" >> {log}\necho unblocked\n')
    ok = _script(tmp_path / "ok.sh", 'echo "invite state enrolled ($1)"; exit 0\n')
    pending = _script(tmp_path / "pending.sh", 'echo "still waiting"; exit 1\n')
    c = cfg(hermes_bin=fake, checks={
        "invite": {"cmd": ok + " {0}", "unblock": True},
        "build": {"cmd": ok + " {0}", "unblock": True},      # bound to a shared step: never unblocks a card
        "lock_off": {"cmd": pending, "unblock": True},
    })
    d = hd.build(hd.collect(c, home), c, now=now())
    events = hd.apply_checks(d, c)
    assert [(e["card"], e["unblocked"]) for e in events] == [("t_c", True)]
    args = log.read_text().strip().splitlines()
    assert args == ["kanban unblock --reason auto-check `invite alex` passed: invite state enrolled (alex) t_c"]
    shared = next(i for i in d["items"] if i["kind"] == "shared")
    assert shared["status"]["state"] == "ok"
    f = next(i for i in d["items"] if i["cards"][0]["id"] == "t_f")
    assert f["status"] == {"state": "pending", "line": "still waiting"}
    text = hd.render(d, c)
    assert "== ✓ Already done (auto-checked)" in text and "→ card unblocked" in text
    # --no-unblock and dry-run paths
    log.unlink()
    d = hd.build(hd.collect(c, home), c, now=now())
    assert hd.apply_checks(d, c, do_unblock=False) == []
    assert not log.exists()
    ev = hd.apply_checks(hd.build(hd.collect(c, home), c, now=now()), c, dry=True)
    assert ev[0]["out"].startswith("dry-run:") and not log.exists()


def test_unblock_on_named_board_passes_board(tmp_path):
    log = tmp_path / "log"
    fake = _script(tmp_path / "hermes", f'echo "$@" >> {log}\n')
    ok, _ = hd.unblock({"id": "t_x", "board": "other"}, "note", {"hermes_bin": fake})
    assert ok and log.read_text().strip() == "kanban --board other unblock --reason note t_x"


def test_unknown_check_is_reported_not_crashing(home):
    c = cfg()
    d = hd.build(hd.collect(c, home), c, now=now())
    hd.apply_checks(d, c)
    first = d["items"][0]
    assert first["status"]["state"] == "unknown"


def test_render_fits_max_chars_and_counts(home):
    c = cfg()
    d = hd.build(hd.collect(c, home), c, now=now())
    full = hd.render(d, c)
    assert full.startswith("Hands-on digest: 6 cards waiting on you")
    assert "⏰ TIME-SENSITIVE" in full and "t_x@other" in full
    long = [{"id": f"t_{i}", "board": "default", "title": "T" * 80, "priority": 0, "kind": "needs_input",
             "blocked_at": T0, "reason": "ACTION: " + "open the phone and tap the thing " * 10} for i in range(8)]
    d = hd.build(long, c, now=now())
    big = hd.render(d, c)
    small = hd.render(d, c, max_chars=len(big) // 2)
    assert len(small) <= len(big) // 2 and small.count("\n1. ") + small.count("\n8. ") == 2
    assert hd.render(hd.build([], c, now=now()), c) == ""


def test_cli_json_and_checks_only_silent(home, capsys):
    cfgp = home / "cfg.json"
    cfgp.write_text(json.dumps(CFG))
    assert hd.main(["--config", str(cfgp), "--home", str(home), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["items"]) == 7  # 6 card items + 1 shared install step
    assert hd.main(["--config", str(cfgp), "--home", str(home), "--checks-only"]) == 0
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------- Aurora graph health

@pytest.fixture(autouse=True)
def _no_live_control_plane(monkeypatch):
    for key in ("HERMES_AURORA_CP_URL", "HERMES_CONTROL_PLANE_URL", "HERMES_AURORA_CP_TOKEN",
                "HERMES_CP_API_TOKEN", "HERMES_CONTROL_PLANE_TOKEN"):
        monkeypatch.delenv(key, raising=False)


UNHEALTHY = {
    "healthy": False, "open_asks": 0, "blocked_cards": 69,
    "issues": [{"code": "stranded_blocked_cards", "count": 2}, {"code": "high_run_cards", "count": 1}],
    "stranded_blocked": [{"card_id": "t_a", "owner_kind": "project_inbox", "block_kind": "dependency", "title": "A"}],
    "unwatched_asks": [], "dependency_bottlenecks": [],
    "high_run_cards": [{"card_id": "t_b", "status": "running", "run_count": 42,
                        "required_capabilities": ["git"], "title": "B"}],
}


def test_zero_open_asks_is_not_reported_healthy():
    text = hd.render_graph_health(UNHEALTHY)
    assert "NOT HEALTHY" in text and "0 open asks" in text
    assert "t_a [project_inbox/dependency]" in text
    assert "t_b running 42 runs" in text


def test_graph_health_unreachable_is_unknown_not_ok():
    text = hd.render_graph_health({"error": "HTTP 404 from x/v1/health/graph"})
    assert "UNKNOWN" in text and "Zero asks does not mean nothing is stuck" in text
    assert "OK" not in text.split("UNKNOWN")[0]


def test_fetch_graph_health_sends_bearer_and_parses():
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"healthy": True}).encode()

    def opener(req, timeout):
        seen["url"], seen["auth"] = req.full_url, req.get_header("Authorization")
        return Resp()

    assert hd.fetch_graph_health("http://cp:8780", "tok", opener=opener) == {"healthy": True}
    assert seen == {"url": "http://cp:8780/v1/health/graph", "auth": "Bearer tok"}
    assert hd.fetch_graph_health("http://127.0.0.1:1", "", timeout=0.5).get("error")


def test_main_appends_graph_health_when_cp_configured(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://cp:8780")
    monkeypatch.setattr(hd, "fetch_graph_health", lambda url, token: UNHEALTHY)
    home = tmp_path / "home"
    (home / "kanban").mkdir(parents=True)
    assert hd.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["graph_health"]["blocked_cards"] == 69
    assert hd.main(["--no-graph-health", "--json"]) == 0
    assert "graph_health" not in json.loads(capsys.readouterr().out)


def test_graph_health_odd_replies_render_unknown_not_blank():
    assert "UNKNOWN" in hd.render_graph_health({})
    assert "UNKNOWN" in hd.render_graph_health(None)
    assert "UNKNOWN" in hd.render_graph_health(["not", "a", "dict"])
    sparse = {"healthy": False, "issues": [{"code": "high_run_cards", "count": 1}], "high_run_cards": [{}]}
    assert "? ? ? runs" in hd.render_graph_health(sparse)


def test_fetch_graph_health_non_dict_and_incomplete_read():
    import http.client

    class Resp:
        def __init__(self, body=None, exc=None):
            self.body, self.exc = body, exc

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            if self.exc:
                raise self.exc
            return self.body

    assert "error" in hd.fetch_graph_health("http://cp", opener=lambda r, timeout: Resp(b"[1]"))
    assert "error" in hd.fetch_graph_health("http://cp", opener=lambda r, timeout: Resp(b"{}"))
    inc = http.client.IncompleteRead(b"")
    assert "error" in hd.fetch_graph_health("http://cp", opener=lambda r, timeout: Resp(exc=inc))


def test_graph_health_fits_max_chars_budget(tmp_path, monkeypatch, capsys):
    big = dict(UNHEALTHY)
    big["stranded_blocked"] = [{"card_id": f"t_{i}", "owner_kind": "project_inbox", "block_kind": "dependency",
                                "title": "x" * 300} for i in range(40)]
    big["issues"] = [{"code": "stranded_blocked_cards", "count": 40}, {"code": "high_run_cards", "count": 1}]
    assert len(hd.render_graph_health(big, max_chars=600)) <= 600
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://cp:8780")
    monkeypatch.setattr(hd, "fetch_graph_health", lambda url, token: big)
    home = tmp_path / "home"
    (home / "kanban").mkdir(parents=True)
    assert hd.main(["--max-chars", "1500"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Board health: NOT HEALTHY") and len(out) <= 1500


def test_empty_digest_and_healthy_board_stays_silent(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://cp:8780")
    monkeypatch.setattr(hd, "fetch_graph_health", lambda url, token: {"healthy": True, "issues": []})
    home = tmp_path / "home"
    (home / "kanban").mkdir(parents=True)
    assert hd.main([]) == 0
    assert capsys.readouterr().out == ""
