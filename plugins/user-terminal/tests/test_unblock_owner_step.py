"""Owner-step evidence predicates and the retired SQL advisory hook."""
import importlib.util
import json
import sqlite3
from pathlib import Path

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
def test_worker_context_never_resolves_a_board(monkeypatch, key):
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
def test_unrelated_result_never_resolves_a_board(tool, result):
    assert os_mod.transform_unblock_result(tool, {"task_id": TASK}, result,
        db_path=lambda _: pytest.fail("unrelated result resolved board"),
        jobs_root=lambda: pytest.fail("unrelated result scanned jobs")) is None


def _plugin():
    spec2 = importlib.util.spec_from_file_location("user_terminal_reg", PLUGIN / "__init__.py")
    ut = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(ut)
    return ut


@pytest.mark.parametrize("comment_at", [None, BLOCK_AT, BLOCK_AT + 40])
def test_retired_plugin_hook_never_reads_local_board(tmp_path, monkeypatch, caplog, comment_at):
    db = tmp_path / "kanban.db"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, "
                    "payload TEXT, created_at INTEGER)")
        con.execute("CREATE TABLE task_comments (task_id TEXT, body TEXT, created_at INTEGER)")
        con.execute("INSERT INTO task_events VALUES (1, ?, 'blocked', ?, ?)",
                    (TASK, json.dumps({"human_request": OWNER_REQUEST}), BLOCK_AT))
        if comment_at is not None:
            con.execute("INSERT INTO task_comments VALUES (?, ?, ?)",
                        (TASK, "Ran it: job 20261112-140501-a1b2c3, exit 0", comment_at))
    before = db.read_bytes()
    ut = _plugin()
    seen = []
    monkeypatch.setattr(ut, "board_db_path", lambda board: seen.append(board) or str(db))
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("opened retired local board"))
    monkeypatch.setattr(ut, "jobs_dir", lambda **_: pytest.fail("scanned jobs from retired advisory"))
    assert ut.transform_tool_result(tool_name="kanban_unblock", args={"task_id": TASK, "board": "ops"},
                                    result=OK_RESULT, session_id="s1", duration_ms=3) is None
    assert seen == ["ops"] and "retired" in caplog.text
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]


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
