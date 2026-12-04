"""Credit-error hint (3 strings only) and the once-per-session hold on an ask to buy API credit."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _load import load  # noqa: E402

# Verbatim: the hub card t_01a18622e706e70a's kanban_block reason (blocker anthropic-openai-api-credits, 10-29).
REAL_BLOCK = ("Add API credit; the eval can't run without it. 1) Open https://console.anthropic.com/settings/billing "
              "(the org behind the broker's anthropic.inference key) and add credits. It returns 400 \"Your credit "
              "balance is too low\". 2) Open https://platform.openai.com/settings/organization/billing (the org behind "
              "openai.inference) and add credits. It returns 429 \"You have no credits remaining\".")


def fresh():
    return load("hooks")


def test_hint_fires_on_each_of_the_three_credit_errors():
    h = fresh()
    for out in ("anthropic.BadRequestError: Error code: 400 - Your credit balance is too low to access the API",
                "openai.RateLimitError: Error code: 429 - You have no credits remaining",
                "{'error': {'code': 'insufficient_quota', 'type': 'insufficient_quota'}}"):
        res = h.transform_terminal_output(command="python run.py", output=out)
        assert res and res.startswith(out) and "hermes-pool-llm" in res, out


def test_hint_skips_unrelated_output_and_is_idempotent():
    h = fresh()
    assert h.transform_terminal_output(command="ls", output="Traceback: 429 Too Many Requests") is None
    assert h.transform_terminal_output(command="ls", output="all good") is None
    once = h.transform_terminal_output(command="x", output="no credits remaining")
    assert h.transform_terminal_output(command="x", output=once) is None


def test_hint_not_added_to_the_helpers_own_output():
    h = fresh()
    assert h.transform_terminal_output(command="hermes-pool-llm check", output="no credits remaining") is None


def test_tool_result_hint_for_execute_code_only():
    h = fresh()
    res = h.transform_tool_result(tool_name="execute_code", args={"code": "x"},
                                  result=json.dumps({"output": "insufficient_quota"}))
    assert res and "hermes-pool-llm" in res
    assert h.transform_tool_result(tool_name="read_file", args={"path": "skill.md"},
                                   result="pitfall: credit balance is too low") is None


def test_real_credit_block_is_held_once_then_allowed():
    h = fresh()
    args = {"reason": REAL_BLOCK, "kind": "needs_input"}
    first = h.pre_tool_call(tool_name="kanban_block", args=args, session_id="s1")
    assert first and first["action"] == "block" and "pool" in first["message"]
    assert h.pre_tool_call(tool_name="kanban_block", args=args, session_id="s1") is None


def test_credit_block_allowed_when_the_session_tried_the_pool():
    h = fresh()
    h.pre_tool_call(tool_name="terminal", args={"command": "hermes-pool-llm check"}, session_id="s2")
    assert h.pre_tool_call(tool_name="kanban_block", args={"reason": REAL_BLOCK}, session_id="s2") is None


def test_credit_ask_through_tool_call_bridge_and_blocked_create():
    h = fresh()
    bridged = {"calls": [{"name": "kanban_create", "arguments": {
        "title": "Add API credit", "body": "Add about $250 to each.", "initial_status": "blocked"}}]}
    assert h.pre_tool_call(tool_name="tool_call", args=bridged, session_id="s3")["action"] == "block"
    # a normal (not blocked) card about credits is work, not an ask
    assert h.credit_ask("kanban_create", {"title": "check API credit usage", "body": "add credits report"}) is None


def test_unrelated_block_passes():
    h = fresh()
    args = {"reason": "1) Open https://github.com/settings/billing and fix the Actions payment failure"}
    assert h.pre_tool_call(tool_name="kanban_block", args=args, session_id="s4") is None
    assert h.pre_tool_call(tool_name="kanban_block", args={"reason": "needs a passkey tap"}, session_id="s4") is None


# Live false positive: the GitHub Actions billing watchdog's block (the pool can't pay that bill).
GH_ACTIONS_BLOCK = ("GitHub Actions billing: the spending limit is exhausted and CI is queued.\n\n"
                    "1) Open https://github.com/settings/billing and raise the spending limit for Actions to $50. "
                    "2) Then unblock this card.")


def test_github_actions_spending_limit_block_is_not_held():
    h = fresh()
    assert h.credit_ask("kanban_block", {"reason": GH_ACTIONS_BLOCK}) is None
    assert h.pre_tool_call(tool_name="kanban_block", args={"reason": GH_ACTIONS_BLOCK}, session_id="s5") is None
    for other in ("Raise the AWS budget to $500 for the EC2 runners.", "Add $40 of credit to the Vast.ai account.",
                  "Top up the Cloudflare billing balance by $20."):
        assert h.credit_ask("kanban_block", {"reason": other}) is None, other


def test_anthropic_credit_block_is_held():
    h = fresh()
    args = {"reason": "1) Add $250 of credit to the Anthropic API billing (the eval returns 400 'credit balance is "
                      "too low'). 2) Unblock this card.", "kind": "needs_input"}
    first = h.pre_tool_call(tool_name="kanban_block", args=args, session_id="s6")
    assert first and first["action"] == "block"
    # a bare money ask with no billing target still holds
    assert h.credit_ask("kanban_block", {"reason": "Please add $250 of credit so the run can finish."})
    # LLM credit in its own paragraph holds even when another paragraph mentions GitHub Actions
    mixed = "CI on GitHub Actions is green.\n\nAdd $100 of OpenAI API credits; the eval hits insufficient_quota."
    assert h.credit_ask("kanban_block", {"reason": mixed})


def test_quoted_or_reported_credit_ask_is_not_held():
    h = fresh()
    meta = ("Fixed: \"Raise the GitHub Actions spending limit\" no longer sets it off, while a real ask to add "
            "Anthropic or OpenAI credit still does.")
    assert h.credit_ask("kanban_block", {"reason": meta}) is None
    assert h.credit_ask("kanban_block", {"reason": "Card said \"add $250 of Anthropic credit\"; that was wrong."}) is None
    assert h.credit_ask("kanban_block", {"reason": "Please add Anthropic API credit, the credit balance is too low."})
    # review round 1: meta wording elsewhere in the sentence must not swallow a direct ask
    for r in ("The pool still does nothing; please add $50 of Anthropic credit.",
              "The API still fires 429s, so please top up OpenAI credit.",
              "Please add Anthropic credit so the detector job can run."):
        assert h.credit_ask("kanban_block", {"reason": r}), r


# Self-heal agent-ddabb16633: engineering budgets and denials were held as credit asks (mirrors coach reply_check).
def test_engineering_budget_and_denial_blocks_are_not_held():
    h = fresh()
    for r in ("The CI job adds load on the tmpfs and memory budget; unblock once the runner is resized.",
              "I couldn't raise the retry budget; please recreate the card with max_retries=5.",
              "Add a time budget to the reap loop, then unblock.",
              "This is no credit or purchase ask: approve the merge.",
              "I'm not asking you to buy or add any API credit; approve the PR."):
        assert h.credit_ask("kanban_block", {"reason": r}) is None, r
    for r in ("Add at least $5 of pay-per-use credit, then unblock.", "Buy API credit, then unblock.",
              "Please raise the Anthropic budget so the eval can finish."):
        assert h.credit_ask("kanban_block", {"reason": r}), r


# Self-heal agent-2c90bd7aa7: a CI cost estimate ("add about $4/day") with no AI billing context was held as an AI
# credit ask. A bare $ amount now needs AI billing context or credit/top-up wording (mirrors coach reply_check).
def test_non_ai_cost_estimate_blocks_are_not_held():
    h = fresh()
    for r in ("Blacksmith macOS CI: the two short jobs (Native memory and real-codesign) add about $4/day. Reply A or B.",
              "Turning both jobs on would add about $4/day in cost; approve or decline, then unblock.",
              "Enabling them would add about $4/day of CI runner minutes. Unblock = enable."):
        assert h.credit_ask("kanban_block", {"reason": r}) is None, r
    for r in ("Please add about $250 of Anthropic credit, then unblock.", "Add $250 of credit, then unblock."):
        assert h.credit_ask("kanban_block", {"reason": r}), r


# An explicit credit word is strong money wording, so only the CI/infra billing context (agent-2c90bd7aa7) keeps these
# from being held. Mirrors coach test_credit_ask: CI_COST_WORDING is reached only by the NON_LLM_BILLING_RE wording line,
# CI_BILL_TARGETS only by the runner(s) target in _OTHER, BUILD_MACHINE_CREDIT by either.
CI_COST_WORDING = ("Please add $50 of credit so Blacksmith can keep running the macOS jobs, then unblock.",
                   "Please add $50 of credit so we can pay for more runner minutes, then unblock.",
                   "Please buy $40 of credit for CI time on the nightly build, then unblock.",
                   "Please add $30 of credit for macOS hours, then unblock.")
CI_BILL_TARGETS = ("Please add $50 of credit for runners billing, then unblock.",
                   "Please add $50 of credit to the runner account, then unblock.")
BUILD_MACHINE_CREDIT = ("Please add $50 of credit for the build machines, then unblock.",
                        "Please add $50 of credit for Blacksmith runner minutes so the macOS jobs can run.")
AI_CREDIT_NEXT_TO_CI = ("Please add $50 of Anthropic credit for the Blacksmith runner minutes, then unblock.",
                        "Please add $50 of OpenAI API credit; the runners billing is separate.",
                        "Please add $50 of Anthropic credit so the CI time eval can finish.")


def test_credit_for_ci_cost_wording_blocks_are_not_held():
    h = fresh()
    for r in CI_COST_WORDING:
        assert h.credit_ask("kanban_block", {"reason": r}) is None, r


def test_credit_for_runners_billing_blocks_are_not_held():
    h = fresh()
    for r in CI_BILL_TARGETS:
        assert h.credit_ask("kanban_block", {"reason": r}) is None, r


def test_credit_for_build_machines_blocks_are_not_held():
    h = fresh()
    for r in BUILD_MACHINE_CREDIT:
        assert h.credit_ask("kanban_block", {"reason": r}) is None, r


def test_ai_credit_next_to_ci_wording_blocks_are_still_held():
    h = fresh()
    for r in AI_CREDIT_NEXT_TO_CI:
        assert h.credit_ask("kanban_block", {"reason": r}), r


def test_kanban_ask_human_credit_ask_is_held_once_then_allowed():
    h = fresh()
    args = {
        "ask_kind": "approval",
        "title": "Add Anthropic API credit",
        "situation": "The eval returned 400 'credit balance is too low'.",
        "tried": "Checked key in token-broker.",
        "why_human": "Open https://console.anthropic.com/settings/billing and add $250 of Anthropic credit.",
        "choices": [
            {"id": "done", "label": "Added credit", "consequence": "Resume eval"},
            {"id": "cancel", "label": "Cancel", "consequence": "Stop"},
        ],
    }
    first = h.pre_tool_call(tool_name="kanban_ask_human", args=args, session_id="s_ask1")
    assert first and first["action"] == "block" and "pool" in first["message"]
    assert h.pre_tool_call(tool_name="kanban_ask_human", args=args, session_id="s_ask1") is None

    h2 = fresh()
    h2.pre_tool_call(tool_name="terminal", args={"command": "hermes-pool-llm check"}, session_id="s_ask2")
    assert h2.pre_tool_call(tool_name="kanban_ask_human", args=args, session_id="s_ask2") is None

    gh_args = {
        "ask_kind": "approval",
        "title": "Raise GitHub Actions spending limit",
        "situation": GH_ACTIONS_BLOCK,
        "tried": "Verified Actions billing.",
        "why_human": "Only David can change GitHub Actions billing.",
    }
    assert h.credit_ask("kanban_ask_human", gh_args) is None
    assert h.pre_tool_call(tool_name="kanban_ask_human", args=gh_args, session_id="s_ask3") is None
