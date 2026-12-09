"""Owner-step evidence predicates and the CP-only unblock hook."""
from datetime import datetime, timezone
import importlib.util
import io
import json
import sqlite3
from pathlib import Path
from urllib.error import URLError
import urllib.request

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("user_terminal_owner_step", PLUGIN / "owner_step.py")
os_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(os_mod)

TASK = "t_0123abcd"
OWNER_REQUEST = {
    "interaction": "user_terminal",
    "action": f"From your own Hermes chat open the owner-terminal flow for task {TASK}. "
              "Unblock = resume verification; archive = abandon reconciliation.",
    "why_human": "host_only boundary: only the owner's Desktop chat may open a terminal",
    "scope": "host mbp, cwd ~/code/x, command `./reconcile.sh --apply`",
    "evidence": "run_in_user_terminal refused: Kanban caller, owner chats only.",
}
APPROVAL_REQUEST = {"interaction": "approval", "action": "Approve the merge. Unblock = merge; archive = drop.",
                    "why_human": "Only David approves merges", "scope": "PR 12", "evidence": "CI green"}
OK_RESULT = json.dumps({"ok": True, "task_id": TASK, "status": "ready", "priority_raised": {"from": 0, "to": 210}})
BLOCK_AT = 1_794_000_000


@pytest.fixture(autouse=True)
def no_worker_identity(monkeypatch):
    for key in os_mod.WORKER_ENV:
        monkeypatch.delenv(key, raising=False)


def test_user_terminal_request_is_recognized():
    assert os_mod.owner_terminal_request({"human_request": OWNER_REQUEST}) == OWNER_REQUEST


def test_host_only_reason_without_interaction_still_counts():
    req = {**APPROVAL_REQUEST, "interaction": "reply"}
    assert os_mod.owner_terminal_request({"human_request": req, "reason": "host_only"}) == req


@pytest.mark.parametrize("request_payload", [APPROVAL_REQUEST, None])
def test_non_owner_terminal_request_is_not_recognized(request_payload):
    assert os_mod.owner_terminal_request({"human_request": request_payload}) is None


def job(jobs, *, status="ran", ended=BLOCK_AT + 30, owner=None, reason=f"owner-terminal flow for {TASK}",
        name="20261112-140000-abc123"):
    d = jobs / name
    d.mkdir()
    (d / "meta.json").write_text(json.dumps({"owner": owner or {"kind": "session", "session_id": "s1"}}))
    (d / "reason.txt").write_text(reason + "\n")
    (d / "cmd.sh").write_text("./reconcile.sh --apply\n")
    (d / "status.json").write_text(json.dumps({"status": status, "exit_code": 0}))
    import os
    os.utime(d / "status.json", (ended, ended))
    return d


@pytest.mark.parametrize("source", ["reason", "card_owner"])
def test_job_ran_after_block_counts(tmp_path, source):
    kwargs = ({"owner": {"kind": "card", "task_id": TASK, "board": "default"},
               "reason": "unrelated words"} if source == "card_owner" else {})
    job(tmp_path, **kwargs)
    assert os_mod._job_ran_for(TASK, tmp_path, BLOCK_AT)


@pytest.mark.parametrize("kwargs", [
    {"ended": BLOCK_AT - 30}, {"ended": BLOCK_AT}, {"status": "declined"},
    {"reason": "owner-terminal flow for t_ffffeeee"}, {"status": "running"},
], ids=["before-block", "same-second", "declined", "other-task", "running"])
def test_job_that_does_not_prove_the_step(tmp_path, kwargs):
    job(tmp_path, **kwargs)
    assert not os_mod._job_ran_for(TASK, tmp_path, BLOCK_AT)


@pytest.mark.parametrize("body,has_job_id", [
    ("Ran it: job 20261112-140501-a1b2c3, exit 0", True),
    ("Approved. Unblocking.", False),
])
def test_comment_job_id_evidence_shape(body, has_job_id):
    assert bool(os_mod.JOB_ID.search(body)) is has_job_id


@pytest.mark.parametrize("key", os_mod.WORKER_ENV)
def test_worker_context_never_reads_cp_or_resolves_a_board(monkeypatch, key):
    monkeypatch.setattr(os_mod, "_card_history", lambda _: pytest.fail("worker read CP"))
    monkeypatch.setenv(key, "t_other")
    assert os_mod.transform_unblock_result("kanban_unblock", {"task_id": TASK}, OK_RESULT,
        db_path=lambda _: pytest.fail("worker resolved board"),
        jobs_root=lambda: pytest.fail("worker scanned jobs")) is None


@pytest.mark.parametrize("tool,result", [
    ("kanban_unblock", json.dumps({"error": "could not unblock"})),
    ("kanban_unblock", "not json"),
    ("kanban_unblock", json.dumps({"ok": True, "task_id": TASK, "status": "blocked"})),
    ("kanban_comment", OK_RESULT),
])
def test_unrelated_result_never_reads_cp_or_resolves_a_board(monkeypatch, tool, result):
    monkeypatch.setattr(os_mod, "_card_history", lambda _: pytest.fail("unrelated result read CP"))
    assert os_mod.transform_unblock_result(tool, {"task_id": TASK}, result,
        db_path=lambda _: pytest.fail("unrelated result resolved board"),
        jobs_root=lambda: pytest.fail("unrelated result scanned jobs")) is None


def _plugin():
    spec2 = importlib.util.spec_from_file_location("user_terminal_reg", PLUGIN / "__init__.py")
    ut = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(ut)
    return ut


def block(request=OWNER_REQUEST, *, event_id=1, at=BLOCK_AT):
    return {"id": event_id, "kind": "blocked", "payload": {"human_request": request},
            "created_at": datetime.fromtimestamp(at, timezone.utc).isoformat()}


@pytest.fixture
def cp_hook(tmp_path, monkeypatch):
    ut = _plugin()
    for key in ("HERMES_AURORA_PRIMARY", "HERMES_AURORA_KANBAN", "HERMES_AURORA_CP_TOKEN",
                "HERMES_CP_API_TOKEN", "HERMES_CONTROL_PLANE_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "test-token")
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:18780")
    db = tmp_path / "kanban.db"
    db.write_bytes(b"stale local board")
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setattr(ut, "board_db_path", lambda _: pytest.fail("resolved retired local board"))
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("opened retired local board"))
    jobs = tmp_path / "jobs"
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(jobs))
    history = {"card": {"id": TASK, "status": "ready"}, "events": [block()], "comments": []}
    calls = []

    def urlopen(request, *, timeout):
        calls.append(request)
        assert request.get_method() == "GET"
        assert request.full_url == f"http://127.0.0.1:18780/v1/cards/{TASK}"
        assert request.get_header("Authorization") == "Bearer test-token"
        assert 0 < timeout <= 2
        return io.BytesIO(json.dumps(history).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    def run():
        response = json.dumps({"ok": True, "source": "aurora", "task_id": TASK,
                               "card": {"status": "ready"}, "priority_raised": {"from": 0, "to": 210}})
        result = ut.transform_tool_result(tool_name="kanban_unblock", args={"task_id": TASK, "board": "ops"},
                                          result=response, session_id="s1", duration_ms=3)
        assert db.read_bytes() == b"stale local board"
        return result

    return run, history, calls, jobs


@pytest.mark.parametrize("comment_at, body, expect_advice", [
    (None, "", True),
    (BLOCK_AT - 40, "Ran it: job 20261112-140501-a1b2c3, exit 0", True),
    (BLOCK_AT, "Ran it: job 20261112-140501-a1b2c3, exit 0", True),
    (BLOCK_AT + 40, "Approved. Unblocking.", True),
    (BLOCK_AT + 40, "Ran it: job 20261112-140501-a1b2c3, exit 0", False),
])
def test_registered_hook_checks_cp_block_and_comment_evidence(cp_hook, comment_at, body, expect_advice):
    run, history, calls, jobs = cp_hook
    if comment_at is not None:
        history["comments"].append({"body": body, "created_at": comment_at})
    result = run()
    assert len(calls) == 1 and not jobs.exists()
    if expect_advice:
        result = json.loads(result)
        assert "run_in_user_terminal" in result["next_step"]
        assert result["owner_step"] == {key: OWNER_REQUEST[key] for key in ("interaction", "action", "scope")}
        assert result["priority_raised"] == {"from": 0, "to": 210}
    else:
        assert result is None


def test_typed_cp_request_needs_no_owner_terminal_keywords(cp_hook):
    run, history, _, _ = cp_hook
    request = {"interaction": "user_terminal", "action": "Run the reconciliation", "scope": "./reconcile.sh"}
    history["events"] = [block(request)]
    assert json.loads(run())["owner_step"] == request


def test_later_irrelevant_block_supersedes_owner_block(cp_hook):
    run, history, calls, _ = cp_hook
    history["events"] = [block(APPROVAL_REQUEST, event_id=2, at=BLOCK_AT + 5), block()]
    assert run() is None and len(calls) == 1


def test_history_without_block_is_unchanged(cp_hook):
    run, history, calls, _ = cp_hook
    history["events"] = [{"kind": "unblocked", "created_at": BLOCK_AT + 5}]
    assert run() is None and len(calls) == 1


def test_later_local_terminal_job_suppresses_advice(cp_hook):
    run, _, calls, jobs = cp_hook
    jobs.mkdir()
    job(jobs)
    assert run() is None and len(calls) == 1


@pytest.mark.parametrize("mode", ["missing-url", "kanban-opt-out", "missing-token", "outage"])
def test_registered_hook_refuses_or_handles_cp_outage_without_opening_local_board(
    cp_hook, monkeypatch, caplog, mode,
):
    run, _, calls, jobs = cp_hook
    if mode == "missing-url":
        monkeypatch.delenv("HERMES_AURORA_CP_URL")
        monkeypatch.delenv("HERMES_CONTROL_PLANE_URL", raising=False)
    elif mode == "kanban-opt-out":
        monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    elif mode == "missing-token":
        monkeypatch.delenv("HERMES_AURORA_CP_TOKEN")
    else:
        def unavailable(request, *, timeout):
            calls.append(request)
            raise URLError("fixture CP outage")
        monkeypatch.setattr(urllib.request, "urlopen", unavailable)
    assert run() is None
    assert not jobs.exists()
    assert len(calls) == (1 if mode == "outage" else 0)
    assert ("fixture CP outage" if mode == "outage" else "local board readers are retired") in caplog.text


@pytest.mark.parametrize('proof', ['none', 'job', 'comment'])
def test_url_token_only_canonical_unblock_advice_and_suppression(cp_hook, monkeypatch, proof):
    run, history, calls, jobs = cp_hook
    monkeypatch.delenv('HERMES_AURORA_PRIMARY')
    monkeypatch.delenv('HERMES_AURORA_KANBAN', raising=False)
    if proof == 'job':
        jobs.mkdir()
        job(jobs)
    elif proof == 'comment':
        history['comments'].append({'body': 'Ran job 20261112-140501-a1b2c3',
                                    'created_at': BLOCK_AT + 40})
    result = run()
    assert len(calls) == 1
    if proof == 'none':
        assert json.loads(result)['owner_step']['interaction'] == 'user_terminal'
    else:
        assert result is None


def test_plugin_registers_the_hook_on_both_paths(monkeypatch):
    ut = _plugin()
    for screen in (True, False):
        hooks = []

        class Ctx:
            def register_tool(self, **kw):
                pass

            def register_hook(self, name, fn):
                hooks.append(name)

        monkeypatch.setattr(ut, "has_screen", lambda: screen)
        monkeypatch.setattr(ut, "start_reconciler", lambda ctx: None)
        ut.register(Ctx())
        assert "transform_tool_result" in hooks, screen
