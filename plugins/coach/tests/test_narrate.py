"""Runtime-shaped questions and public-text-only silent step accounting."""
from test_answer_first import chat, _turn, _call, _rows
import pytest

QUESTION = "Why aren't cards getting scheduled? We have plenty of spots and plenty of cards waiting for those slots"
RUNTIME_QUESTION = (QUESTION + "\n\n[Image attached at: /example/image.png]\n[screenshot]\n"
                    "<memory-context>" + "recalled data " * 120 + "</memory-context>")


def test_runtime_question_then_reasoning_only_steps(chat, monkeypatch):
    store, hooks, clock = chat
    monkeypatch.setenv("COACH_NARRATE", "1")
    _turn(hooks, RUNTIME_QUESTION)
    for i in range(4):
        hooks["on_stream_delta"](session_id="s1", delta="Internal reasoning", kind="reasoning")
        hooks["on_interim_message"](session_id="s1", text="<think>reasoning only</think>")
        assert _call(hooks) is None
    assert "narrate" in _call(hooks)["message"]
    # The refused call did not use answer_first's six-call budget.
    assert _call(hooks) is None
    assert _call(hooks) is None
    assert "answer_first" in _call(hooks)["message"]
    assert _call(hooks) is None
    blocks = [(r["rule"], r["calls"]) for r in _rows(store) if r.get("event") == "agent_block"]
    assert blocks == [("narrate", 4), ("answer_first", 6)]


@pytest.mark.parametrize("hook,kwargs", [
    ("on_interim_message", {"text": "Checking the queue to identify the scheduling gate."}),
    ("on_stream_delta", {"delta": "Checking the queue to identify the scheduling gate.", "kind": "text"}),
])
def test_visible_line_resets_streak(chat, monkeypatch, hook, kwargs):
    _, hooks, _ = chat
    monkeypatch.setenv("COACH_NARRATE", "1")
    _turn(hooks, "Investigate the queue")
    for _ in range(4):
        assert _call(hooks) is None
    hooks[hook](session_id="s1", **kwargs)
    for _ in range(4):
        assert _call(hooks) is None
    assert "narrate" in _call(hooks)["message"]
    for _ in range(12):
        assert _call(hooks) is None  # bounded reminder, never a retry loop


@pytest.mark.parametrize("platform,parent,env", [
    ("cron", "", None), ("kanban", "", None), ("desktop", "parent", None),
    ("desktop", "", "HERMES_KANBAN_WORKER_TASK"), ("desktop", "", "HERMES_KANBAN_TASK"),
])
def test_narrate_exemptions(chat, monkeypatch, platform, parent, env):
    _, hooks, _ = chat
    monkeypatch.setenv("COACH_NARRATE", "1")
    if env:
        monkeypatch.setenv(env, "task")
    _turn(hooks, "Investigate the queue", platform=platform, parent=parent)
    for _ in range(10):
        assert _call(hooks) is None


def test_narrate_disabled_and_turn_reset(chat, monkeypatch):
    _, hooks, _ = chat
    monkeypatch.setenv("COACH_NARRATE", "0")
    _turn(hooks, "Investigate the queue")
    for _ in range(8):
        assert _call(hooks) is None
    monkeypatch.setenv("COACH_NARRATE", "1")
    _turn(hooks, "Investigate again")
    for _ in range(4):
        assert _call(hooks) is None
    assert "narrate" in _call(hooks)["message"]
    _turn(hooks, "Next turn")
    assert _call(hooks) is None


def test_narrate_counter_without_core(monkeypatch):
    from test_answer_first import _load
    m = _load("narrate")
    for key in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("COACH_NARRATE", "1")
    turns = {"s": {}}
    events = []
    m.arm(turns, "s", True)
    for _ in range(4):
        assert m.check(turns, "s", "terminal", {}, events.append) is None
    assert m.check(turns, "s", "terminal", {}, events.append) == m.MESSAGE
    assert events[0]["calls"] == 4
    assert m.check(turns, "s", "terminal", {}, events.append) is None
    assert not m.note_text(turns, "s", "<think>hidden</think>")
    assert not m.note_text(turns, "s", "<memory-context>hidden</memory-context>")
    assert m.note_text(turns, "s", "Checking queue gates to explain the wait.")
    assert turns["s"]["narrate_calls"] == 0
    m.arm(turns, "s", True)
    for _ in range(8):
        assert m.check(turns, "s", "terminal", {}, events.append,
                       off=lambda *a, **kw: True) is None
    m.arm(turns, "s", False)
    for _ in range(8):
        assert m.check(turns, "s", "terminal", {}, events.append) is None


def test_recalled_actions_do_not_change_question_classification():
    from test_answer_first import _load
    af = _load("answer_first")
    assert af.classify(RUNTIME_QUESTION) == "question"
    assert af.classify(QUESTION + "\n<memory-context>fix deploy restart</memory-context>") == "question"
    assert af.classify("why? " + "real user prose " * 100) is None
