"""Asks that tell the owner to run a shell command are refused (route: run_in_user_terminal)."""
import importlib.util
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


guard = _load("_ask_command_guard_t", "ask_command_guard.py")

# The incident ask: a worker card handed the owner a sudo command to run himself.
SOFTSPECS = {
    "ask_kind": "physical_step",
    "title": "Enable Developer Mode on the Mac for UI tests",
    "situation": "UI tests need DevToolsSecurity enabled on the Mac before xcodebuild can attach.",
    "tried": "Checked DevToolsSecurity -status over tailnet: disabled.",
    "why_human": "Needs the local admin password.",
    "human_authority_reason": "physical_auth_or_hardware",
    "question": "On the Mac, run: sudo /usr/sbin/DevToolsSecurity -enable \u2026 then confirm",
}


def test_exact_softspecs_ask_is_refused():
    msg = guard.check("kanban_ask_human", SOFTSPECS)
    assert msg and "run_in_user_terminal" in msg and "job_id" in msg


@pytest.mark.parametrize("field", ["situation", "question", "unblock_effect", "action"])
def test_command_in_any_owner_facing_field(field):
    args = {"title": "t", field: "On the Mac, run: sudo /usr/sbin/DevToolsSecurity -enable then confirm"}
    assert guard.check("kanban_ask_human", args)


@pytest.mark.parametrize("text", [
    "Please run `brew install gitleaks` on the Mac.",
    "Run: brew install gitleaks",
    "Paste git status in Terminal",
    "Open a terminal and paste the output.",
    "Run the following in your terminal: `launchctl kickstart -k gui/501/x`",
    "You need to run `sudo launchctl bootout system/x`.",
    "```\n$ sudo systemsetup -setremotelogin on\n```",
    "Type `ssh-keygen -R host` in Terminal.app.",
])
def test_command_cues_refused(text):
    assert guard.check("kanban_ask_human", {"title": "t", "situation": text})


def test_choice_label_with_command_refused():
    args = {"title": "t", "choices": [
        {"id": "a", "label": "I ran `sudo DevToolsSecurity -enable`", "consequence": "ok"},
        {"id": "b", "label": "Skip", "consequence": "later"}]}
    assert guard.check("kanban_ask_human", args)


def test_inbox_post_ask_action_refused():
    args = {"title": "t", "body": "b", "ask": {"interaction": "physical", "why_human": "password",
                                               "action": "Run `sudo /usr/sbin/DevToolsSecurity -enable` on the Mac"}}
    assert guard.check("inbox_post", args)


@pytest.mark.parametrize("text", ["Please run `brew update`.", "On the Mac, run: sudo /usr/sbin/DevToolsSecurity -enable"])
def test_scope_owner_command_refused(text):
    assert guard.check("action_request", {"scope": {"markdown": text}})


def test_action_request_and_session_outcome_refused():
    args = {"title": "Go?", "question": "Run `sudo pmset -a sleep 0` in your terminal, then say done."}
    assert guard.check("action_request", args)
    assert guard.check("session_outcome", args)


def test_wrapped_in_tool_call_refused():
    call = {"calls": [{"name": "inbox_post", "arguments": {
        "title": "t", "body": "b", "ask": {"interaction": "physical", "why_human": "w",
                                           "action": "In your terminal, run: sudo reboot"}}}]}
    assert guard.check("mcp__tool_call", call)


def test_mcp_prefix_is_stripped():
    assert guard.check("mcp__kanban_ask_human", SOFTSPECS)


# --- allowed -----------------------------------------------------------------------------------------------

def test_plain_decision_ask_passes():
    args = {"ask_kind": "decision", "title": "Pick the retention window",
            "situation": "Spend would rise about $12/month with 90-day retention.",
            "tried": "Compared 30/60/90 days.", "why_human": "Spend preference.",
            "human_authority_reason": "product_ux_direction",
            "question": "Which retention window should the hub use?",
            "choices": [{"id": "30", "label": "30 days", "consequence": "Lowest cost"},
                        {"id": "90", "label": "90 days (recommended)", "consequence": "Costs $12/month more"}]}
    assert guard.check("kanban_ask_human", args) is None


def test_approval_ask_with_code_noun_passes():
    args = {"ask_kind": "approval", "title": "Approve merging the guard",
            "situation": "PR #12 changes `plugins/user-terminal/__init__.py` and adds `ask_command_guard.py`.",
            "question": "Approve landing PR #12?",
            "choices": [{"id": "go", "label": "Approve", "consequence": "Lands PR #12"},
                        {"id": "no", "label": "Reject", "consequence": "Closes the PR"}]}
    assert guard.check("kanban_ask_human", args) is None


def test_gui_click_allow_ask_passes():
    args = {"ask_kind": "physical_step", "title": "Click Allow on the mini",
            "situation": "macOS shows 'Terminal would like to access Documents' on the mini. Screen Sharing is open.",
            "why_human": "TCC prompts need a physical click.", "human_authority_reason": "physical_auth_or_hardware",
            "question": "Click Allow on the prompt, then confirm here."}
    assert guard.check("kanban_ask_human", args) is None


def test_plan_in_first_person_passes():
    args = {"title": "Approve plan", "situation": "I will run `git push origin HEAD:main` after approval and "
            "then run the tests.", "question": "Approve?"}
    assert guard.check("kanban_ask_human", args) is None


def test_frozen_plan_markdown_listing_agent_commands_passes():
    args = {"kind": "approval", "title": "Go?", "scope": {"complete": True, "markdown": (
        "Plan:\n1. Run `hermes-sync run` on the hub.\n2. Run `git push origin HEAD:main`.\n")}}
    assert guard.check("action_request", args) is None


def test_review_controls():
    assert guard.check("kanban_ask_human", {"question": "Click Allow when I open Terminal."}) is None
    assert guard.check("action_request", {"scope": {"markdown": "I will execute this plan:\n```sh\nbrew update\n```"}}) is None
    assert guard.check("kanban_ask_human", {"question": "Choose \x000\x00 or `retention`."}) is None


def test_fenced_agent_history_passes():
    assert guard.check("kanban_ask_human", {"situation": "I already ran:\n```sh\nbrew update\n```",
                                            "question": "Approve the next step?"}) is None


def test_other_tools_and_bad_args_pass():
    assert guard.check("terminal", {"command": "sudo ls"}) is None
    assert guard.check("kanban_ask_human", None) is None
    assert guard.check("kanban_ask_human", {"choices": "x", "title": 5}) is None


def test_hook_blocks_and_registers(monkeypatch):
    plugin = _load("_ut_for_ask_guard", "__init__.py")
    res = plugin.guard_command_asks(tool_name="kanban_ask_human", args=SOFTSPECS)
    assert res and res["action"] == "block" and "run_in_user_terminal" in res["message"]
    assert plugin.guard_command_asks(tool_name="kanban_ask_human", args={"title": "Pick one", "question": "Which?"}) is None
    registered = []

    class Ctx:
        def register_hook(self, name, fn):
            registered.append(name)

        def register_tool(self, **kw):
            pass

    monkeypatch.setattr(plugin, "has_screen", lambda: False)
    plugin.register(Ctx())
    assert "pre_tool_call" in registered


def test_choice_consequence_describing_agent_work_passes():
    args = {"title": "Approve", "choices": [
        {"id": "go", "label": "Approve", "consequence": "The agent runs `hermes-sync run` and verifies."},
        {"id": "no", "label": "Reject", "consequence": "Nothing changes"}]}
    assert guard.check("kanban_ask_human", args) is None
