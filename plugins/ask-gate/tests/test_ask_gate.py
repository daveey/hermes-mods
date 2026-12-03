import json
import time

import pytest

from conftest import FIX, HERE, llm_returning

GOOD = FIX["good"]


def tools_of(entry):
    return [{"tool": t["tool"], "args": t["args"], "result": t["result"], "t": 0} for t in entry["tools"]]


def seed_log(gate, sid, entry):
    gate.LOG.reset(sid)
    for t in entry["tools"]:
        gate.LOG.add(sid, t["tool"], t["args"], t["result"])


# ---- detector -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "I couldn't restart it here, so it needs a manual nudge on the Kanban board to verify and close.",
    "Decision for you:\n1. Approve that read-only lookup or give me the address.\n2. Should the project get a private repo?",
])
def test_week_1019_missed_handoff_shapes(gate, text):
    assert gate.core.find_asks(text)


def test_week_1019_decision_heading_keeps_both_steps(gate):
    asks = gate.core.find_asks("Decision for you:\n1. Approve the lookup.\n2. Pick a repository name.")
    assert len(asks) == 2


@pytest.mark.parametrize("text", [
    "None of them need you.", "None of the cards need you.",
    "The motor needs a manual restart.",
    "I will nudge the card on the board myself.",
])
def test_week_1019_non_handoffs(gate, text):
    assert gate.core.find_asks(text) == []


@pytest.mark.parametrize("text", [
    "None of the cards need you, but please approve the separate production restart.",
    "Please approve the restart; none of the tasks need you.",
    "None of them need you, and can you confirm the separate change?",
    "None of the tasks need you; please open the separate approval page.",
])
def test_week_1019_negative_status_preserves_independent_ask(gate, text):
    assert gate.core.find_asks(text) == [text]


@pytest.mark.parametrize("text", [
    "None of the cards need you, and I will continue the deployment.",
    "The work is proceeding; none of them need you.",
    "None of the tasks need you for this release.",
])
def test_week_1019_negative_status_with_narration(gate, text):
    assert gate.core.find_asks(text) == []


@pytest.mark.parametrize("key", ["I0", "I1_I2", "I3", "I4"])
def test_incident_replies_contain_asks(gate, key):
    assert gate.core.find_asks(FIX[key]["reply"]), key


@pytest.mark.parametrize("key", ["g2", "g3", "g4", "g5", "g6", "g7", "g9"])
def test_good_replies_have_no_asks(gate, key):
    assert gate.core.find_asks(GOOD[key]["reply"]) == []


@pytest.mark.parametrize("text", [
    "Still waiting on you: t_b0192d39.", "Needs you: sign in.", "That is your call.", "Want me to deploy it?",
    "If you'd like me to handle it, I'll cancel it.", "Can you approve the token?", "Cancelling it is up to you.",
    "Add the permission, then unblock the card."])
def test_detects_asks(gate, text):
    assert gate.core.find_asks(text)


@pytest.mark.parametrize("text", [
    "Nothing from this work is waiting on you.", "No action needed from you.", "The filter runs every 5 minutes.",
    "I stopped it and nothing else needs you.", "```\nWant me to run this?\n```", 'I never say "needs David" without checking.'])
def test_ignores_non_asks(gate, text):
    assert gate.core.find_asks(text) == []


def test_heading_absorbs_its_list(gate):
    asks = gate.core.find_asks("Done.\n\n**Needs you:**\n1. Revoke Foo's access.\n2. Cancel the plan.\n\nBye.")
    assert len(asks) == 1 and "Revoke Foo" in asks[0] and "Cancel the plan" in asks[0]


# ---- L2: the four incidents -----------------------------------------------------------------------------


def test_good_final_replies_pass_untouched(gate):
    for k, e in GOOD.items():
        gate.LLM = llm_returning([("ok", "")] * 5)
        assert gate.pre_final_gate(session_id="s1", platform="tui", final_response=e["reply"], attempt=0) is None, k


def test_ok_verdict_delivers_and_records_for_open_asks(gate):
    gate.LLM = llm_returning([("ok", "real decision")])
    r = gate.pre_final_gate(session_id="s1", platform="tui", final_response="Should I delete the 40 GB of backups?", attempt=0)
    assert r is None and gate.last_verdict("s1") == "ok"
    assert gate.ledger().open_asks("s1") == ["Should I delete the 40 GB of backups?"]


def test_garbage_model_output_fails_open(gate):
    gate.LLM = lambda s, u: "not json at all"
    assert gate.pre_final_gate(session_id="s1", platform="tui", final_response="Should I go ahead?", attempt=0) is None


@pytest.mark.parametrize("kw", [dict(platform="cron"), dict(platform="subagent")])
def test_non_chat_platforms_skipped(gate, kw):
    assert gate.pre_final_gate(session_id="s1", final_response="Should I go ahead?", attempt=0, **kw) is None


def test_worker_and_off_switch_skipped(gate, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_12345678")
    assert gate.pre_final_gate(session_id="s1", platform="tui", final_response="Should I go ahead?", attempt=0) is None
    monkeypatch.delenv("HERMES_KANBAN_TASK")
    monkeypatch.setenv("ASK_GATE_OFF", "1")
    assert gate.pre_final_gate(session_id="s1", platform="tui", final_response="Should I go ahead?", attempt=0) is None


# ---- L1 -------------------------------------------------------------------------------------------------
def test_l1_block_lists_cards_and_ledger(board, gate):
    board("t_b0192d39", "done", title="Remove Superhuman", completed=1_792_620_000.0)
    board("t_aaaaaaaa", "blocked", title="Other", created=1100.0)
    board("t_zzzzzzzz", "done", session="other-chat")
    gate.ledger().add("Superhuman", "already revoked", session="s1")
    out = gate.pre_llm_call(session_id="s1", user_message="hi", conversation_history=[], platform="tui")
    ctx = out["context"]
    assert "t_b0192d39 [done" in ctx and "t_aaaaaaaa [blocked" in ctx and "t_zzzzzzzz" not in ctx
    assert "Superhuman -> already revoked" in ctx


def test_l1_silent_when_nothing_to_say(gate):
    assert gate.pre_llm_call(session_id="s1", user_message="hi", conversation_history=[], platform="tui") is None


def test_l1_skips_workers(board, gate, monkeypatch):
    board("t_b0192d39", "done")
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_12345678")
    assert gate.pre_llm_call(session_id="s1", user_message="hi", platform="tui") is None


# ---- L4 -------------------------------------------------------------------------------------------------


def test_l4_strong_dismissal_recorded_even_if_model_down(gate):
    def down(s, u):
        raise RuntimeError("x")
    gate.LLM = down
    hist = [{"role": "assistant", "content": "Want me to rotate the key?"}]
    gate.pre_llm_call(session_id="s1", user_message="YOU JUST SAID IT WAS CANCELED, WHY DO YOU KEEP ASKING ME",
                      conversation_history=hist, platform="tui")
    assert gate.ledger().recent(60)


def test_l4_no_model_call_for_unrelated_message(gate):
    gate.ledger().set_open_asks("s1", ["Want me to rotate the key?"])
    # boom LLM would raise AssertionError if called
    gate.pre_llm_call(session_id="s1", user_message="build the release", conversation_history=[], platform="tui")
    assert gate.ledger().open_asks("s1")


def test_l4_ignores_kanban_completion_notices(gate):
    gate.ledger().set_open_asks("s1", ["Want me to rotate the key?"])
    gate.pre_llm_call(session_id="s1", user_message="✔ [default] @default Kanban t_1 done — fine, already handled",
                      conversation_history=[], platform="tui")
    assert gate.ledger().open_asks("s1")


# ---- L3 -------------------------------------------------------------------------------------------------
BLOCKED = {"title": "Remove Superhuman", "initial_status": "blocked", "assignee": "default",
           "body": "Needs David to revoke access."}


def test_l3_plain_card_not_about_david_untouched(gate):
    args = {"title": "Build the thing", "body": "Implement X and test it.", "assignee": "default"}
    assert gate.pre_tool_call(tool_name="kanban_create", args=args, session_id="s1") is None


def test_l3_open_asks_plugin_cards_exempt(gate):
    args = {**BLOCKED, "body": "Filed automatically by the `open-asks` plugin: Open question for David."}
    assert gate.pre_tool_call(tool_name="kanban_create", args=args, session_id="s1") is None


def test_l3_other_tools_ignored(gate):
    assert gate.pre_tool_call(tool_name="terminal", args={"command": "ls"}, session_id="s1") is None


def test_l3_judge_down_lets_a_verified_card_through(gate):
    gate.LOG.add("s1", "terminal", {"command": "kanban show t_1"}, "status blocked on credentials")
    def down(s, u):
        raise RuntimeError("x")
    gate.LLM = down
    args = {**BLOCKED, "body": "Needs David.\nChecked: terminal kanban show t_1 — status blocked on credentials"}
    assert gate.pre_tool_call(tool_name="kanban_create", args=args, session_id="s1") is None


# ---- workers ----------------------------------------------------------------------------------------------
@pytest.fixture
def worker(gate, monkeypatch):
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_12345678")
    return gate


def test_worker_verified_ask_survives(worker):
    worker.LOG.add("w1", "terminal", {"command": "stripe subscriptions list"}, "sub_123 active, renews 11-02")
    worker.LLM = llm_returning([("ok", "checked")])
    summ = "Subscription is active and renews Nov 2, so cancelling it is David's call.\nChecked: terminal stripe subscriptions list — sub_123 active"
    assert worker.pre_tool_call(tool_name="kanban_complete", args={"summary": summ}, session_id="w1") is None


def test_worker_handoff_without_leftovers_untouched(worker):
    assert worker.pre_tool_call(tool_name="kanban_complete", args={"summary": "All done, tests pass."}, session_id="w1") is None


# 10-30: a hub worker's handoff told David "Please run this from your side:" above an `ssh … hermes kanban unblock`
# loop. find_leftovers matched nothing (no "David", no "needs you"), so the handoff reached his chat as a bare
# shell-command ask: no FYI prefix, no judge.
@pytest.mark.parametrize("text", [
    "11 cards stuck by last night's outage are still in triage and need an unblock from your side.",
    "Please run this from your side:\n`ssh you@example.com 'for id in t_01a18b227fc5ada3; do hermes kanban unblock $id; done'`",
    "Run this in your terminal: `hermes kanban unblock t_01a18b227fc5ada3`.",
    "Please open the dashboard and approve the restart.",
])
def test_week_1026_handoff_hands_david_a_step(gate, text):
    assert gate.core.find_leftovers(text)


@pytest.mark.parametrize("text", [
    "Nothing is needed from your side.",
    "Nothing to do on your end.",
    "No action needed from your side; the drain finished on its own.",
    "I ran the unblock from the orchestrator chat, so nothing is waiting on you.",
    "The worker reran the suite on its side and it passed.",
])
def test_week_1026_handoff_non_leftovers(gate, text):
    assert gate.core.find_leftovers(text) == []


# ---- helpers ------------------------------------------------------------------------------------------------
def test_checked_matches_rules(gate):
    tools = [{"tool": "terminal", "args": "gh pr list --repo a/b", "result": "no open PRs", "t": 0},
             {"tool": "kanban_create", "args": "x", "result": "y", "t": 0}]
    m = gate.core.checked_matches
    assert m("terminal gh pr list — no open PRs", tools)
    assert m("`gh pr list --repo a/b` returned nothing", tools)
    assert not m("kanban_create made it", tools)
    assert not m("i looked at it", tools)


def test_capability_sheet_sources(tmp_path, gate):
    cfg = tmp_path / "ssh_config"
    cfg.write_text("Host mini-host\n  User x\nHost *\n  ForwardAgent no\nHost a b\n")
    assert gate.core.ssh_hosts(cfg) == ["mini-host", "a", "b"]


def test_capability_sheet_is_generated_from_runtime_sources():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("core_fresh", Path(__file__).resolve().parents[1] / "core.py")
    c = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(c)
    c.broker_scopes = lambda: ["cf-token-minter (auto)", "aws.write (approval)"]
    c.ssh_hosts = lambda *a: ["mini-host"]
    c.chrome_accounts = lambda: ["a@example.com"]
    c.vault_entries = lambda: []
    sheet = c.capability_sheet(force=True)
    assert "cf-token-minter (auto)" in sheet and "mini-host" in sheet and "a@example.com" in sheet
    assert "vault entries: none" in sheet


@pytest.mark.parametrize("text", ["It was waiting on you to sleep the Mac, and it already had.",
                                  "That card had been blocked on you until this morning."])
def test_retrospective_waiting_is_not_an_ask(gate, text):
    assert gate.core.find_asks(text) == []


def test_llm_already_done_needs_matching_action_not_any_done_card(gate, board):
    board("t_aaaaaaaa", "blocked")
    gate.LLM = llm_returning([("already_done", "it looks finished", "")])
    assert gate.pre_final_gate(session_id="s1", platform="tui",
                               final_response="Card t_aaaaaaaa is still blocked; want me to unblock it?", attempt=0) is None
    board("t_bbbbbbbb", "done", completed=5.0)
    gate.LLM = llm_returning([("already_done", "same card", "")])
    r = gate.pre_final_gate(session_id="s1", platform="tui",
                            final_response="Card t_bbbbbbbb finished earlier. Can you confirm the result?", attempt=0)
    # Completion does not establish that the separate confirmation action was performed.
    assert r is None


# ---- incident cards (verbatim kanban_create args from the transcript) and the deterministic ledger match ----
CARDS = json.loads((__import__("pathlib").Path(__file__).parent / "fixtures" / "incident_cards.json").read_text())


def test_I1_I2_cards_pass_the_checked_gate_only_with_real_evidence(gate):
    card = {**CARDS[0], "body": CARDS[0]["body"] + "\nChecked: browser_exec myaccount connections page — Superhuman not in the 18 connected apps"}
    gate.LOG.add("s1", "browser_exec", "open myaccount connections page", "18 apps with account access, no Superhuman")
    gate.LLM = llm_returning([("already_done", "not connected any more", "none")] * 6)
    r = gate.pre_tool_call(tool_name="kanban_create", args=card, session_id="s1")
    # evidence matched, so the refusal now comes from the judge reading the card, not from the missing line
    assert r is None or "refused after the judge" in r["message"]


def test_register_wires_all_hooks_and_declares_buffering(gate):
    calls = {}

    class Ctx:
        def register_hook(self, name, fn):
            calls[name] = fn
    gate.register(Ctx())
    assert set(calls) == {"pre_llm_call", "post_tool_call", "pre_tool_call", "pre_final_gate"}
    assert calls["pre_final_gate"].needs_buffer is True


# ---- week of 10-12 corrections: imperatives, user-named checklists, "I can't" claims, bot crons ----------------
WK = json.loads((__import__("pathlib").Path(__file__).parent / "fixtures" / "week_1012.json").read_text())


@pytest.mark.parametrize("key", sorted(WK))
def test_wk1012_every_reply_has_an_ask_with_the_named_sentence(gate, key):
    e = WK[key]
    asks = gate.core.find_asks(e["reply"])
    assert asks, key
    for needle in (e["find"], e.get("find2")):
        if needle:
            assert any(needle in a for a in asks), (key, needle, asks)


def test_wk1012_S2_checklist_steps_are_separate_asks(gate):
    asks = gate.core.find_asks(WK["S2_iphone8"]["reply"])
    step = [a for a in asks if "iPhone 8" in a]
    assert len(step) == 1 and "Not Now" in step[0] and "Install update" not in step[0]


@pytest.mark.parametrize("text", [
    "To confirm: in the Nest app, open Upstairs → History.", "In that case, check the Actions spending limit.",
    "Please check the Echo Dot.", "Open Settings, then tap Wi-Fi.", "Echo Dot pod: please check it.",
    "Sign in to Chrome, then click Allow.", "I can't change it myself.",
    "Limitation: only this Mac is covered.", "Reaching it would need a token the plugin doesn't have.",
    # bb-tuner Bot Chat 2026-10-13 (quoted back by David; his reply: "merge it yourself ... make yourself a skill")
    "Add the bb-tuner token to main's bypass list. I recommend this; it's a settings change only you can make.",
    "Only David has admin on that repo.",
    "Only you can fix it, at github.com/settings/billing."])
def test_new_ask_shapes(gate, text):
    assert gate.core.find_asks(text), text


@pytest.mark.parametrize("text", [
    "Open items: none.", "Checked: gh run list returned 3 runs.", "I'll check the logs and run the tests.",
    "Changes are pushed and the run passed.", "Run 4 of the suite passed.", "Nothing to check; it is done.",
    "I can't believe how clean that came out.", "I couldn't open the page, the host was down.", "Open the file you want.",
    "Only you can see private rooms.", "Only you have been using the new panel."])
def test_new_shapes_do_not_fire_on_narration(gate, text):
    assert gate.core.find_asks(text) == [], text


def test_imperatives_are_the_answer_when_the_user_asked_how(gate):
    text = "Open Settings, then tap Wi-Fi. Click Join."
    assert gate.core.find_asks(text)
    assert gate.core.find_asks(text, howto=True) == []
    assert gate.core.asked_how_to("how do I join the wifi?") and not gate.core.asked_how_to("fix the wifi")


def test_user_heading_items_are_each_an_ask(gate):
    asks = gate.core.find_asks("Done.\n\n**What I need from you:**\n- the Blue one\n- the red one\n\nBye.")
    assert asks == ["the Blue one", "the red one"]


def test_gate_howto_message_suppresses_imperative_only_replies(gate):
    gate.LOG.set_users("s1", ["how do I install it?"])
    assert gate.pre_final_gate(session_id="s1", platform="tui", final_response="Open Terminal and run the installer.") is None


# ---- bot crons --------------------------------------------------------------------------------------------
def _cron(gate, monkeypatch, profile, worker=False):
    monkeypatch.setenv("ASK_GATE_PROFILE", profile)
    monkeypatch.delenv("ASK_GATE_BOT_PROFILES", raising=False)
    if worker:
        monkeypatch.setenv("HERMES_KANBAN_TASK", "t_12345678")
    stub = llm_returning([("ok", "fine")] * 6)
    gate.LLM = stub
    return stub


def test_kanban_worker_cron_does_not_reach_the_judge(gate, monkeypatch):
    stub = _cron(gate, monkeypatch, "bb-tuner", worker=True)
    assert gate.pre_final_gate(session_id="c1", platform="cron", final_response=WK["S1_bbtuner_1020"]["reply"]) is None
    assert stub.seen == []


def test_cron_of_an_unlisted_profile_does_not_reach_the_judge(gate, monkeypatch):
    stub = _cron(gate, monkeypatch, "default")
    assert gate.pre_final_gate(session_id="c1", platform="cron", final_response=WK["S1_bbtuner_1020"]["reply"]) is None
    assert stub.seen == []


def test_bot_profiles_come_from_config_env_and_default(gate, monkeypatch):
    monkeypatch.delenv("ASK_GATE_BOT_PROFILES", raising=False)
    assert gate._bot_profiles() == ("bb-tuner", "coach")
    monkeypatch.setenv("ASK_GATE_BOT_PROFILES", "a, b")
    assert gate._bot_profiles() == ("a", "b")


def test_subagent_sessions_stay_skipped(gate, monkeypatch):
    stub = _cron(gate, monkeypatch, "default")
    gate.pre_llm_call(session_id="sub1", user_message="x", platform="tui", parent_session_id="s1")
    assert gate.pre_final_gate(session_id="sub1", platform="tui", final_response="Want me to deploy it?") is None
    assert stub.seen == []


def test_hook_opts_in_to_background_runs(gate):
    assert gate.pre_final_gate.include_background is True


def test_linked_cards_include_cards_subscribed_to_the_chat(tmp_path, gate):
    import sqlite3
    db = tmp_path / "k.db"
    c = sqlite3.connect(db)
    c.executescript("""create table tasks(id text, title text, status text, assignee text, created_at int, completed_at int, session_id text);
        create table kanban_notify_subs(task_id text, platform text, chat_id text);
        insert into tasks values('t_own','own','running','a',2,null,'chat');
        insert into tasks values('t_sub','sub','running','a',3,null,'other');
        insert into tasks values('t_no','no','running','a',4,null,'other');
        insert into kanban_notify_subs values('t_sub','tui','chat'),('t_own','tui','chat');""")
    c.commit(); c.close()
    core = gate.core
    ids = [x["id"] for x in core.linked_cards("chat", db_paths=[db])]
    assert ids == ["t_sub", "t_own"]


def test_touch_only_subscription_is_marked_notice_only(tmp_path, gate):
    """A comment on another chat's card (touch sub) lists it but says it is not counted in this chat's status, so a
    green sidebar with an open "linked" card is explained, not silent drift; a shepherd sub is tracked."""
    import json as _json
    import sqlite3
    db = tmp_path / "k.db"
    c = sqlite3.connect(db)
    c.executescript("""create table tasks(id text, title text, status text, assignee text, created_at int, completed_at int, session_id text);
        create table kanban_notify_subs(task_id text, platform text, chat_id text, delivery_metadata text);""")
    c.executemany("insert into tasks values(?,?,?,?,?,?,?)", [
        ("t_touch", "touch", "running", "a", 3, None, "other"), ("t_herd", "herd", "running", "a", 4, None, "other"),
        ("t_touchdone", "td", "done", "a", 2, 5, "other")])
    c.executemany("insert into kanban_notify_subs values(?,?,?,?)", [
        ("t_touch", "tui", "chat", _json.dumps({"reason": "touch"})),
        ("t_herd", "tui", "chat", _json.dumps({"reason": "touch"})),
        ("t_herd", "tui", "chat", _json.dumps({"reason": "shepherd"})),
        ("t_touchdone", "tui", "chat", _json.dumps({"reason": "touch"}))])
    c.commit(); c.close()
    cards = {x["id"]: x for x in gate.core.linked_cards("chat", db_paths=[db])}
    assert cards["t_touch"]["notice_only"] and not cards["t_herd"]["notice_only"]
    text = gate.core.render_cards(list(cards.values()), replica=lambda gw: [])
    lines = {l.split()[1]: l for l in text.splitlines()}
    assert "notices only" in lines["t_touch"]
    assert "notices only" not in lines["t_herd"] and "notices only" not in lines["t_touchdone"]

def test_card_ids_match_current_16_hex_ids():
    """Board ids are now t_ + 16 hex (t_01a18b22ba05938e); the 8-hex-only pattern found none of them, so the
    deterministic live-status check never saw a current card (found while fixing self-heal agent-31a66d274a)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ask_gate_core_ids", HERE / "core.py")
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    assert core.card_ids("see t_01a18b22ba05938e and t_b0192d39, not t_01a18b22ba05938e9") == [
        "t_01a18b22ba05938e", "t_b0192d39"]


# Card ids grew from 8 to 16 hex: "unblock t_<16 hex>" is the same hand-back as the legacy 8-hex form.
@pytest.mark.parametrize("card", ["t_01a19e2574fa8b00", "t_1234abcd"])
def test_unblock_named_card_is_an_ask_for_current_and_legacy_ids(gate, card):
    text = f"Once the build is green, unblock {card}."
    assert gate.core.find_asks(text) == [text]


def test_unblock_with_a_cut_short_id_is_not_the_card_form(gate):
    assert not gate.core._ASK.search("unblock t_01a19e2574fa")
