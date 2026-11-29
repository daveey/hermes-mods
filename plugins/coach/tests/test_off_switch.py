"""Per-rule off switch (off.py): COACH_OFF / plugins.entries.coach.settings.off names coach rules that never fire.

One test per path a rule fires through: agent hints (AgentCoach._fire), agent blocks (live_checkout, long_wait),
reply-check rules (reply_check.settings), Desktop panels (Store.gate), tips (gate + tip_candidates) and the
turn-start hints (stalled_goal, status_plain, status_fresh, relay_repeat, answer_first, compute_envelope, lessons).
Each proves a listed rule stays quiet while an unlisted one still fires, and that an empty list changes nothing.
"""
import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(f"coach_off_{name}", HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


plugin = _load("__init__")
core = plugin._load("core")
rules = plugin._load("agent_rules")
off = plugin._load("off")
reply_check = plugin._load("reply_check")


class Clock:
    def __init__(self):
        self.t = 1_794_460_000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.delenv("COACH_OFF", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(off, "_config_off", lambda: None)
    off.reset_cache()
    yield
    off.reset_cache()


def _rows(store):
    p = store.root / "log.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def _offs(store):
    return [r for r in _rows(store) if r.get("event") == "off"]


def test_config_backend_unavailable_keeps_hook_on_and_recovers(tmp_path, monkeypatch):
    import sys
    import types
    try:
        from hermes_cli.config_backend import ConfigBackendUnavailable
    except ImportError:
        pytest.skip("requires core config backend")
    real_reader = _load("off")._config_off
    monkeypatch.setattr(off, "_config_off", real_reader)
    fake = types.ModuleType("hermes_cli.config")
    def unavailable():
        raise ConfigBackendUnavailable("test backend unavailable")
    fake.load_config_readonly = unavailable
    fake.load_config = unavailable
    monkeypatch.setitem(sys.modules, "hermes_cli.config", fake)
    live = (tmp_path / "hermes-agent").resolve()
    live.mkdir()
    store, hooks = _hooks(tmp_path, live)
    assert store.gate("s1", "long_session", "k", 1) == (True, "ok")
    args = {"command": f"cd {live} && git commit -am x"}
    out = hooks["pre_tool_call"](tool_name="terminal", args=args, session_id="s1")
    assert out and out["action"] == "block"
    fake.load_config_readonly = lambda: {"plugins": {"entries": {"coach": {"settings": {"off": ["live_checkout"]}}}}}
    off.reset_cache()
    assert hooks["pre_tool_call"](tool_name="terminal", args=args, session_id="s2") is None
    assert [r["rule"] for r in _offs(store)] == ["live_checkout"]


def test_status_plain_live_hook_logs_suppression_per_session(tmp_path, monkeypatch):
    for name in ("COACH_LESSONS", "COACH_SELFHEAL", "COACH_RELAY_REPEAT", "COACH_STALLED_GOAL", "COACH_COMPUTE_ENVELOPE", "COACH_ANSWER_FIRST"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("COACH_STATUS_PLAIN", "1")
    monkeypatch.setenv("COACH_OFF", "status_plain")
    store, hooks = _hooks(tmp_path)
    for sid in ("s1", "s1", "s2"):
        hooks["pre_llm_call"](session_id=sid, user_message="what's the status?", platform="desktop")
    assert [(r["session_id"], r["rule"]) for r in _offs(store)] == [("s1", "status_plain"), ("s2", "status_plain")]


def test_reply_settings_logs_suppressed_rules_once(monkeypatch):
    monkeypatch.setenv("COACH_OFF", "handoff,confirm")
    seen = []
    for sid in ("s1", "s1", "s2"):
        cfg = reply_check.settings(sid=sid, log=seen.append)
        assert "handoff" not in cfg["rules"] and "confirm" not in cfg["rules"]
    assert sorted((r["session_id"], r["rule"]) for r in seen) == [("s1", "confirm"), ("s1", "handoff"), ("s2", "confirm"), ("s2", "handoff")]


@pytest.mark.parametrize("rule", ["answer_first", "stalled_goal", "relay_repeat", "status_fresh", "compute_envelope", "handoff"])
def test_hook_suppression_logs_each_session_once(rule, tmp_path, monkeypatch):
    for name in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_CRON_JOB_ID"):
        monkeypatch.delenv(name, raising=False)
    for name in ("COACH_LESSONS", "COACH_SELFHEAL", "COACH_FIXLOOP"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("COACH_OFF", rule)
    store, hooks = _hooks(tmp_path)
    for sid in ("s1", "s1", "s2"):
        hooks["pre_llm_call"](session_id=sid, user_message="what's the status?", platform="desktop")
        if rule == "compute_envelope":
            hooks["pre_final_gate:compute_envelope"](session_id=sid, platform="desktop", final_response="May I spend $10 on a GPU?")
        if rule == "handoff":
            hooks["pre_tool_call"](session_id=sid, tool_name="kanban_block", args={"reason": "Please approve"})
    assert [(r["session_id"], r["rule"]) for r in _offs(store)] == [("s1", rule), ("s2", rule)]


# ── off.py itself ──
def test_parse_and_sources(monkeypatch):
    assert off.parse(None) == frozenset()
    assert off.parse("none") == frozenset() and off.parse("") == frozenset() and off.parse("off") == frozenset()
    assert off.parse(" poll_loop, no_checkpoint ,") == {"poll_loop", "no_checkpoint"}
    assert off.parse(["tips", " poll_loop "]) == {"tips", "poll_loop"}
    # config list is read when the env is unset; the env wins when set (even to "none")
    monkeypatch.setattr(off, "_config_off", lambda: ["poll_loop"])
    off.reset_cache()
    assert off.rules() == {"poll_loop"}
    monkeypatch.setenv("COACH_OFF", "none")
    assert off.rules() == frozenset()
    monkeypatch.setenv("COACH_OFF", "confirm")
    assert off.rules() == {"confirm"}


def test_off_event_logged_once_per_session_and_rule(monkeypatch):
    monkeypatch.setenv("COACH_OFF", "poll_loop")
    seen = []
    assert off.is_off("poll_loop", sid="s1", log=seen.append)
    assert off.is_off("poll_loop", sid="s1", log=seen.append)
    assert off.is_off("poll_loop", sid="s2", log=seen.append)
    assert not off.is_off("no_checkpoint", sid="s1", log=seen.append)
    assert seen == [{"event": "off", "rule": "poll_loop", "session_id": "s1"},
                    {"event": "off", "rule": "poll_loop", "session_id": "s2"}]


# ── agent hints (AgentCoach._fire) ──
def _coach(tmp_path):
    return rules.AgentCoach(None, signals=core.Store(tmp_path / "coach"), clock=Clock())


def _poll_then_forty(c, sid="s1"):
    c.turn_start(sid)
    c.observe(sid, "terminal", {"command": "while ! curl -s localhost:8080; do sleep 5; done"},
              json.dumps({"output": "fine", "exit_code": 0}))
    poll = c.take(sid)
    for i in range(40):
        c.observe(sid, "read_file", {"path": f"/x/{i}"}, "{}")
    return poll, c.take(sid)


def test_hint_listed_rule_is_quiet_unlisted_still_fires(tmp_path, monkeypatch):
    monkeypatch.setenv("COACH_OFF", "poll_loop")
    c = _coach(tmp_path)
    poll, cp = _poll_then_forty(c)
    assert poll is None
    assert cp and "40 tool calls" in cp
    assert [r["rule"] for r in _offs(c.signals)] == ["poll_loop"]
    assert not [r for r in _rows(c.signals) if r.get("event") == "agent_hint" and r.get("rule") == "poll_loop"]


def test_hint_empty_list_changes_nothing(tmp_path):
    c = _coach(tmp_path)
    poll, cp = _poll_then_forty(c)
    assert poll and "background=true" in poll
    assert cp and "40 tool calls" in cp
    assert not _offs(c.signals)


def test_hint_off_from_config_list(tmp_path, monkeypatch):
    monkeypatch.setattr(off, "_config_off", lambda: ["no_checkpoint"])
    off.reset_cache()
    c = _coach(tmp_path)
    poll, cp = _poll_then_forty(c)
    assert poll and cp is None


# ── agent blocks (pre_tool_call): live_checkout and long_wait ──
def _hooks(tmp_path, checkout=None):
    store = core.Store(root=tmp_path / "coach")
    _, hooks = plugin.build(store=store, checkout=checkout)
    return store, hooks


def test_block_live_checkout_off(tmp_path, monkeypatch):
    live = (tmp_path / "hermes-agent")
    live.mkdir()
    live = live.resolve()
    args = {"command": f"cd {live} && git commit -am x"}
    _, hooks = _hooks(tmp_path, live)
    out = hooks["pre_tool_call"](tool_name="terminal", args=dict(args), session_id="s1")
    assert out and out["action"] == "block"
    monkeypatch.setenv("COACH_OFF", "live_checkout")
    store, hooks = _hooks(tmp_path / "b", live)
    assert hooks["pre_tool_call"](tool_name="terminal", args=dict(args), session_id="s1") is None
    assert [r["rule"] for r in _offs(store)] == ["live_checkout"]


def _live_chat_sleep_block(tmp_path, monkeypatch, sub):
    for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_CRON_JOB_ID"):
        monkeypatch.delenv(k, raising=False)
    long_wait = plugin._load("long_wait")
    clock = Clock()
    monkeypatch.setattr(long_wait, "now", clock, raising=False)
    store, hooks = _hooks(tmp_path / sub)
    hooks["pre_llm_call"](session_id="s1", user_message="fix the hub paths issue RIGHT NOW", platform="desktop",
                          parent_session_id="")
    hooks["on_interim_message"](session_id="s1", text="Now the replay, then I ship it.")
    clock.t += 400
    out = hooks["pre_tool_call"](tool_name="terminal", args={"command": "date; sleep 200; ship", "timeout": 400},
                                 session_id="s1")
    return store, out if out and out.get("action") == "block" else None


def test_block_long_wait_off(tmp_path, monkeypatch):
    monkeypatch.setenv("COACH_LESSONS", "0")
    _, out = _live_chat_sleep_block(tmp_path, monkeypatch, "on")
    assert out and "live_chat_sleep" in out["message"]
    monkeypatch.setenv("COACH_OFF", "long_wait")
    store, out = _live_chat_sleep_block(tmp_path, monkeypatch, "off")
    assert out is None
    assert [r["rule"] for r in _offs(store)] == ["long_wait"]


# ── reply-check rules ──
def test_reply_rule_dropped_others_kept(monkeypatch):
    monkeypatch.delenv("COACH_REPLY_RULES", raising=False)
    base = reply_check.settings()["rules"]
    assert "handoff" in base and "confirm" in base
    monkeypatch.setenv("COACH_OFF", "handoff,report_only")
    got = reply_check.settings()["rules"]
    assert "handoff" not in got and "report_only" not in got
    assert got == [r for r in base if r not in ("handoff", "report_only")]


# ── Desktop panels (Store.gate) and tips ──
def test_panel_gate_off(tmp_path, monkeypatch):
    store = core.Store(tmp_path / "coach")
    monkeypatch.setattr(store, "demoted", lambda: [])
    monkeypatch.setenv("COACH_OFF", "long_session")
    assert store.gate("s1", "long_session", "long_session:1", 1) == (False, "off")
    assert store.gate("s1", "still_broken", "still_broken:1", 1) == (True, "ok")
    assert [r["rule"] for r in _offs(store)] == ["long_session"]


def test_tip_off_by_id_and_all_tips(tmp_path, monkeypatch):
    store = core.Store(tmp_path / "coach")
    monkeypatch.setattr(store, "demoted", lambda: [])
    monkeypatch.setenv("COACH_OFF", "tip:kanban")
    assert store.gate("s1", "tip:kanban", "tip:kanban", 1) == (False, "off")
    assert store.gate("s1", "tip:goals", "tip:goals", 1) == (True, "ok")
    monkeypatch.setenv("COACH_OFF", "tips")
    assert store.gate("s2", "tip:goals", "tip:goals", 1) == (False, "off")
    assert store.gate("s2", "long_session", "long_session:1", 1) == (True, "ok")
    called = []
    monkeypatch.setattr(core, "curriculum_mod", lambda: called.append(1) or None)
    assert core.tip_candidates(store, "s2", {"ids": [], "msgs": 0}, {"tip_text": set()}) == []
    assert not called, "tips off must return before the curriculum is read"


# ── turn-start hints ──
@pytest.mark.parametrize("rule,enabled", [
    ("stalled_goal", lambda: plugin._load("stalled_goal").enabled()),
    ("answer_first", lambda: plugin._load("answer_first").enabled()),
    ("compute_envelope", lambda: plugin._load("compute_envelope").enabled()),
    ("relay_repeat", lambda: plugin._load("relay_repeat").enabled()),
    ("status_plain", lambda: reply_check.status_plain_enabled()),
    ("status_fresh", lambda: reply_check.status_fresh_enabled()),
])
def test_turn_start_hint_off(rule, enabled, monkeypatch):
    for k in ("COACH_STALLED_GOAL", "COACH_ANSWER_FIRST", "COACH_COMPUTE_ENVELOPE", "COACH_RELAY_REPEAT",
              "COACH_STATUS_PLAIN", "COACH_STATUS_FRESH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(plugin._load("second_opinion"), "_config_settings", lambda: {})
    assert enabled() is True
    monkeypatch.setenv("COACH_OFF", "some_other_rule")
    assert enabled() is True
    monkeypatch.setenv("COACH_OFF", f"some_other_rule,{rule}")
    assert enabled() is False


def test_lessons_off_skips_the_judge(tmp_path, monkeypatch):
    monkeypatch.setenv("COACH_LESSONS", "1")
    lsm, flm = plugin._load("lessons"), plugin._load("fix_loop")
    calls = []
    monkeypatch.setattr(lsm, "aux_judge", lambda s, p: calls.append(p) or json.dumps({"p": 0}))
    monkeypatch.setattr(flm, "aux_judge", lambda s, p: json.dumps({"p_failed_fix": 0.0}))
    monkeypatch.setenv("COACH_OFF", "lessons")
    store, hooks = _hooks(tmp_path)
    hooks["pre_llm_call"](session_id="s1", user_message="set up asana")
    hooks["post_llm_call"](session_id="s1", assistant_response="Please paste your Asana token.")
    hooks["pre_llm_call"](session_id="s1", user_message="no, get it from the token broker")
    for _ in range(20):
        if not [t for t in threading.enumerate() if t.daemon and t.is_alive() and t.name.startswith("Thread")]:
            break
        time.sleep(0.05)
    assert not calls
    assert "lessons" in [r["rule"] for r in _offs(store)]
