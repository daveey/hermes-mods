"""user-steps tests: fake LLM, fake board + state.db under a temp HERMES_HOME. No network, no real home."""
import importlib.util
import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _load("user_steps_core", ROOT / "core.py")
sys.modules["user_steps_core"] = core


# ---- fixtures ------------------------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    import types
    monkeypatch.setitem(sys.modules, 'hermes_cli.install_identity', types.SimpleNamespace(get_install_id=lambda: 'test-install'))
    monkeypatch.setitem(sys.modules, 'hermes_cli.profiles', types.SimpleNamespace(current_profile_name=lambda: 'default'))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    db = sqlite3.connect(tmp_path / "state.db")
    db.execute("create table sessions (id text primary key, parent_session_id text, end_reason text, source text)")
    db.commit()
    db.close()
    return tmp_path


def add_session(home, sid, parent=None, end_reason=None, source="desktop"):
    db = sqlite3.connect(home / "state.db")
    db.execute("insert or replace into sessions values (?,?,?,?)", (sid, parent, end_reason, source))
    db.commit()
    db.close()


class FakeBoard(core.Cards):
    """A throwaway kanban.db under the temp HERMES_HOME (tasks: id, title, body, status)."""

    def __init__(self, home):
        self.db = home / "kanban.db"
        c = sqlite3.connect(self.db)
        c.execute("create table if not exists tasks (id text primary key, title text, body text, status text,"
                  " key text, chat text)")
        c.commit()
        c.close()
        self.n = 0

    def _q(self, sql, args=()):
        c = sqlite3.connect(self.db)
        try:
            r = c.execute(sql, args).fetchall()
            c.commit()
            return r
        finally:
            c.close()

    def create(self, session_id, title, body, key):
        hit = self._q("select id from tasks where key=?", (key,))
        if hit:
            return {"id": hit[0][0], "board": "default"}
        self.n += 1
        tid = f"t_{self.n:08x}"
        self._q("insert into tasks values (?,?,?,?,?,?)", (tid, title, body, "blocked", key, session_id))
        return {"id": tid, "board": "default"}

    def update(self, card, title, body):
        self._q("update tasks set title=?, body=? where id=?", (title, body, card["id"]))

    def archive(self, card):
        self._q("update tasks set status='archived' where id=?", (card["id"],))
        return True

    def rows(self):
        return self._q("select id, title, body, status, chat from tasks order by id")


def fake_llm(payload):
    calls = []

    def llm(system, user):
        calls.append(user)
        return json.dumps(payload) if not callable(payload) else json.dumps(payload(user))

    llm.calls = calls
    return llm


def boom(system, user):
    raise TimeoutError("aux model down")


def ledger(home):
    return core.Ledger(home / "user-steps", home / "state.db")


def run(home, reply, sid="S1", llm=None, cards=None, user_msg="", framed=True):
    return core.process_reply(reply, sid, user_msg=user_msg, llm=llm, ledger=ledger(home), cards=cards,
                              framed=framed, session_ref=f"@session:default/{sid}")


def directives(text):
    return re.findall(r'::user-step\{id="([^"]+)" s="([^"]*)"(?: t="([^"]*)")?\}', text)


# ---- extractor: one case per kind ----------------------------------------------------------------------

APPROVE = "Build 412 passed every check.\n\nWant me to deploy build 412 to prod now?"
DO = "The firmware is staged.\n\nPlug the watch into the charger and tell me when it shows the green ring."
CHOOSE = "Two ways to fix it.\n\nShould I use Postgres or SQLite for the cache? I recommend SQLite."
INPUT = "I need one more thing.\n\nWhat Wi-Fi network name should the hub join?"


def test_approve_step_is_recorded_framed_and_carded(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    llm = fake_llm({"steps": [{"text": "Approve deploying build 412 to prod", "kind": "approve",
                               "verbatim_span": "Want me to deploy build 412 to prod now?"}], "resolved": []})
    out = run(home, APPROVE, llm=llm, cards=board)
    assert out["source"] == "model" and len(out["steps"]) == 1
    st = out["steps"][0]
    assert st["kind"] == "approve" and st["id"].startswith("us_") and st["status"] == "open"
    # the paragraph became a directive that carries its text; the other paragraph is untouched
    assert out["text"].startswith("Build 412 passed every check.\n\n::user-step{")
    (ids, s, t), = directives(out["text"])
    assert ids == st["id"] and s == "S1" and core.dec(t) == "Want me to deploy build 412 to prod now?"
    # ledger + rolling card
    assert [x["id"] for x in ledger(home).open_steps("S1")] == [st["id"]]
    (tid, title, body, status, chat), = board.rows()
    assert status == "blocked" and chat == "S1" and "Approve deploying build 412" in title and st["id"] in body


def test_do_choose_input_kinds(home):
    add_session(home, "S1")
    cases = [
        (DO, {"text": "Plug the watch into the charger", "kind": "do",
              "verbatim_span": "Plug the watch into the charger and tell me when it shows the green ring."}, "do", []),
        (CHOOSE, {"text": "Pick the cache backend", "kind": "choose", "options": ["SQLite", "Postgres"],
                  "verbatim_span": "Should I use Postgres or SQLite for the cache?"}, "choose", ["SQLite", "Postgres"]),
        (INPUT, {"text": "Tell me the Wi-Fi network name", "kind": "input",
                 "verbatim_span": "What Wi-Fi network name should the hub join?"}, "input", []),
    ]
    for i, (reply, step, kind, opts) in enumerate(cases):
        sid = f"K{i}"
        add_session(home, sid)
        out = run(home, reply, sid=sid, llm=fake_llm({"steps": [step], "resolved": []}))
        assert [s["kind"] for s in out["steps"]] == [kind], reply
        assert out["steps"][0]["options"] == opts
        assert len(directives(out["text"])) == 1


def test_choose_without_options_degrades_to_input_and_bad_kind_to_input(home):
    add_session(home, "S1")
    out = run(home, CHOOSE, llm=fake_llm({"steps": [
        {"text": "Pick one", "kind": "choose", "options": ["SQLite"], "verbatim_span": "Should I use Postgres or SQLite"},
        {"text": "Say which you recommend", "kind": "weird", "verbatim_span": "I recommend SQLite."}]}))
    assert [s["kind"] for s in out["steps"]] == ["input"]
    # The recommendation is narrative, not a second user request.
    (ids, _, _), = directives(out["text"])
    assert ids.split(",") == [s["id"] for s in out["steps"]]


# ---- no steps: mention-only, hypothetical, code blocks -------------------------------------------------

MENTION = "Deployed build 412; it is live on prod and the smoke test passed. Nothing is waiting on you."
HYPO = ("All done. If you ever want me to roll it back, run `hermes rollback 412`.\n\n"
        "Unless you say otherwise, I'll leave the canary at 5%.")
CODE = ("Here is the script:\n\n```bash\n# should I keep this? want me to delete it?\nrm -rf build/\n```\n\n"
        "> Want me to deploy it? (quoting your old message)\n\nThat's the whole change.")


@pytest.mark.parametrize("reply", [MENTION, HYPO, CODE])
def test_regex_fallback_finds_no_steps_in_mentions_hypotheticals_code(home, reply):
    add_session(home, "S1")
    board = FakeBoard(home)
    out = run(home, reply, llm=boom, cards=board)
    assert out["steps"] == [] and out["text"] is None and board.rows() == []


@pytest.mark.parametrize("reply,span", [
    (HYPO, "If you ever want me to roll it back, run `hermes rollback 412`."),
    (HYPO, "Unless you say otherwise, I'll leave the canary at 5%."),
    (CODE, "should I keep this? want me to delete it?"),
    (CODE, "Want me to deploy it?"),
    (MENTION, "Want me to restart the gateway?"),  # hallucinated: not in the reply at all
])
def test_guards_drop_model_steps_that_are_hypothetical_quoted_coded_or_invented(home, reply, span):
    add_session(home, "S1")
    out = run(home, reply, llm=fake_llm({"steps": [{"text": "x", "kind": "approve", "verbatim_span": span}]}))
    assert out["steps"] == [] and out["text"] is None


def test_regex_fallback_still_catches_a_real_ask(home):
    add_session(home, "S1")
    out = run(home, APPROVE, llm=boom)
    assert out["source"] == "regex" and "aux model down" in out["error"]
    assert [s["kind"] for s in out["steps"]] == ["approve"]
    assert len(directives(out["text"])) == 1


def test_plain_report_with_nothing_open_skips_the_model(home):
    add_session(home, "S1")
    llm = fake_llm({"steps": []})
    out = run(home, "Merged PR 12 and deployed it. Tests: 41 passed.", llm=llm)
    assert out["source"] == "skip" and llm.calls == []


# ---- resolve by the user's message ---------------------------------------------------------------------

def test_user_message_resolves_open_step_and_archives_card(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    first = run(home, DO, llm=fake_llm({"steps": [{"text": "Plug the watch in", "kind": "do",
                                                   "verbatim_span": "Plug the watch into the charger"}]}), cards=board)
    sid = first["steps"][0]["id"]
    assert board.rows()[0][3] == "blocked"
    llm = fake_llm(lambda user: {"steps": [], "resolved": [sid] if "green ring now" in user else []})
    out = run(home, "Great, I see the watch online. Flashing now.", user_msg="done, green ring now", llm=llm,
              cards=board)
    assert out["resolved"] == [sid] and out["text"] is None
    assert sid in llm.calls[0] and "done, green ring now" in llm.calls[0]  # open steps + user msg reach the model
    assert ledger(home).open_steps("S1") == []
    step = ledger(home).read("S1")["steps"][0]
    assert step["status"] == "resolved" and step["resolved_by"] == "model"
    assert board.rows()[0][3] == "archived" and ledger(home).read("S1")["card"] is None


def test_model_cannot_resolve_unknown_ids(home):
    add_session(home, "S1")
    run(home, DO, llm=fake_llm({"steps": [{"text": "Plug in", "kind": "do", "verbatim_span": "Plug the watch"}]}))
    out = run(home, "ok?", llm=fake_llm({"steps": [], "resolved": ["us_nope"]}))
    assert out["resolved"] == [] and len(ledger(home).open_steps("S1")) == 1


BUILD_ASK = "Build the combined Ask Eve /admin (Eve's desk + Control room) per build-plan.md?"
NOTICE = ("✔ [default] @default Kanban t_0123 done — Verify and recover Eve UX handoff notification\n"
          "Verified the original chat's completion notice.")
RESTATED = (f"The combined design and its build plan are finished.\n\n**Your call:** \"{BUILD_ASK}\" is in your "
            "For you queue:\n- **Go:** I build it.\n- **Hold:** nothing happens.")


def _open_build_ask(home):
    add_session(home, "S1")
    run(home, f"Plan done. {BUILD_ASK}", llm=fake_llm({"steps": [{"text": BUILD_ASK, "kind": "choose",
                                                                 "verbatim_span": BUILD_ASK,
                                                                 "options": ["Go", "Hold"]}]}))
    [step] = ledger(home).open_steps("S1")
    return step["id"]


def test_notice_turn_restating_an_open_ask_never_resolves_it(home):
    """hub 20261030_071719_cde14c: a kanban notice started the turn, the reply quoted the open decision verbatim,
    and the model still listed it as resolved: the tile vanished unanswered."""
    sid = _open_build_ask(home)
    out = run(home, RESTATED, user_msg=NOTICE, llm=fake_llm({"steps": [], "resolved": [sid]}))
    assert out["resolved"] == []
    assert [s["id"] for s in ledger(home).open_steps("S1")] == [sid]


def test_notice_turn_model_listed_repeat_is_never_resolved(home):
    sid = _open_build_ask(home)
    reply = "Plan finished. Your go on the build is still in your For you queue."
    out = run(home, reply, user_msg="[owner-wake] Card(s) this chat owns parked",
              llm=fake_llm({"steps": [], "resolved": [sid],
                            "repeats": [{"id": sid, "verbatim_span": "Your go on the build is still in your For you queue."}]}))
    assert out["resolved"] == [] and [s["id"] for s in ledger(home).open_steps("S1")] == [sid]


def test_typed_answer_still_resolves_when_the_reply_quotes_the_ask(home):
    sid = _open_build_ask(home)
    out = run(home, f"Going ahead: {BUILD_ASK} Yes, starting with the API contracts.", user_msg="go",
              llm=fake_llm({"steps": [], "resolved": [sid]}))
    assert out["resolved"] == [sid] and ledger(home).open_steps("S1") == []


def test_notice_turn_can_still_resolve_a_step_the_reply_does_not_restate(home):
    sid = _open_build_ask(home)
    out = run(home, "The card finished and the build is merged; nothing is waiting on you.", user_msg=NOTICE,
              llm=fake_llm({"steps": [], "resolved": [sid]}))
    assert out["resolved"] == [sid]


def test_runtime_message_detection():
    assert core._runtime_message(NOTICE) and not core._runtime_message("")
    assert core._runtime_message("[owner-wake] Card(s) this chat owns parked")
    assert core._runtime_message("⏸ [macbook] @default Kanban t_1 blocked")
    assert not core._runtime_message("go") and not core._runtime_message("[link] see this")


def test_runtime_message_detection_covers_every_notice_glyph():
    """Core's ⏳ wait notice and the other watcher glyphs are notices; a typed reply opening with an emoji is not."""
    for notice in ("\u23f3 [default] @default Kanban t_1: t_1 (Review) has been ready 30 min with no worker",
                   "\u23f1 [hub:default] @default Kanban t_1 timed out", "\U0001f440 [default] @default Kanban t_1",
                   "\U0001f6d1 [default] @default Kanban t_1", "\u26d4 [default] @default Kanban t_1 gave up",
                   "\U0001f504 [default] @default Kanban t_1", "\u2139\ufe0f [default] @default Kanban t_1"):
        assert core._runtime_message(notice), notice
    for typed in ("\U0001f44d go", "\u2705 done, I pressed it", "\u26a0 careful, but go"):
        assert not core._runtime_message(typed), typed


def test_extract_prompt_says_notices_answer_nothing():
    assert "answers no step" in core.SYSTEM and "never resolved" in core.SYSTEM


# ---- ledger lineage ------------------------------------------------------------------------------------

def test_ledger_follows_compression_lineage_not_subagents(home):
    add_session(home, "A", end_reason="compression")
    add_session(home, "B", parent="A", end_reason="compressed")
    add_session(home, "C", parent="B")
    add_session(home, "SUB", parent="C", source="subagent")  # parent C is not compressed -> own root
    assert core.lineage("C", home / "state.db") == ["C", "B", "A"]
    lg = ledger(home)
    assert lg.root("C") == "A" and lg.root("SUB") == "SUB"
    out = run(home, APPROVE, sid="A", llm=fake_llm({"steps": [{"text": "Approve deploy", "kind": "approve",
                                                               "verbatim_span": "Want me to deploy build 412"}]}))
    sid = out["steps"][0]["id"]
    assert [s["id"] for s in lg.open_steps("C")] == [sid]  # visible from the compressed tip
    assert lg.open_steps("SUB") == []
    assert (home / "user-steps" / "A.json").is_file()
    assert lg.find(sid, "C")[0] == "A" and lg.find(sid)[0] == "A"  # by hint and by scan


# ---- rolling card lifecycle + REST resolve -------------------------------------------------------------

def test_rolling_card_create_update_archive_via_rest(home):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = _load("user_steps_api", ROOT / "dashboard" / "plugin_api.py")
    add_session(home, "S1")
    board = FakeBoard(home)
    a = run(home, APPROVE, llm=fake_llm({"steps": [{"text": "Approve deploy", "kind": "approve",
                                                    "verbatim_span": "Want me to deploy build 412"}]}), cards=board)
    b = run(home, INPUT, llm=fake_llm({"steps": [{"text": "Name the Wi-Fi", "kind": "input",
                                                  "verbatim_span": "What Wi-Fi network name"}]}), cards=board)
    ids = [a["steps"][0]["id"], b["steps"][0]["id"]]
    rows = board.rows()
    assert len(rows) == 1 and "(+1 more)" in rows[0][1] and all(i in rows[0][2] for i in ids)  # ONE card, updated

    app = FastAPI()
    # Canonical queue reads need a real Mirror with healthy empty remote membership; the FakeBoard's
    # legacy schema is not a mirror board, so the Mirror has none.
    mirror = api._load("kanban_mirror").Mirror(
        api._load("core"), api._load("core").ActionStore(home / "user-steps" / "actions.sqlite3"), boards={})
    mirror.remote.cards = lambda owner: []
    app.include_router(api.create_router(home / "user-steps", home / "state.db", cards=board, kanban_mirror=mirror),
                       prefix="/api/plugins/user-steps")
    c = TestClient(app)
    ping = c.get("/api/plugins/user-steps/ping").json()
    assert ping["api"] >= 1
    # detection field (desktop-1321064734): REST path reports stale counts, never errors
    assert set(ping["stale"]) == {"answeredOpen", "planPending", "answeredOpenIds", "duplicateOpen", "duplicateSessions"}
    got = c.get("/api/plugins/user-steps/steps", params={"session": "S1"}).json()
    assert [s["id"] for s in got["steps"]] == ids and got["card"]["id"] == rows[0][0]  # oldest first
    one = c.get("/api/plugins/user-steps/step", params={"id": ids[0], "s": "S1"}).json()["step"]
    assert one["kind"] == "approve" and one["paragraph"].startswith("Want me to deploy")
    assert c.get("/api/plugins/user-steps/step", params={"id": ids[0]}).json()["step"] is None

    # Direction B retires generic Done/Go. Unknown legacy requests cannot grant
    # approval or archive unrelated rolling tracking cards.
    for sid in ids:
        r = c.post("/api/plugins/user-steps/resolve", json={"id": sid, "session": "S1", "resolution": "Go"})
        assert r.status_code == 410
    assert board.rows() == rows
    after = c.get("/api/plugins/user-steps/steps", params={"session": "S1"}).json()
    assert [s['id'] for s in after['steps']] == ids
    canonical = c.get('/api/plugins/user-steps/requests', params={'session':'S1'}).json()['requests']
    assert len(canonical) == 2
    approval = next(r for r in canonical if r['kind'] == 'approval')
    question = next(r for r in canonical if r['kind'] == 'input')
    assert approval['state'] == 'needs_context' and not approval['scope']['complete']
    assert question['state'] == 'open' and question['scope']['complete']
    assert all(c['effect'] == 'answer' for c in question['choices'])
    assert all(not any(ref['type'] == 'kanban' for ref in r['aliases']) for r in canonical)


def test_archive_failure_keeps_card_pointer(home):
    add_session(home, "S1")

    class Stuck(FakeBoard):
        def archive(self, card):
            return False

    board = Stuck(home)
    out = run(home, APPROVE, llm=fake_llm({"steps": [{"text": "Approve", "kind": "approve",
                                                      "verbatim_span": "Want me to deploy"}]}), cards=board)
    lg = ledger(home)
    core.resolve(lg, "S1", [out["steps"][0]["id"]], "Go", "desktop")
    assert core.sync_card(lg, "S1", "S1", "", board)["id"] == board.rows()[0][0]
    assert lg.read("S1")["card"] is not None


# ---- frame: text is never lost -------------------------------------------------------------------------

def test_attr_encoding_roundtrip_and_grammar():
    s = 'Reply "yes" or {no} \\ then\nnew line'
    e = core.enc(s)
    assert '"' not in e and "{" not in e and "}" not in e and "\n" not in e
    assert core.dec(e) == s


def test_long_paragraph_falls_back_to_line_then_to_appending(home):
    long_para = ("Context " * 140).strip() + "\nWant me to ship it?"
    steps = [{"id": "us_a", "verbatim_span": "Want me to ship it?"}]
    out = core.frame(long_para, steps, "S1")
    assert out.startswith("Context Context") and out.endswith('::user-step{id="us_a" s="S1" t="Want me to ship it?"}')
    huge_line = "Want me to ship it? " + "because " * 200
    out = core.frame(huge_line, steps, "S1")
    assert out.startswith(huge_line) and out.endswith('::user-step{id="us_a" s="S1"}')  # text kept, no t


def test_framing_off_for_non_desktop_keeps_text(home):
    add_session(home, "S1", source="cli")
    out = run(home, APPROVE, framed=False, llm=fake_llm({"steps": [{"text": "Approve", "kind": "approve",
                                                                    "verbatim_span": "Want me to deploy"}]}))
    assert out["text"] is None and len(out["steps"]) == 1


# ---- hooks ---------------------------------------------------------------------------------------------

def _plugin(monkeypatch, home):
    monkeypatch.setitem(sys.modules, "user_steps_core", core)
    mod = _load("user_steps_plugin", ROOT / "__init__.py")
    return mod


def test_pre_llm_call_note_only_when_steps_are_open(home, monkeypatch):
    plugin = _plugin(monkeypatch, home)
    monkeypatch.setattr(plugin, "_ledger", lambda: ledger(home))
    add_session(home, "S1")
    assert plugin.pre_llm_call(session_id="S1", user_message="hi", platform="tui") is None
    run(home, APPROVE, llm=fake_llm({"steps": [{"text": "Approve deploy", "kind": "approve",
                                                "verbatim_span": "Want me to deploy"}]}))
    note = plugin.pre_llm_call(session_id="S1", user_message="what's left?", platform="tui")["context"]
    assert "Canonical requests" in note and "Approve deploy" in note
    assert '"complete": false' in note
    assert plugin._USER_MSG["S1"] == "what's left?"
    assert plugin.pre_llm_call(session_id="S1", platform="cron") is None


def test_transform_skips_workers_and_subagents(home, monkeypatch):
    plugin = _plugin(monkeypatch, home)
    called = []
    monkeypatch.setattr(plugin.core, "process_reply", lambda *a, **k: called.append(1) or {"text": "X"})
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_1")
    assert plugin.transform_llm_output(response_text=APPROVE, session_id="S1", platform="tui") is None
    monkeypatch.delenv("HERMES_KANBAN_TASK")
    assert plugin.transform_llm_output(response_text=APPROVE, session_id="S1", platform="subagent") is None
    assert called == []
    assert plugin.transform_llm_output(response_text=APPROVE, session_id="S1", platform="tui") == "X"


def test_transform_fails_open(home, monkeypatch):
    plugin = _plugin(monkeypatch, home)

    def explode(*a, **k):
        raise RuntimeError("bad")

    monkeypatch.setattr(plugin.core, "process_reply", explode)
    assert plugin.transform_llm_output(response_text=APPROVE, session_id="S1", platform="tui") is None


def test_imperative_after_a_comma_or_or_reaches_the_model(home):
    # A real reply that skipped the model: no "you", no question, verbs after ", " and "or ".
    add_session(home, "S1")
    llm = fake_llm({"steps": []})
    reply = ('The new connection bar is in iPhone build 530. To get it, tap the green "Update available" bar '
             'at the top of the app, or go to Settings → This phone → Install update.')
    out = run(home, reply, llm=llm)
    assert out["source"] != "skip" and len(llm.calls) == 1
    assert core._worth_asking("Shipped it. Logs are clean, and the release is green.") is False


# ---- terminal hand-offs never become For-you steps --------------------------------------------------------

HANDOFF_REPLY = ("The app on her desktop is quit and I couldn't reopen it.\n\n"
                 "If you'd rather I SSH in, add `~/.ssh/id_ed25519.pub` to her account's `~/.ssh/authorized_keys`.\n\n"
                 "Plug the USB drive into the box and tell me when it's in.")


def test_terminal_doable_step_is_dropped_physical_kept(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    llm = fake_llm({"steps": [
        {"text": "Add the ssh key to her authorized_keys", "kind": "do",
         "verbatim_span": "add `~/.ssh/id_ed25519.pub` to her account's `~/.ssh/authorized_keys`"},
        {"text": "Plug the USB drive into the box", "kind": "do",
         "verbatim_span": "Plug the USB drive into the box and tell me when it's in."}]})
    out = run(home, HANDOFF_REPLY, llm=llm, cards=board)
    assert [s["text"] for s in out["steps"]] == ["Plug the USB drive into the box"]
    assert out["dropped"] == ["Add the ssh key to her authorized_keys"]
    assert "authorized_keys" not in (board.rows()[0][1] + board.rows()[0][2])


def test_run_this_fence_step_is_dropped(home):
    add_session(home, "S1")
    reply = "Spotlight is the biggest cost.\n\nTo clear it, run this on the box:\n```\nsudo killall fseventsd\n```"
    llm = fake_llm({"steps": [{"text": "Run sudo killall fseventsd on the box", "kind": "do",
                               "verbatim_span": "To clear it, run this on the box:"}]})
    out = run(home, reply, llm=llm)
    assert out["steps"] == [] and out["dropped"]


def test_approval_to_run_a_command_is_kept(home):
    add_session(home, "S1")
    reply = "Sleep is on.\n\nWant me to run `sudo pmset -a sleep 0` on the box?"
    llm = fake_llm({"steps": [{"text": "Approve turning off sleep on the box", "kind": "approve",
                               "verbatim_span": "Want me to run `sudo pmset -a sleep 0` on the box?"}]})
    out = run(home, reply, llm=llm)
    assert [s["kind"] for s in out["steps"]] == ["approve"] and out["dropped"] == []


# Recommendation extraction must not invent a human decision.
def test_recommendation_cannot_manufacture_blocked_choice(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    span = ("**Recommended first fix: tab ownership + idle shutdown**, rather than blindly restoring "
            "throttling and breaking hidden automation. These prevention changes are not implemented yet; "
            "the immediate CPU-heavy browser workload is stopped.")
    reply = "Your browser is stopped.\n\n" + span
    llm = fake_llm({"steps": [{"text": "Choose the first fix to implement", "kind": "choose",
        "verbatim_span": span, "options": ["Tab ownership + idle shutdown", "Another option"]}]})
    out = run(home, reply, user_msg="kill it, and let's figure out how to keep this under control",
              llm=llm, cards=board)
    assert out["steps"] == []
    assert out["text"] is None
    assert ledger(home).open_steps("S1") == []
    assert board.rows() == []


def test_prefix_match_cannot_invent_consent(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    report = "Your browser is stopped and all abandoned session tabs have been cleaned up safely."
    out = run(home, report, cards=board, llm=fake_llm({"steps": [{
        "text": "Approve deleting all saved profiles", "kind": "approve",
        "verbatim_span": report + " Do you approve deleting all saved profiles?"}]}))
    assert out["steps"] == [] and board.rows() == []


@pytest.mark.parametrize("span,kind", [
    ("I recommend deleting the backup. Do you approve deleting it?", "approve"),
    ("I recommend the paid plan. Which plan do you want?", "choose"),
    ("Please sign in to grant access to the account.", "do"),
    ("Please approve the consent dialog on your device.", "do"),
    ("Which reviewer should I use?", "input"),
])
def test_recommendation_guard_preserves_explicit_human_gates(home, span, kind):
    add_session(home, "S1")
    board = FakeBoard(home)
    out = run(home, span, cards=board, llm=fake_llm({"steps": [{
        "text": "Respond to the explicit request", "kind": kind,
        "verbatim_span": span, "options": ["Free", "Paid"] if kind == "choose" else []}]}))
    assert len(out["steps"]) == 1
    assert board.rows()[0][3] == "blocked"


@pytest.mark.parametrize("reply,span", [
    ("Recommended first fix: tab ownership + idle shutdown. Your browser is stopped.",
     "tab ownership + idle shutdown"),
    ("Why this recommendation? Tab ownership prevents your abandoned tabs from consuming CPU.",
     "Why this recommendation? Tab ownership prevents your abandoned tabs from consuming CPU."),
    ("My recommendation for your app is to change the button label to `Please sign in`.",
     "My recommendation for your app is to change the button label to `Please sign in`."),
])
def test_recommendation_excerpts_and_labels_are_not_requests(home, reply, span):
    add_session(home, "S1")
    board = FakeBoard(home)
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Choose the first fix", "kind": "choose", "verbatim_span": span,
        "options": ["Tab ownership", "Another option"]}]}))
    assert out["steps"] == [] and board.rows() == []


@pytest.mark.parametrize("reply", [
    "My recommendation needs your approval before I delete the backup.",
    "I recommend deleting the old backup; before I proceed, approve the deletion.",
    "I recommend reconnecting the account. Open Settings and authorize access on your phone.",
])
def test_recommendation_keeps_indirect_consent_and_auth_requests(home, reply):
    add_session(home, "S1")
    board = FakeBoard(home)
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Respond to the request", "kind": "approve", "verbatim_span": reply}]}))
    assert len(out["steps"]) == 1 and board.rows()[0][3] == "blocked"


def test_full_span_search_skips_earlier_prefix_collision(home):
    add_session(home, "S1")
    prefix = "Before proceeding with deletion of the old backup, I need to verify the selected target. "
    first = prefix + "Verification is pending."
    exact = prefix + "Do you approve deleting it?"
    reply = first + "\n\n" + exact
    out = run(home, reply, llm=fake_llm({"steps": [{
        "text": "Approve deleting the backup", "kind": "approve", "verbatim_span": exact}]}))
    assert len(out["steps"]) == 1
    assert out["steps"][0]["paragraph"] == exact
    assert out["text"].startswith(first + "\n\n::user-step")


@pytest.mark.parametrize("question", ["Want me to delete it?", "May I delete it?"])
def test_recommendation_does_not_hide_consent_questions(home, question):
    add_session(home, "S1")
    board = FakeBoard(home)
    reply = "I recommend deleting the backup. " + question
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Approve deleting the backup", "kind": "approve", "verbatim_span": reply}]}))
    assert len(out["steps"]) == 1 and board.rows()[0][3] == "blocked"


def test_recommended_action_after_colon_is_not_user_instruction(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    reply = "Recommended first fix: open tabs only when needed and close them after automation. Your browser is stopped."
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Choose the first fix", "kind": "choose", "verbatim_span": reply,
        "options": ["Open tabs on demand", "Another option"]}]}))
    assert out["steps"] == [] and board.rows() == []


def test_recommended_imperative_excerpt_keeps_original_sentence_boundary(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    span = "open tabs only when needed and close them after automation"
    reply = "Recommended first fix: " + span + ". Your browser is stopped."
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Choose the first fix", "kind": "choose", "verbatim_span": span,
        "options": ["Open tabs on demand", "Another option"]}]}))
    assert out["steps"] == [] and board.rows() == []
    assert ledger(home).open_steps("S1") == []


@pytest.mark.parametrize("human_request,kind", [
    ("Is it OK for me to delete it?", "approve"),
    ("Do I have your permission to delete it?", "approve"),
    ("Would it be okay for me to delete it?", "approve"),
    ("Do you give me permission to proceed?", "approve"),
    ("Scan the QR code on your phone to sign in.", "do"),
])
@pytest.mark.parametrize("excerpt", [False, True])
def test_recommendation_preserves_permission_and_qr_gates(home, human_request, kind, excerpt):
    add_session(home, "S1")
    board = FakeBoard(home)
    reply = "I recommend the change. " + human_request
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Respond to the request", "kind": kind,
        "verbatim_span": human_request if excerpt else reply}]}))
    assert len(out["steps"]) == 1 and board.rows()[0][3] == "blocked"


@pytest.mark.parametrize("span,kind,expected", [
    ("open tabs only when needed", "choose", 0),
    ("Open Settings on your phone to authorize access.", "do", 1),
])
def test_request_must_overlap_cited_occurrence(home, span, kind, expected):
    add_session(home, "S1")
    board = FakeBoard(home)
    reply = "Recommended first fix: open tabs only when needed. Open Settings on your phone to authorize access."
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Respond to the request", "kind": kind, "verbatim_span": span,
        "options": ["Open tabs on demand", "Another option"] if kind == "choose" else []}]}))
    assert len(out["steps"]) == len(board.rows()) == expected


def test_descriptive_safety_question_is_not_permission(home):
    add_session(home, "S1")
    board = FakeBoard(home)
    reply = "My recommendation is to document whether it is safe. Is it OK to store plaintext passwords? No, it is not."
    out = run(home, reply, cards=board, llm=fake_llm({"steps": [{
        "text": "Approve deleting the backup", "kind": "approve", "verbatim_span": reply}]}))
    assert out["steps"] == [] and board.rows() == []


@pytest.mark.parametrize("quote", ["'", '"', "`"])
def test_recommendation_quoted_please_label_is_not_consent(home, quote):
    add_session(home, "S1")
    reply = "My recommendation for your app is to change the button label: " + quote + "Please sign in" + quote + "."
    out = run(home, reply, llm=fake_llm({"steps": [{"text": "Sign in", "kind": "do", "verbatim_span": reply}]}))
    assert out["steps"] == []
