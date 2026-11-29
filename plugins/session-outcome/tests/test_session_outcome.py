"""session-outcome tests: a fake hermes_state_outcome records calls; the real user-steps ledger under a temp home."""
import importlib.util
import json
import sqlite3
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("session_outcome_plugin_under_test", ROOT / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeCore(types.ModuleType):
    """Matches the contract signatures exactly; records every call."""

    def __init__(self):
        super().__init__("hermes_state_outcome")
        self.stored = {}
        self.declared, self.providers, self.judges, self.derived, self.derive_calls = [], {}, [], {}, []

    def declare_outcome(self, sid, outcome):
        if outcome.get("kind") not in ("done", "decision", "waiting", "running", "muted", "unresolved"):
            raise ValueError("bad kind")
        self.declared.append((sid, outcome))
        self.stored[sid] = self._canonical(outcome)

    CORE_WAIT_KINDS = ("card", "process", "cron", "time", "capacity", "subagent", "goal")

    def _canonical(self, outcome):
        """Mimics hermes_state_outcome: unknown wait kinds are rejected, only kind/id/label/state/eta survive."""
        if outcome["kind"] != "waiting":
            return dict(outcome)
        items = []
        for w in outcome["on"]:
            if w.get("kind") not in self.CORE_WAIT_KINDS:
                raise ValueError("a waiting outcome needs on[] items with a core kind")
            items.append({k: w[k] for k in ("kind", "id", "label", "state", "eta") if k in w})
        return {"kind": "waiting", "on": items}

    def derive_outcome(self, sid, *, db=None, ignore_live_turn=False, pending_reply=None):
        """Mimics core precedence: live turn, providers, then the judge (heuristic fallback) on the reply."""
        self.derive_calls.append({"sid": sid, "ignore_live_turn": ignore_live_turn, "pending_reply": pending_reply})
        if not ignore_live_turn:
            return {"kind": "running", "source": "derived"}
        if sid in self.derived:
            return self.derived[sid]
        for fn in self.providers.values():
            got = fn(sid)
            if got and got.get("decision_items"):
                return {"kind": "decision", "items": got["decision_items"]}
        text = pending_reply or ""
        verdict = self.judges[-1](sid, text) if self.judges else None
        if verdict is None:
            verdict = len(text) >= 40 and not text.rstrip().endswith("?")
        return {"kind": "done", "summary": text} if verdict else {"kind": "unresolved", "reason": "no_summary"}

    def refresh_outcome(self, sid, trigger):
        return self.derive_outcome(sid)

    def get_outcome(self, sid):
        return self.stored.get(sid)

    def register_outcome_provider(self, name, fn):
        self.providers[name] = fn

    def register_outcome_judge(self, fn):
        self.judges.append(fn)


class Ctx:
    def __init__(self):
        self.tools, self.hooks = {}, {}

    def register_tool(self, name, **kw):
        self.tools[name] = kw

    def register_hook(self, name, fn):
        self.hooks[name] = fn


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # The run's own session env (a kanban worker or one-shot run) must not leak into the surface tests.
    for k in ("HERMES_KANBAN_TASK", "HERMES_SESSION_OUTCOME_OFF", "HERMES_PLATFORM", "HERMES_SESSION_PLATFORM",
              "HERMES_SINGLE_QUERY_SESSION", "HERMES_SESSION_SOURCE_EXPLICIT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    db = sqlite3.connect(tmp_path / "state.db")
    db.execute("create table sessions (id text primary key, parent_session_id text, end_reason text, source text)")
    db.executemany("insert into sessions values (?,?,?,?)",
                   [("S1", None, None, "desktop"), ("T1", None, None, "tui"), ("C1", None, None, "cli"),
                    ("K1", None, None, "slack"), ("R1", None, None, "cron")])
    db.commit()
    db.close()
    return tmp_path


@pytest.fixture
def fake(monkeypatch):
    core = FakeCore()
    monkeypatch.setitem(sys.modules, "hermes_state_outcome", core)
    return core


@pytest.fixture
def plugin(home, fake):
    mod = _load()
    mod.PLUGINS = ROOT.parent  # Test this worktree's sibling producer, never the installed deployment.
    mod._llm = lambda system, user: "NO"
    mod._link_cards = lambda sid, cards: ([], [])  # the real kanban link runs in test_real_core.py
    mod.register(Ctx())
    fake.providers.clear()
    fake.judges.clear()
    fake.register_outcome_provider("user-steps", mod.provider)
    fake.register_outcome_judge(mod.judge)
    return mod


def call(plugin, args, sid="S1"):
    return json.loads(plugin.handle(args, session_id=sid))


# ---- tool kinds ---------------------------------------------------------------------------------------

def test_done_declares_summary(plugin, fake):
    out = call(plugin, {"kind": "done", "summary": "Shipped  v2; tests pass."})
    assert out["ok"] and out["declared"]
    assert fake.declared == [("S1", {"kind": "done", "summary": "Shipped v2; tests pass."})]


def test_done_passes_keep_crons_and_returns_released_jobs(plugin, fake, monkeypatch):
    receipts = [{"id": "watch", "name": "status-watch"}]
    def declare(sid, outcome):
        fake.declared.append((sid, outcome))
        return {**outcome, "released_crons": receipts}
    monkeypatch.setattr(fake, "declare_outcome", declare)
    out = call(plugin, {"kind": "done", "summary": "Installed.", "keep_crons": True})
    assert fake.declared[0][1]["keep_crons"] is True
    assert out["released_crons"] == receipts


def test_old_core_reports_unavailable_cron_release(plugin, fake):
    out = call(plugin, {"kind": "done", "summary": "Installed."})
    assert out["declared"]
    assert "does not support cron ownership release" in out["note"]


def test_done_without_summary_is_refused(plugin, fake):
    out = call(plugin, {"kind": "done", "summary": "  "})
    assert not out["ok"] and "summary" in out["error"] and fake.declared == []


def _fake_ksa(monkeypatch, rows=None, raises=False):
    if "hermes_cli" not in sys.modules:
        try:
            import hermes_cli  # noqa: F401
        except ImportError:
            pkg = types.ModuleType("hermes_cli")
            pkg.__path__ = []
            monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    mod = types.ModuleType("hermes_cli.kanban_session_activity")
    mod.ACTIVE_STATUSES = ("todo", "ready", "running", "scheduled", "review")
    seen = []

    def session_tasks(ids, statuses):
        seen.append((list(ids), statuses))
        if raises:
            raise OSError("board busy")
        return rows or []
    mod.session_tasks = session_tasks
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_session_activity", mod)
    monkeypatch.setattr(sys.modules["hermes_cli"], "kanban_session_activity", mod, raising=False)
    return seen


def test_done_refused_while_a_linked_card_is_open(plugin, fake, monkeypatch):
    # 20261119_073752_746173: done was declared while a parked staging-check card was still owed.
    seen = _fake_ksa(monkeypatch, [{"id": "t_watch1", "status": "scheduled"}])
    out = call(plugin, {"kind": "done", "summary": "GitHub setup finished."})
    assert not out["ok"] and "t_watch1" in out["error"] and '"wait"' in out["error"]
    assert fake.declared == []
    assert seen and seen[0][0] == ["S1"] and "scheduled" in seen[0][1]
    # The suggested wait is accepted.
    out = call(plugin, {"kind": "wait", "on": [{"kind": "card", "id": "t_watch1", "label": "staging checks"}]})
    assert out["ok"] and fake.declared[-1][1]["kind"] == "waiting"


def test_done_allowed_with_no_open_cards_or_unreadable_board(plugin, fake, monkeypatch):
    _fake_ksa(monkeypatch, [])
    assert call(plugin, {"kind": "done", "summary": "Shipped."})["ok"]
    _fake_ksa(monkeypatch, raises=True)
    assert call(plugin, {"kind": "done", "summary": "Shipped."})["ok"]


def test_wait_declares_named_items(plugin, fake):
    out = call(plugin, {"kind": "wait", "on": [{"kind": "card", "id": "t_abc12345", "label": "deploy", "eta": 1793300000},
                                              {"kind": "capacity", "id": "hub", "label": "hub slot"}]})
    assert out["ok"]
    sid, outcome = fake.declared[0]
    assert outcome == {"kind": "waiting", "on": [
        {"kind": "card", "id": "t_abc12345", "label": "deploy", "eta": 1793300000.0},
        {"kind": "capacity", "id": "hub", "label": "hub slot"}]}


def test_wait_rejects_unknown_kind(plugin, fake):
    out = call(plugin, {"kind": "wait", "on": [{"kind": "vibes", "id": "x"}]})
    assert not out["ok"] and fake.declared == []


def test_decide_writes_steps_with_options_then_declares(plugin, fake, home):
    choices = [{"label": "Ship now", "value": "now"}, {"label": "Wait for review", "value": "wait"}]
    out = call(plugin, {"kind": "decide", "items": [{"question": "Ship build 412 to prod?", "choices": choices,
                                                    "card_id": "t_00000001"}]})
    assert out["ok"] and out["declared"] and len(out["steps"]) == 1
    ledger = json.loads((home / "user-steps" / "S1.json").read_text())
    step = ledger["steps"][0]
    assert step["id"] == out["steps"][0] and step["status"] == "open" and step["session"] == "S1"
    assert step["kind"] == "choose" and step["options"] == ["Ship now", "Wait for review"]
    assert step["choices"] == choices
    sid, outcome = fake.declared[0]
    assert outcome == {"kind": "decision", "items": [{"id": step["id"], "question": "Ship build 412 to prod?",
                                                      "choices": choices, "state": "open", "card_id": "t_00000001"}]}


@pytest.mark.parametrize('flag', [True, False])
def test_decide_preserves_explicit_authorization_through_real_migration(plugin, fake, home, flag):
    choices = [{'label': 'Execute selected scope', 'value': 'go', 'authorizes': flag},
               {'label': 'Hold', 'value': 'hold', 'authorizes': True}]
    out = call(plugin, {'kind': 'decide', 'items': [{'question': 'Run the example migration now?',
                                                  'choices': choices}]})
    assert out['ok']
    us = plugin._user_steps()
    assert Path(us.__file__).resolve() == ROOT.parent / 'user-steps' / 'core.py'
    step = json.loads((home / 'user-steps' / 'S1.json').read_text())['steps'][0]
    assert step['choices'] == choices
    owner = {'gatewayId': 'test-gateway', 'profile': 'default', 'storedSessionId': 'S1'}
    store = us.ActionStore(home / 'probe-actions.sqlite3')
    req = store.migrate_step(owner, step)
    selected = next(c for c in req['choices'] if c['label'] == choices[0]['label'])
    op = store.decide(owner, dict(requestId=req['requestId'], expectedRevision=1,
                                choiceId=selected['id'], revisionText=selected['label'],
                                idempotencyKey='explicit'))['operation']
    assert op['intent']['executionAuthorized'] is flag
    assert not next(c for c in req['choices'] if c['label'] == 'Hold').get('authorizes')
    assert plugin.SCHEMA['parameters']['properties']['items']['items']['properties']['choices']['items'][
        'properties']['authorizes']['type'] == 'boolean'


@pytest.mark.parametrize('flag', ['yes', 1, None])
def test_decide_invalid_authorizes_writes_nothing(plugin, fake, home, flag):
    out = call(plugin, {'kind': 'decide', 'items': [{'question': 'Run the example?', 'choices': [
        {'label': 'Go', 'value': 'go', 'authorizes': flag}, {'label': 'Hold', 'value': 'hold'}]}]})
    assert not out['ok'] and 'boolean' in out['error']
    assert fake.declared == [] and not (home / 'user-steps' / 'S1.json').exists()


def test_decide_needs_two_choices_and_writes_nothing(plugin, fake, home):
    out = call(plugin, {"kind": "decide", "items": [{"question": "OK?", "choices": [{"label": "Yes", "value": "y"}]}]})
    assert not out["ok"] and "2 choices" in out["error"]
    assert fake.declared == [] and not (home / "user-steps" / "S1.json").exists()


def test_decide_validates_every_item_before_writing(plugin, fake, home):
    good = {"question": "A or B?", "choices": [{"label": "A", "value": "a"}, {"label": "B", "value": "b"}]}
    bad = {"question": "Only one?", "choices": [{"label": "Yes", "value": "y"}]}
    out = call(plugin, {"kind": "decide", "items": [good, bad]})
    assert not out["ok"] and "items[1]" in out["error"]
    assert fake.declared == [] and not (home / "user-steps" / "S1.json").exists()


def test_decide_failed_write_or_rejection_keeps_nothing(plugin, fake, home, monkeypatch):
    us = plugin._user_steps()
    keep = us.add_step("S1", "Pre-existing ask?", ["x", "y"])
    items = [{"question": f"Q{i}?", "choices": [{"label": "A", "value": "a"}, {"label": "B", "value": "b"}]}
             for i in range(3)]
    real_add, n = us.add_step, {"i": 0}

    def flaky(*a, **kw):
        n["i"] += 1
        if n["i"] == 2:
            raise OSError("disk full")
        return real_add(*a, **kw)
    monkeypatch.setattr(us, "add_step", flaky)
    out = call(plugin, {"kind": "decide", "items": items})
    assert not out["ok"] and "nothing written" in out["error"]
    assert [s["id"] for s in us.open_steps("S1")] == [keep["id"]] and fake.declared == []

    monkeypatch.setattr(us, "add_step", real_add)
    monkeypatch.setattr(fake, "declare_outcome", lambda sid, o: (_ for _ in ()).throw(ValueError("bad item")))
    out = call(plugin, {"kind": "decide", "items": items + [{"question": "Pre-existing ask?",
                                                              "choices": [{"label": "x", "value": "x"},
                                                                          {"label": "y", "value": "y"}]}]})
    assert not out["ok"] and "nothing kept" in out["error"]
    assert [s["id"] for s in us.open_steps("S1")] == [keep["id"]]  # the pre-existing step survives


def test_bad_kind_is_refused(plugin, fake):
    assert not call(plugin, {"kind": "maybe"})["ok"] and fake.declared == []


def test_core_rejection_is_reported(plugin, fake, monkeypatch):
    def reject(sid, outcome):
        raise ValueError("summary too long")
    monkeypatch.setattr(fake, "declare_outcome", reject)
    out = call(plugin, {"kind": "done", "summary": "x"})
    assert not out["ok"] and "summary too long" in out["error"]


# ---- provider -----------------------------------------------------------------------------------------

def test_provider_returns_open_steps(plugin, fake, monkeypatch):
    us = plugin._user_steps()
    monkeypatch.setattr(us, 'server_owner', lambda sid: dict(
        gatewayId='example-install', profile='default', storedSessionId=sid))
    prov = fake.providers["user-steps"]
    assert prov("S1") is None
    call(plugin, {"kind": "decide", "items": [{"question": "Which region?", "choices": [
        {"label": "us-east", "value": "use1"}, {"label": "eu-west", "value": "euw1"}]}]})
    got = prov("S1")
    assert got["waiting_on"] == []
    [item] = got["decision_items"]
    assert item["question"] == "Which region?" and item["state"] == "open" and item["id"].startswith("us_")
    us = plugin._user_steps()
    request = us.ActionStore(read_only=True).requests(us.server_owner('S1'))[0]
    assert item['choices'] == [{'label': c['label'], 'value': c['id']} for c in request['choices']]


# ---- judge --------------------------------------------------------------------------------------------

def test_judge_yes_no(plugin):
    plugin._llm = lambda s, u: "YES"
    assert plugin.judge("S1", "Deployed v2 and verified the health check.") is True
    plugin._llm = lambda s, u: "no."
    assert plugin.judge("S1", "Working on it, will report back.") is False


def test_judge_reads_only_the_last_line_after_its_reasoning(plugin):
    # The judge reasons first (a bare one-token answer called clear reports NO); only its last line is the verdict.
    plugin._llm = lambda s, u: "The user asked to post; yes, it reports the URL.\n\n**YES**"
    assert plugin.judge("S1", "I posted the reply: https://example.com/p/1") is True
    plugin._llm = lambda s, u: "Yes, it describes progress, but the deploy is still running.\nNO."
    assert plugin.judge("S1", "Deploy started; I'll report back.") is False
    plugin._llm = lambda s, u: "It reports the result.\nVerdict: YES"
    assert plugin.judge("S1", "Merged and deployed v3.") is True
    plugin._llm = lambda s, u: "YES, it reports the URL\nbut I am not sure"  # no verdict on the last line
    assert plugin.judge("S1", "Posted: https://example.com/p/2") is None
    assert "exactly YES or NO" in plugin.JUDGE_SYSTEM and "exactly TWO lines" in plugin.JUDGE_SYSTEM


def test_judge_sees_head_and_tail_of_a_long_reply(plugin):
    # A long report leads with its answer and ends with sources; a tail-only cut hid the answer and the judge
    # called a finished research report "not a summary".
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    head = "Yes, I found supporting results: six wins out of six reported comparisons. "
    tail = " Sources: [8] archived brief, [9] composite results."
    reply = head + ("x" * 30000) + tail
    assert plugin.judge("S1", reply) is True
    sent = seen[-1]
    assert sent.startswith("<message>\n" + head) and sent.endswith(tail + "\n</message>")
    assert "middle of the message omitted" in sent
    assert len(sent) <= plugin.JUDGE_INPUT_CHARS + 80
    short = "Deployed v3 and verified the health check passes."
    plugin.judge("S2", short)
    assert seen[-1] == f"<message>\n{short}\n</message>"


def _messages(home, rows):
    db = sqlite3.connect(home / "state.db")
    db.execute("create table messages (id integer primary key, session_id text, role text, content text, "
               "display_kind text)")
    db.executemany("insert into messages (session_id, role, content, display_kind) values (?,?,?,?)", rows)
    db.commit()
    db.close()


def test_judge_sees_the_users_latest_request(plugin, home):
    # Without the request the judge called a finished answer to "what should I ask to vet X?" (a list of
    # questions) "a question", and said NO. Synthetic user rows (kanban notices, auto-continue, this plugin's own
    # nudge) are not the request.
    _messages(home, [("S1", "user", "old ask", None),
                     ("S1", "user", "Kanban card t_0 finished", "kanban_notice"),
                     ("S1", "user", "what questions should i ask to vet an earthquake model", None),
                     ("S1", "assistant", "Ask about the ETAS baseline...", None),
                     ("S1", "user", "continue", "auto_continue"),
                     ("S1", "user", plugin.NUDGE, None)])
    seen = []
    plugin._llm = lambda s, u: seen.append((s, u)) or "YES"
    assert plugin.judge("S1", "1. What does ETAS score on the same test set?") is True
    system, sent = seen[-1]
    assert sent == ("<request>\nwhat questions should i ask to vet an earthquake model\n</request>\n\n"
                    "<message>\n1. What does ETAS score on the same test set?\n</message>")
    assert "<request>" in system and "<message>" in system


def test_judge_request_is_the_kanban_notice_that_started_the_turn(plugin, home):
    # A done notice woke a chat whose last typed message was an already-answered question from days before. Judged
    # against that question, the finished report got NO every time and the chat flipped to unresolved{no_summary}.
    _messages(home, [("S1", "user", "why does the worker need mac access?", None),
                     ("S1", "assistant", "It doesn't any more...", None),
                     ("S1", "user", "Kanban t_1 done: verified the reply drafts live", "kanban_notice"),
                     ("S1", "user", "continue", "auto_continue"),
                     ("S1", "user", plugin.NUDGE, None)])
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    assert plugin.judge("S1", "The final live check passed; nothing was sent.") is True
    assert seen[-1] == ("<request>\n" + plugin.NOTICE_PREFIX + "Kanban t_1 done: verified the reply drafts live\n"
                        "</request>\n\n<message>\nThe final live check passed; nothing was sent.\n</message>")
    assert "why does the worker" not in seen[-1]


@pytest.mark.parametrize("prefix", ["[False-stop recovery]", "[Session babysitter]"])
def test_judge_request_skips_recovery_reprompts(plugin, home, prefix):
    # The false-stop monitor wakes a stopped chat with a plain user row that only replays the event above it. Judged
    # against that re-prompt's rules, a finished report got NO 3/3 and the chat stayed unresolved{no_summary}.
    _messages(home, [("S1", "user", "old ask", None),
                     ("S1", "user", "Kanban t_1 blocked: close it as superseded?", "kanban_notice"),
                     ("S1", "user", prefix + " This chat stopped. Say so in one line.", None)])
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    assert plugin.judge("S1", "Archived it as superseded; nothing needs you.") is True
    assert seen[-1].startswith("<request>\n" + plugin.NOTICE_PREFIX + "Kanban t_1 blocked")
    assert prefix not in seen[-1]


@pytest.mark.parametrize("kind", ["process_complete", "async_delegation_complete"])
@pytest.mark.parametrize("notice", [
    "[IMPORTANT: Background process proc_example completed normally (exit code 0). Output: draft ready]",
    "[IMPORTANT: Background process proc_example failed (exit code 1). Output: failure]",
    "[ASYNC DELEGATION BATCH COMPLETE — example]\nDraft worker: done. Output: draft ready.",
])
def test_judge_process_completion_keeps_original_scope(plugin, home, notice, kind):
    request = "Create a reply draft only. Do not post; the user presses Post in the new card."
    _messages(home, [("S1", "user", request, None),
                     ("S1", "assistant", "The draft job is running.", None),
                     ("S1", "user", notice, kind)])
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    reply = "The reply draft is ready. Nothing has been posted."
    plugin.judge("S1", reply)
    assert seen == [f"<request>\n{request}\n</request>\n\n<message>\n{reply}\n</message>"]


@pytest.mark.parametrize("kind", ["process_complete", "async_delegation_complete"])
def test_judge_process_completion_without_request_is_not_user_intent(plugin, home, kind):
    _messages(home, [("S1", "user", "Output: arbitrary child text", kind)])
    assert plugin._last_request("S1") == ""


@pytest.mark.parametrize("reply", ["Shipped the layout change; all checks passed.",
                                   "Shipped.\n\nAll checks passed.", "Done  twice spaced."])
@pytest.mark.parametrize("multipart", [False, True])
@pytest.mark.parametrize("metadata", [{"outcome_informational": True, "stale": True},
                                      {"completion_note": True}, {}])
def test_judge_context_stops_at_the_persisted_reply(plugin, home, metadata, multipart, reply):
    stored = json.dumps([{"type": "text", "text": reply}]) if multipart else reply
    _messages(home, [("S1", "user", "Move the lane panel above the tabs.", None),
                     ("S1", "assistant", stored, None),
                     ("S1", "user", "Unrelated blocked card: choose a recovery.", "kanban_notice")])
    with sqlite3.connect(home / "state.db") as db:
        db.execute("alter table messages add column display_metadata text")
        db.execute("update messages set display_metadata=? where id=3", (json.dumps(metadata),))
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    assert plugin.judge("S1", reply) is True
    assert seen == [plugin._judge_input(reply, "Move the lane panel above the tabs.")]


@pytest.mark.parametrize("metadata", [{"outcome_informational": True}, {"completion_note": True}])
def test_pending_reply_skips_informational_notices_and_inactive_requests(plugin, home, metadata):
    _messages(home, [("S1", "user", "Draft only; do not post.", None),
                     ("S1", "user", "A completed background card.", "kanban_notice"),
                     ("S1", "user", "Post it now.", None)])
    with sqlite3.connect(home / "state.db") as db:
        db.execute("alter table messages add column display_metadata text")
        db.execute("alter table messages add column active integer default 1")
        db.execute("update messages set display_metadata=? where id=2", (json.dumps(metadata),))
        db.execute("update messages set active=0 where id=3")
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    reply = "The draft is ready; nothing was posted."
    assert plugin.judge("S1", reply) is True
    assert seen == [plugin._judge_input(reply, "Draft only; do not post.")]


def test_persisted_reply_context_follows_compression_lineage(plugin, home, monkeypatch):
    reply = "The layout is deployed and checked."
    _messages(home, [("S1", "user", "Move the panel.", None),
                     ("S1", "assistant", reply, None),
                     ("TIP", "user", "Later unrelated notice", "kanban_notice")])
    monkeypatch.setattr(plugin._user_steps(), "lineage", lambda sid: ["TIP", "S1"])
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    assert plugin.judge("TIP", reply, source="desktop") is True
    assert seen == [plugin._judge_input(reply, "Move the panel.")]


def test_pending_identical_reply_uses_current_request_not_old_reply(plugin, home):
    reply = "Done."
    _messages(home, [("S1", "user", "Old request", None),
                     ("S1", "assistant", reply, None),
                     ("S1", "user", "Current request", None)])
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    token = plugin._GATE_SCOPE.set({})
    try:
        assert plugin.judge("S1", reply) is True
    finally:
        plugin._GATE_SCOPE.reset(token)
    assert seen == [plugin._judge_input(reply, "Current request")]


def test_judge_request_is_capped_and_missing_rows_send_message_only(plugin, home):
    _messages(home, [("S1", "user", "x" * 9000, None)])
    seen = []
    plugin._llm = lambda s, u: seen.append(u) or "YES"
    plugin.judge("S1", "Done: shipped.")
    assert seen[-1].startswith("<request>\n" + "x" * plugin.REQUEST_CHARS + "\n</request>")
    plugin.judge("C1", "Done: shipped, cli.")  # no user rows for this chat
    assert seen[-1] == "<message>\nDone: shipped, cli.\n</message>"


def test_judge_skips_only_background_sources(plugin):
    """kanban-310ed068f0: an allow-list left new chat kinds (local, later gui/acp) unjudged, so core's heuristic
    showed them green. Only named background kinds skip the judge; any other kind, even an unknown one, is judged."""
    calls = []
    plugin._llm = lambda s, u: calls.append(u) or "YES"
    for src in ("cron", "kanban", "oneshot", "subagent", "tool"):
        assert plugin.judge("S1", f"Finished the {src} job.", source=src) is None
    assert calls == []
    assert plugin.judge("S1", "Deployed and verified.", source="tui") is True
    assert plugin.judge("C1", "Deployed and verified, cli row.") is True
    for src in ("gui", "acp", "slack", "never-seen-kind"):
        assert plugin.judge("S1", f"Finished the {src} work.", source=src) is True
    assert plugin.judge("K1", "Finished the slack job, row source.") is True  # no source kwarg: row says slack
    assert len(calls) == 7


def test_judge_timeout_returns_none(plugin, monkeypatch):
    monkeypatch.setattr(plugin, "JUDGE_BUDGET_S", 0.2)

    def slow(s, u):
        time.sleep(1.0)
        return "YES"
    plugin._llm = slow
    t0 = time.time()
    assert plugin.judge("S1", "Some reply text") is None
    assert time.time() - t0 < 0.9


def test_judge_failure_returns_none(plugin):
    def boom(s, u):
        raise RuntimeError("pool exhausted")
    plugin._llm = boom
    assert plugin.judge("S1", "Some reply text") is None
    plugin._llm = lambda s, u: "maybe"
    assert plugin.judge("S1", "Other reply text") is None


def test_judge_default_path_is_pool_judge_tier(plugin, monkeypatch):
    seen = {}

    class Pool:
        __file__ = str(ROOT.parent / "pool-llm" / "pool_llm.py")

        @staticmethod
        def complete(messages, **kw):
            seen.update(kw)
            return {"text": "YES"}
    monkeypatch.setattr(plugin, "_load_sibling", lambda key, rel: Pool)
    plugin._llm = plugin._pool_llm
    assert plugin.judge("S1", "Done: merged and deployed.") is True
    assert seen["tier"] == "standard"
    # Thinking off ("between_tools" is the standard tier's off switch), or a thinking block eats the budget.
    assert seen["thinking"] == {"type": "between_tools"}
    # Room for the reasoning sentences before the verdict line, or the YES/NO is cut off.
    assert seen["max_tokens"] >= 150


# ---- pre_final_gate -----------------------------------------------------------------------------------

def gate(plugin, reply="I looked into it.", msgs=None, attempt=0, sid="S1", platform="desktop"):
    return plugin.pre_final_gate(session_id=sid, platform=platform, final_response=reply,
                                 turn_messages=msgs or [], attempt=attempt, hold_budget=2)


def test_gate_asks_once_then_passes_second_miss(plugin):
    first = gate(plugin)
    assert first and first["hold"] and plugin.TAG in first["nudge"]
    msgs = [{"role": "user", "content": first["nudge"], "_pre_final_gate_synthetic": True}]
    assert gate(plugin, msgs=msgs, attempt=1) is None
    # the in-memory backup signal alone also stops a loop
    gate(plugin)
    assert gate(plugin, attempt=1) is None


def test_gate_passes_when_tool_was_called(plugin):
    msgs = [{"role": "assistant", "tool_calls": [{"function": {"name": "session_outcome", "arguments": "{}"}}]}]
    assert gate(plugin, msgs=msgs) is None


def test_call_flag_is_per_turn(plugin, fake):
    out = json.loads(plugin.handle({"kind": "done", "summary": "ok"}, session_id="S1", tool_call_id="call_A"))
    assert out["declared"]
    # same turn: the call's id is in the turn (here only as the tool result row, no tool name)
    assert gate(plugin, msgs=[{"role": "tool", "tool_call_id": "call_A", "content": "{}"}]) is None
    # next turn: that call does not carry over; the gate asks again
    nxt = gate(plugin, msgs=[{"role": "user", "content": "and now?"}])
    assert nxt and nxt["hold"]
    # same call id in another chat does not count either
    assert gate(plugin, sid="T1", platform="tui", msgs=[{"role": "tool", "tool_call_id": "call_A"}])["hold"]


def _notice_turn_after_declared_turn(plugin, earlier_rows):
    """Core's turn_messages() starts at the last TYPED user row, so a turn a kanban notice started also carries
    every earlier turn back to that message (hub 20261030_043755_29ecb6: rows 401771-401797, then notice 402180)."""
    return [
        {"role": "user", "content": "stop the restart messages"},
        *earlier_rows,
        {"role": "assistant", "content": "Both bots stopped sending restart messages."},
        {"role": "user", "content": "✔ Kanban t_x done — fixed", "display_kind": "kanban_notice"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_N", "function": {"name": "cross_task"}}]},
        {"role": "tool", "tool_call_id": "call_N", "tool_name": "cross_task", "content": "{}"},
    ]


def test_gate_ignores_an_earlier_turns_call_in_a_notice_started_turn(plugin):
    """The previous turn's session_outcome call must not count for the turn a notice started: that left the
    notice turn's reply undeclared and unasked, and the judge's NO made it unresolved{no_summary}."""
    msgs = _notice_turn_after_declared_turn(plugin, [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_D", "function": {"name": "session_outcome"}}]},
        {"role": "tool", "tool_call_id": "call_D", "tool_name": "session_outcome", "content": "{\"ok\": true}"},
    ])
    out = gate(plugin, reply="The crash is fixed; one related card is still open.", msgs=msgs)
    assert out and out["hold"] and plugin.TAG in out["nudge"]
    # a call made inside the notice turn still counts
    msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": "call_E",
                                                                       "function": {"name": "session_outcome"}}]})
    plugin._ASKED.clear()
    assert gate(plugin, reply="The crash is fixed.", msgs=msgs) is None


def test_gate_ignores_an_earlier_turns_call_id_in_a_notice_started_turn(plugin):
    out = json.loads(plugin.handle({"kind": "done", "summary": "ok"}, session_id="S1", tool_call_id="call_D"))
    assert out["declared"]
    msgs = _notice_turn_after_declared_turn(plugin, [{"role": "tool", "tool_call_id": "call_D", "content": "{}"}])
    assert gate(plugin, reply="The crash is fixed; one related card is still open.", msgs=msgs)["hold"]


def test_gate_ignores_an_earlier_turns_nudge_in_a_notice_started_turn(plugin):
    """An earlier turn's nudge is not 'asked this turn': the notice turn is still asked once."""
    msgs = _notice_turn_after_declared_turn(plugin, [{"role": "user", "content": plugin.NUDGE,
                                                      "_pre_final_gate_synthetic": True}])
    out = gate(plugin, reply="The crash is fixed; one related card is still open.", msgs=msgs)
    assert out and out["hold"]
    # the nudge inside this turn still stops a loop
    msgs.append({"role": "user", "content": out["nudge"], "_pre_final_gate_synthetic": True})
    assert gate(plugin, reply="The crash is fixed.", msgs=msgs, attempt=1) is None


def test_gate_passes_judged_summary(plugin, fake):
    plugin._llm = lambda s, u: "YES"
    assert gate(plugin, reply="Merged #12 and deployed; health check green.") is None
    assert fake.derive_calls[-1] == {"sid": "S1", "ignore_live_turn": True,
                                     "pending_reply": "Merged #12 and deployed; health check green."}


def test_gate_holds_when_judge_gives_up_and_only_heuristic_says_done(plugin, fake):
    """A judge that fails in the serving process left the heuristic's `done`; a later refresh whose judge worked
    said NO and the chat flipped to unresolved{no_summary} with nobody asked (hub 20261030_014232_cc881a). The
    gate asks for the call instead: the declared outcome wins over any later judge."""
    reply = "Rebased, fixed both failing tests and pushed; CI is green."
    plugin._llm = lambda s, u: (_ for _ in ()).throw(RuntimeError("No eligible fast routes"))
    first = gate(plugin, reply=reply)
    assert first and first["hold"] and plugin.TAG in first["nudge"]
    # never loops: the second miss passes
    assert gate(plugin, reply=reply, attempt=1) is None
    plugin._ASKED.clear()
    # an unclear answer (cached as None) also counts as giving up, on the first call and on a cache hit
    plugin._llm = lambda s, u: "maybe"
    assert gate(plugin, reply="Different finished report, all green.")["hold"]
    plugin._ASKED.clear()
    assert gate(plugin, reply="Different finished report, all green.")["hold"]
    plugin._ASKED.clear()
    # the heuristic's NO still holds as before
    assert gate(plugin, reply="Hmm?")["hold"]


def test_gate_judge_gets_longer_budget_and_timeout_holds(plugin, fake, monkeypatch):
    monkeypatch.setattr(plugin, "JUDGE_BUDGET_S", 0.1)
    monkeypatch.setattr(plugin, "GATE_JUDGE_BUDGET_S", 0.6)

    def slowish(s, u):
        time.sleep(0.3)
        return "YES"
    plugin._llm = slowish
    # 0.3 s: over the refresh budget, within the gate's: the gate gets a real verdict and passes
    assert gate(plugin, reply="Merged #12 and deployed; health check green.") is None
    plugin._JUDGED.clear()
    assert plugin.judge("S1", "Another finished report, deployed.") is None  # a refresh still uses 0.1 s

    def slow(s, u):
        time.sleep(1.0)
        return "YES"
    plugin._llm = slow
    out = gate(plugin, reply="A third finished report, all deployed.")
    assert out and out["hold"]


def test_judge_thread_sees_the_callers_context(plugin):
    # The profile secret scope is a ContextVar. The judge's budget thread started with an empty context, so in the
    # Desktop serve every gate judge died at 0.0 s with UnscopedSecretError (no ANTHROPIC_TOKEN in scope).
    from contextvars import ContextVar
    scope = ContextVar("test_secret_scope", default=None)
    token = scope.set({"ANTHROPIC_TOKEN": "x"})
    try:
        plugin._llm = lambda s, u: "YES" if scope.get() else (_ for _ in ()).throw(RuntimeError("unscoped"))
        assert plugin.judge("S1", "Merged #12 and deployed; health check green.") is True
    finally:
        scope.reset(token)


def test_gate_scope_does_not_leak_into_refresh(plugin, fake):
    plugin._llm = lambda s, u: (_ for _ in ()).throw(RuntimeError("down"))
    gate(plugin, reply="Rebased, fixed both failing tests and pushed; CI is green.")
    assert plugin._GATE_SCOPE.get() is None
    # a refresh outside the gate still falls back to the heuristic, unchanged
    assert fake.derive_outcome("S1", ignore_live_turn=True, pending_reply="Rebased and pushed both branches; CI is green now.")[
        "kind"] == "done"


def test_gate_does_not_hold_judged_done_or_outranking_kinds_after_give_up(plugin, fake):
    plugin._llm = lambda s, u: (_ for _ in ()).throw(RuntimeError("down"))
    fake.derived["S1"] = {"kind": "waiting", "on": [{"kind": "card", "id": "t_1"}]}
    assert gate(plugin) is None  # the judge is never reached, nothing gave up


def test_gate_bounds_slow_derivation_before_core_drops_callback(plugin, fake, monkeypatch):
    """A provider can stall before the judge; core must receive the nudge, not discard it at its timeout."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    scopes = []

    def stalled(sid, **kwargs):
        scopes.append(plugin._GATE_SCOPE.get())
        entered.set()
        try:
            assert release.wait(2)
            return {"kind": "unresolved", "reason": "no_summary"}
        finally:
            finished.set()

    monkeypatch.setattr(plugin, "GATE_DERIVE_BUDGET_S", 0.01, raising=False)
    monkeypatch.setattr(fake, "derive_outcome", stalled)
    # Model core's outer callback deadline without waiting thirty seconds.
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(gate, plugin)
        assert entered.wait(1)
        try:
            out = future.result(timeout=0.5)
            assert out and out["hold"] and plugin.TAG in out["nudge"]
            assert not fake.declared  # timeout is not authority to declare success or a wait
        finally:
            release.set()
            assert finished.wait(1)
    assert scopes[0]["skip_steps"] is True
    # Only the delivered nudge counts as the once-per-turn ask; late work cannot cause a second hold.
    assert gate(plugin, msgs=[{"role": "user", "content": out["nudge"]}], attempt=1) is None
    assert plugin._GATE_SCOPE.get() is None


def test_gate_card_read_failure_requests_declaration_before_recovery(plugin, fake):
    """Unknown cards can mask a negative judgment; recovery must not expose an undeclared reply."""
    reply = "Not fixed yet; another worker owns the repair."
    fake.derived["S1"] = {"kind": "unresolved", "reason": "card_read_failed"}
    held = gate(plugin, reply=reply)
    assert held and held["hold"] and plugin.TAG in held["nudge"]
    assert not fake.declared  # unknown sources authorize no done or invented wait
    fake.derived["S1"] = {"kind": "unresolved", "reason": "no_summary"}
    assert gate(plugin, reply=reply, msgs=[{"role": "user", "content": held["nudge"]}], attempt=1) is None
    assert plugin._GATE_SCOPE.get() is None


def test_gate_preserves_derivation_errors_fail_open(plugin, fake, monkeypatch):
    def failed(sid, **kwargs):
        raise TimeoutError("provider read failed")
    monkeypatch.setattr(fake, "derive_outcome", failed)
    assert gate(plugin) is None
    assert "S1" not in plugin._ASKED


def test_gate_derivation_inherits_caller_context(plugin, fake, monkeypatch):
    from contextvars import ContextVar
    scope = ContextVar("derive_secret_scope", default=None)
    seen = []
    def derive(sid, **kwargs):
        seen.append(scope.get())
        return {"kind": "waiting", "on": [{"kind": "card", "id": "t_example"}]}
    monkeypatch.setattr(fake, "derive_outcome", derive)
    token = scope.set("profile-bound")
    try:
        assert gate(plugin) is None
    finally:
        scope.reset(token)
    assert seen == ["profile-bound"]
    assert plugin._GATE_SCOPE.get() is None


def test_gate_fails_open_on_old_core_signature(plugin, fake, monkeypatch):
    monkeypatch.setattr(fake, "derive_outcome", lambda sid: {"kind": "unresolved", "reason": "no_summary"})
    assert gate(plugin) is None


def test_gate_passes_when_decision_or_wait_outranks(plugin, fake):
    fake.derived["S1"] = {"kind": "waiting", "on": [{"kind": "card", "id": "t_1"}]}
    assert gate(plugin) is None
    fake.derived["S1"] = {"kind": "decision", "items": [{"id": "card:t_2", "question": "Ship?", "card_id": "t_2"}]}
    assert gate(plugin) is None  # a card's own ask outlives the reply: it still outranks


def test_gate_open_user_step_does_not_vouch_for_the_reply(plugin, fake):
    # macbook 20261026_205117_f67f0d: two open steps made the gate's derive say "decision", so it passed a reply the
    # judge calls NO; user-steps' transform (after the gate) resolved both steps from that same reply ("answered in
    # chat", 1 s later) and the chat fell to unresolved{no_summary} with nobody asked to declare.
    call(plugin, {"kind": "decide", "items": [{"question": "A or B?", "choices": [
        {"label": "A", "value": "a"}, {"label": "B", "value": "b"}]}]})
    plugin._CALLED.clear()
    assert fake.derive_outcome("S1", ignore_live_turn=True)["kind"] == "decision"  # outside the gate it counts
    plugin._llm = lambda s, u: "NO"
    held = gate(plugin, "Routed it to the clips session; it's queued there.")
    assert held and held["hold"]
    plugin._llm = lambda s, u: "YES"
    assert gate(plugin, "Published the shadow result and closed the card; nothing needs you.") is None
    assert plugin.provider("S1")["decision_items"]  # the skip is scoped to the gate's derive only


# ---- interactive only -----------------------------------------------------------------------------------

def test_non_interactive_source_gets_no_tool(plugin, monkeypatch):
    assert plugin.check_fn() is True
    for env in ({"HERMES_SESSION_SOURCE": "cron"}, {"HERMES_SESSION_SOURCE": "", "HERMES_SESSION_PLATFORM": "slack"},
                {"HERMES_KANBAN_TASK": "t_1"}):
        with monkeypatch.context() as m:
            for k, v in env.items():
                m.setenv(k, v)
            assert plugin.check_fn() is False
    for src in ("tui", "cli"):
        monkeypatch.setenv("HERMES_SESSION_SOURCE", src)
        assert plugin.check_fn() is True


def test_gateway_local_turn_of_a_desktop_chat_gets_the_tool(plugin, monkeypatch):
    """A Desktop chat's turn admitted through the gateway's ``local`` platform (a cross-session send, a
    notice) binds HERMES_SESSION_PLATFORM=local and no HERMES_SESSION_SOURCE. The tool must follow the
    chat's stored source, like the gate does, or the gate asks for a call the chat cannot make."""
    monkeypatch.delenv("HERMES_SESSION_SOURCE", raising=False)
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "local")
    for sid, offered in (("S1", True), ("T1", True), ("C1", True), ("K1", False), ("R1", False)):
        monkeypatch.setenv("HERMES_SESSION_ID", sid)
        assert plugin.check_fn() is offered, sid
        assert plugin._interactive("local", sid) is offered, sid  # gate and tool agree
    monkeypatch.delenv("HERMES_SESSION_ID")
    assert plugin.check_fn() is False  # no session row: the bare surface still decides


def test_non_interactive_session_refused_and_not_gated(plugin, fake):
    for sid in ("K1", "R1"):
        out = call(plugin, {"kind": "done", "summary": "x"}, sid=sid)
        assert not out["ok"] and "only for" in out["error"]
        assert gate(plugin, sid=sid, platform="slack") is None
    assert fake.declared == []
    assert call(plugin, {"kind": "done", "summary": "x"}, sid="T1")["ok"]
    assert call(plugin, {"kind": "done", "summary": "x"}, sid="C1")["ok"]


def test_register_wires_tool_gate_provider_and_judge(plugin, fake):
    fake.providers.clear()
    fake.judges.clear()
    ctx = Ctx()
    plugin.register(ctx)
    assert ctx.tools["session_outcome"]["schema"]["name"] == "session_outcome"
    assert ctx.tools["session_outcome"]["check_fn"] is plugin.check_fn
    assert ctx.hooks["pre_final_gate"] is plugin.pre_final_gate
    assert plugin.pre_final_gate.needs_buffer is True
    assert set(fake.providers) == {"user-steps", "person-dependencies"} and fake.judges == [plugin.judge]


# ---- held draft: the reply after this gate's hold must still carry the answer ----------------------------------
# hub 20261028_071229_45f849 (10-31 18:26 PT): the gate held a full explanation for the missing call; the model made
# the call, took its held draft as delivered and sent "The explanation and recommendations are complete." The user
# saw only that line ("where is it? i dont see it").

RUNTIME_PREFIX = ("[runtime] Your draft above was NOT shown to the user. Your next reply replaces it: include its "
                  "full content; don't refer to it as 'above'.")
DRAFT = ("We tested three routing configurations against the replay set. " * 50).strip()  # ~3150 chars
STUB = "The explanation and recommendations are complete. I recorded the outcome for this chat; nothing else needs you."


def _held_turn(plugin, draft=DRAFT, called=True, core_prefix=True):
    first = gate(plugin, reply=draft)
    assert first and first["hold"], "the judge's NO on an undeclared reply holds it"
    nudge = f"{RUNTIME_PREFIX}\n\n{first['nudge']}" if core_prefix else first["nudge"]
    msgs = [{"role": "user", "content": "explain what we tested, what we learned, what we can conclude"},
            {"role": "assistant", "content": draft, "finish_reason": "pre_final_gate_hold",
             "_pre_final_gate_synthetic": True},
            {"role": "user", "content": nudge, "_pre_final_gate_synthetic": True}]
    if called:
        msgs += [{"role": "assistant", "content": "",
                  "tool_calls": [{"id": "call_O", "function": {"name": "session_outcome"}}]},
                 {"role": "tool", "tool_call_id": "call_O", "tool_name": "session_outcome", "content": "{\"ok\": true}"}]
    return msgs


def _restores(home):
    p = home / "logs" / "held-draft-restores.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def test_nudge_says_the_held_reply_was_not_shown(plugin):
    assert "has not seen it" in plugin.NUDGE and "same full reply" in plugin.NUDGE


def test_stub_after_own_hold_and_call_restores_the_held_draft(plugin, home):
    assert len(DRAFT) >= 3000 and len(STUB) < 0.4 * len(DRAFT)
    out = gate(plugin, reply=STUB, msgs=_held_turn(plugin), attempt=1)
    assert out == {"replace": DRAFT}
    rows = _restores(home)
    assert len(rows) == 1 and rows[0]["session_id"] == "S1"
    assert rows[0]["held_chars"] == len(DRAFT) and rows[0]["reply_chars"] == len(STUB)


def test_stub_after_own_hold_without_call_also_restores(plugin, home):
    """The second miss passes the call check, but the stub still must not replace the answer."""
    assert gate(plugin, reply=STUB, msgs=_held_turn(plugin, called=False), attempt=1) == {"replace": DRAFT}


def test_held_draft_found_without_core_prefix(plugin, home):
    """An older core that does not prefix the nudge: the plugin's own TAG still marks its hold."""
    assert gate(plugin, reply=STUB, msgs=_held_turn(plugin, core_prefix=False), attempt=1) == {"replace": DRAFT}


def test_full_reply_after_hold_passes_unchanged(plugin, home):
    again = DRAFT[:-200] + " In short: route B wins."
    assert gate(plugin, reply=again, msgs=_held_turn(plugin), attempt=1) is None
    assert _restores(home) == []


def test_short_held_draft_is_not_restored(plugin, home):
    short = "I checked the three configs; B was fastest and cheapest, so I switched the default to B."
    assert len(short) < 800
    assert gate(plugin, reply="Done.", msgs=_held_turn(plugin, draft=short), attempt=1) is None


def test_short_reply_with_no_hold_this_turn_passes(plugin, home):
    """No hold of ours in this turn (only an earlier turn's): a short reply is the model's own choice."""
    msgs = _notice_turn_after_declared_turn(plugin, [
        {"role": "assistant", "content": DRAFT, "_pre_final_gate_synthetic": True},
        {"role": "user", "content": plugin.NUDGE, "_pre_final_gate_synthetic": True},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_D", "function": {"name": "session_outcome"}}]},
    ])
    msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": "call_E",
                                                                       "function": {"name": "session_outcome"}}]})
    assert gate(plugin, reply="Noted.", msgs=msgs) is None


def test_another_gates_hold_is_not_restored(plugin, home):
    """Only this plugin's own hold: a draft another gate held (its nudge has no TAG) is that gate's business."""
    msgs = [{"role": "user", "content": "explain"},
            {"role": "assistant", "content": DRAFT, "_pre_final_gate_synthetic": True},
            {"role": "user", "content": f"{RUNTIME_PREFIX}\n\n[ask-gate] file the card first", "_pre_final_gate_synthetic": True},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "call_O", "function": {"name": "session_outcome"}}]}]
    assert gate(plugin, reply=STUB, msgs=msgs, attempt=1) is None


# ---- no core: everything is a no-op -------------------------------------------------------------------------

def test_no_core_is_a_noop(home, monkeypatch):
    monkeypatch.setitem(sys.modules, "hermes_state_outcome", None)  # import raises ImportError
    mod = _load()
    mod._llm = lambda s, u: "NO"
    ctx = Ctx()
    mod.register(ctx)  # loads without error
    assert "session_outcome" in ctx.tools
    assert mod.check_fn() is False  # tool not offered
    assert gate(mod) is None
    out = json.loads(mod.handle({"kind": "done", "summary": "x"}, session_id="S1"))
    assert out["ok"] and out["declared"] is False


# ---- go variants (agent-f0722b8b79) -------------------------------------------------------------------
# After David approved a repo transfer and named the renamed org, the agent filed a "which name?" tile whose choices
# were all "Go now" variants (plus Hold) and recommended the first in its own reply. Nothing ran for 2 hours. Two or
# more go choices mean the run is settled and only a detail is open: decide refuses that tile and writes nothing.
GO_TILE = {"question": "Which name should the transferred repo get?", "choices": [
    {"label": "Go now: example-org/example-repo", "value": "a"},
    {"label": "Go now: example-org/repo", "value": "b"},
    {"label": "Hold", "value": "hold"}]}


def test_decide_refuses_a_tile_of_go_variants_and_writes_nothing(plugin, fake, home, caplog):
    caplog.set_level("INFO", logger="session-outcome")
    out = call(plugin, {"kind": "decide", "items": [GO_TILE]})
    assert not out["ok"]
    assert "run is settled" in out["error"] and "why_not_default" in out["error"]
    assert "Go now: example-org/example-repo" in out["error"]
    assert fake.declared == [] and not (home / "user-steps" / "S1.json").exists()
    assert any("decide_go_variants" in r.getMessage() and "refused" in r.getMessage() for r in caplog.records)


def test_decide_go_variants_refusal_covers_every_item_before_writing(plugin, fake, home):
    fine = {"question": "Which region?", "choices": [{"label": "us-east-1", "value": "e"},
                                                      {"label": "eu-west-1", "value": "w"}]}
    out = call(plugin, {"kind": "decide", "items": [fine, GO_TILE]})
    assert not out["ok"] and "items[1]" in out["error"]
    assert fake.declared == [] and not (home / "user-steps" / "S1.json").exists()


def test_decide_go_variants_with_why_not_default_is_accepted_and_logged(plugin, fake, home, caplog):
    caplog.set_level("INFO", logger="session-outcome")
    item = {**GO_TILE, "why_not_default": "The second name moves billing to another person's account."}
    out = call(plugin, {"kind": "decide", "items": [item]})
    assert out["ok"] and out["declared"] and len(out["steps"]) == 1
    step = json.loads((home / "user-steps" / "S1.json").read_text())["steps"][0]
    assert step["options"] == [c["label"] for c in GO_TILE["choices"]]
    assert any("decide_go_variants" in r.getMessage() and "override" in r.getMessage() for r in caplog.records)
    props = plugin.SCHEMA["parameters"]["properties"]["items"]["items"]["properties"]
    assert props["why_not_default"]["type"] == "string"


@pytest.mark.parametrize("labels", [
    ["Approve: run it now", "Hold"],
    ["Go now", "Wait for review"],
    ["us-east-1", "eu-west-1"],
    ["Yes", "No"],
    ["Go now: example-org/example-repo", "Don't go: keep example-org/repo"],
])
def test_decide_with_at_most_one_go_choice_is_unchanged(plugin, fake, home, labels):
    choices = [{"label": l, "value": str(i)} for i, l in enumerate(labels)]
    out = call(plugin, {"kind": "decide", "items": [{"question": "Run the example transfer now?", "choices": choices}]})
    assert out["ok"] and out["declared"] and len(out["steps"]) == 1


def test_decide_blank_why_not_default_does_not_override(plugin, fake, home):
    out = call(plugin, {"kind": "decide", "items": [{**GO_TILE, "why_not_default": "   "}]})
    assert not out["ok"] and "run is settled" in out["error"]


# ---- external person vs passive watch ----------------------------------------------------------------------

PERSON = {"kind": "person", "contact": "Slack @ExampleOperator", "channel": "slack", "thread": "https://example.com/C0EXAMPLE/1700000000.000100",
          "request_id": "request-staging-key", "response": "confirm the staging key is rotated", "next_step": "run the staging checks once she answers"}


def test_passive_watch_still_lets_done_show_done_with_watch(plugin, fake, monkeypatch):
    # core's session_tasks leaves a watch=true park out; a passive green-eye check never blocks done.
    _fake_ksa(monkeypatch, [])
    out = call(plugin, {"kind": "done", "summary": "Merged; staging check parked as a watch."})
    assert out["ok"] and fake.declared[-1][1]["kind"] == "done"


def test_requested_slack_reply_is_a_visible_waiting_outcome(plugin, fake):
    out = call(plugin, {"kind": "wait", "on": [PERSON]})
    assert out["ok"] and out["declared"]
    item = fake.stored["S1"]["on"][0]
    assert fake.stored["S1"]["kind"] == "waiting" and item["state"] == "waiting"
    assert item["id"] == plugin.person_wait_id(PERSON['channel'], PERSON['contact'], PERSON['thread'], PERSON['request_id'])
    for needle in ("Slack @ExampleOperator", "slack", "C0EXAMPLE/1700000000.000100", "confirm the staging key is rotated",
                   "run the staging checks once she answers"):
        assert needle in item["label"]


def test_person_wait_needs_structured_fields(plugin, fake):
    for missing in ("contact", "channel", "response", "next_step"):
        bad = {k: v for k, v in PERSON.items() if k != missing}
        out = call(plugin, {"kind": "wait", "on": [bad]})
        assert not out["ok"] and missing in out["error"]
    assert fake.declared == []


def test_done_refused_while_person_reply_is_outstanding_even_with_a_watch(plugin, fake, monkeypatch):
    call(plugin, {"kind": "wait", "on": [PERSON]})
    _fake_ksa(monkeypatch, [])  # the parked staging task is a watch: invisible to session_tasks
    out = call(plugin, {"kind": "done", "summary": "Staging check parked."})
    assert not out["ok"] and "named person" in out["error"] and "Slack @ExampleOperator" in out["error"]
    assert fake.stored["S1"]["kind"] == "waiting"  # still shown waiting


def test_response_moves_to_verification_and_stays_visible(plugin, fake):
    call(plugin, {"kind": "wait", "on": [PERSON]})
    out = call(plugin, {"kind": "wait", "on": [{**PERSON, "state": "verifying"}]})
    assert not out["ok"] and "evidence" in out["error"]
    out = call(plugin, {"kind": "wait", "on": [{**PERSON, "state": "verifying", "evidence": "her reply in the thread"}]})
    assert out["ok"]
    item = fake.stored["S1"]["on"][0]
    assert item["state"] == "verifying" and item["label"].startswith("Verifying Slack @ExampleOperator")
    # verification is not completion
    assert not call(plugin, {"kind": "done", "summary": "ok"})["ok"]


def test_completion_after_verification_is_done(plugin, fake, monkeypatch):
    _fake_ksa(monkeypatch, [])
    call(plugin, {"kind": "wait", "on": [{**PERSON, "state": "verifying", "evidence": "her reply in the thread"}]})
    wid = fake.stored["S1"]["on"][0]["id"]
    out = call(plugin, {"kind": "done", "summary": "Staging verified after her reply.",
                        "closes_person_waits": [{"id": wid, "evidence": "staging checks green", "verified": True}]})
    assert out["ok"], out
    assert fake.declared[-1][1] == {"kind": "done", "summary": "Staging verified after her reply."}
    assert fake.stored["S1"]["kind"] == "done"


def test_cannot_close_a_person_wait_that_never_got_a_reply(plugin, fake):
    call(plugin, {"kind": "wait", "on": [PERSON]})
    wid = fake.stored["S1"]["on"][0]["id"]
    out = call(plugin, {"kind": "done", "summary": "x", "closes_person_waits": [{"id": wid, "evidence": "e"}]})
    assert not out["ok"] and "no reply yet" in out["error"]
    out = call(plugin, {"kind": "done", "summary": "Dropped by the user.",
                        "closes_person_waits": [{"id": wid, "evidence": "user said drop it", "cancelled": True}]})
    assert out["ok"]


def test_person_wait_is_unaffected_for_other_wait_kinds(plugin, fake):
    assert call(plugin, {"kind": "wait", "on": [{"kind": "card", "id": "t_1"}]})["ok"]
    assert call(plugin, {"kind": "done", "summary": "ok after card wait"})["ok"]


def test_person_schema_accepts_payload_without_core_id(plugin):
    import jsonschema
    payload = {'kind': 'wait', 'on': [PERSON]}
    jsonschema.validate(payload, plugin.SCHEMA['parameters'])
    assert call(plugin, payload)['ok']


def test_two_requests_same_thread_survive_competing_declarations_and_reload(plugin, fake):
    second = {**PERSON, 'request_id': 'request-deploy', 'response': 'deploy the example build'}
    assert call(plugin, {'kind': 'wait', 'on': [PERSON, second]})['ok']
    original = plugin._people().read('S1')
    assert len({r['id'] for r in original}) == 2
    assert call(plugin, {'kind': 'wait', 'on': [{'kind': 'time', 'id': 'tomorrow'}]})['ok']
    assert call(plugin, {'kind': 'decide', 'items': [{'question': 'Which color?', 'choices': [
        {'label': 'Blue', 'value': 'blue'}, {'label': 'Red', 'value': 'red'}]}]})['ok']
    reloaded = _load()
    assert {r['id'] for r in reloaded._open_person_waits('S1')} == {r['id'] for r in original}
    assert not call(plugin, {'kind': 'done', 'summary': 'watching'})['ok']
    assert len(plugin.person_provider('S1')['waiting_on']) == 2


def test_person_scope_immutable_and_full_receipts_kept(plugin, fake, monkeypatch):
    _fake_ksa(monkeypatch, [])
    person = {**PERSON, 'response': 'x' * 2000}
    assert call(plugin, {'kind': 'wait', 'on': [person]})['ok']
    record = plugin._people().read('S1')[0]
    assert record['response'] == person['response']
    assert not call(plugin, {'kind': 'wait', 'on': [{**person, 'response': 'different scope'}]})['ok']
    assert call(plugin, {'kind': 'wait', 'on': [{**person, 'state': 'verifying', 'evidence': 'https://example.com/reply'}]})['ok']
    close = {'id': record['id'], 'evidence': 'https://example.com/test/green'}
    assert not call(plugin, {'kind': 'done', 'summary': 'not verified', 'closes_person_waits': [close]})['ok']
    assert call(plugin, {'kind': 'done', 'summary': 'verified', 'closes_person_waits': [{**close, 'verified': True}]})['ok']
    closed = plugin._people().read('S1')[0]
    assert closed['state'] == 'closed'
    assert closed['reply_receipt']['ref'] == 'https://example.com/reply'
    assert closed['closure_receipt']['ref'] == close['evidence']
    assert not plugin.person_provider('S1')['waiting_on']
    assert not call(plugin, {'kind': 'done', 'summary': 'again', 'closes_person_waits': [{**close, 'verified': True}]})['ok']


def test_person_read_failure_does_not_allow_done(plugin, monkeypatch):
    call(plugin, {'kind': 'wait', 'on': [PERSON]})
    plugin._people().path('S1').write_text('{broken')
    assert not call(plugin, {'kind': 'done', 'summary': 'cannot know'})['ok']
    assert plugin.person_provider('S1')['waiting_on'][0]['id'] == 'person:ledger-unreadable'
