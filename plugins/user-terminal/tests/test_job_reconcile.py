"""Regression tests for job reconcile."""

from cp_lifecycle_fixture import Board, run_id
from pathlib import Path
import json
import os
import pty
import pytest
import select
import subprocess
import sys
import threading
import time

from user_terminal_test_support import (
    _REAL_SPAWN,
    _age,
    _board,
    _confirm_env,
    _drive,
    _gone,
    _legacy_job,
    _outbox,
    _reap_fake_runners,
    _watch,
    needs_bsd_script,
    remote,
    ut,
    victim,
)


@pytest.mark.parametrize("key", ["HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK"])
def test_integer_worker_identity_is_recognized_but_cannot_publish(tmp_path, monkeypatch, key):
    jobs = tmp_path / "jobs"
    monkeypatch.setitem(sys.modules, "persistence_assembly", None)  # explicitly local profile
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(jobs))
    monkeypatch.setenv(key, "t_card")
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", "42")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "default")
    assert ut.job_owner("s1") == {"kind": "card", "board": "default", "task_id": "t_card", "run_id": 42}
    calls = []
    monkeypatch.setattr(ut, "open_window", calls.append)
    monkeypatch.setattr(ut, "spawn_watchdog", calls.append)
    res = json.loads(ut.handle({"command": "echo hi", "cwd": str(tmp_path)}, session_id="s1"))
    assert res["ok"] is False and "retired" in res["error"]
    assert "job_id" not in res and not calls and not list(jobs.glob("*"))


def test_owner_is_the_chat_session_without_a_card(tmp_path, monkeypatch):
    for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_KANBAN_RUN_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setattr(ut, "open_window", lambda job: "Terminal")
    spawned = []
    monkeypatch.setattr(ut, "spawn_watchdog", spawned.append, raising=False)
    res = json.loads(ut.handle({"command": "echo hi", "cwd": str(tmp_path), "wait_s": 1}, session_id="chat-123"))
    assert [p.name for p in spawned] == [res["job_id"]]  # every local job gets its own watchdog
    owner_file = tmp_path / res["job_id"] / "owner.json"
    assert owner_file.exists(), "job records no owner"
    assert json.loads(owner_file.read_text()) == {"kind": "session", "session_id": "chat-123"}


@needs_bsd_script
def test_withdraw_kills_running_command_group_and_window_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    marker = tmp_path / "after"
    job = ut.create_job(f"echo $$ > {tmp_path}/shell; sleep 300 & echo $! > {tmp_path}/child; sleep 300; touch {marker}",
                        "r", str(tmp_path))
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("screen", _drive(job, ["\n"], timeout=30)))
    th.start()
    deadline = time.time() + 15
    while time.time() < deadline and not (tmp_path / "child").exists():
        time.sleep(0.1)
    child = int((tmp_path / "child").read_text())
    assert not _gone(child)
    try:
        res = json.loads(ut.handle({"action": "withdraw", "job_id": job.name, "reason": "card finished", "wait_s": 1}))
        th.join(10)
        alive_after = not _gone(child)
    finally:  # never leave a sleep 300 (or a hung pty driver) behind when this fails
        for pid in (child,):
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
        subprocess.run(["pkill", "-9", "-P", (tmp_path / "shell").read_text().strip()], check=False)
        th.join(35)
    assert not alive_after, "background sleep 300 survived the withdrawal"
    assert res.get("status") == "withdrawn"
    assert not marker.exists()
    assert b"Hermes withdrew this request: card finished. Nothing else to do here." in out["screen"]
    st = ut.wait_for(job, 0)
    assert st["status"] == "withdrawn" and st["reason"] == "card finished"  # never overwritten by "ran"
    assert (job / "withdraw").read_text().strip() == "card finished"


@needs_bsd_script
def test_runner_refuses_when_withdraw_marker_preexists(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    ran = tmp_path / "ran"
    job = ut.create_job(f"touch {ran}", "r", str(tmp_path))
    (job / "withdraw").write_text("no longer needed")
    screen = _drive(job, ["\n"])
    assert not ran.exists()
    assert b"Hermes withdrew this request: no longer needed. Nothing else to do here." in screen
    assert ut.read_status(job).get("status") != "ran"


def test_watchdog_keeps_same_blocked_run_then_withdraws_on_unblock(tmp_path, monkeypatch):
    board = Board(tmp_path)
    job = board.job(ut, monkeypatch)
    board.end(7, "blocked")
    board.status = "blocked"
    assert ut.watch_once(job, {}) is None
    assert ut.read_status(job)["status"] == "waiting_for_user"
    board.unblock(ago=11 * 60)
    st = ut.watch_once(job, {})
    assert st["status"] == "withdrawn" and "unblocked" in st["reason"]


@pytest.mark.parametrize("status,run", [("done", None), ("archived", None), ("running", 9)])
def test_watchdog_withdraws_when_card_finished_or_newer_run(tmp_path, monkeypatch, status, run):
    board = Board(tmp_path)
    job = board.job(ut, monkeypatch)
    if run:
        board.claim(run, ago=11 * 60)
    board.status = status
    st = ut.watch_once(job, {})
    assert st["status"] == "withdrawn"
    assert (f"newer run ({run_id(run)})" if run else f"is {status}") in st["reason"]


def test_watchdog_max_age(tmp_path, monkeypatch):
    # Keep the detached process regression. Session jobs need no CP transport.
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setenv("HERMES_USER_TERMINAL_MAX_WAIT_MINUTES", "2")
    job = ut.create_job("echo hi", "r", str(tmp_path))
    meta = json.loads((job / "meta.json").read_text())
    assert meta["max_wait_minutes"] == 2
    meta["created"] = time.time() - 3 * 60
    (job / "meta.json").write_text(json.dumps(meta))
    (job / "opened").write_text("")
    _watch(job, 3, {"HERMES_USER_TERMINAL_MAX_WAIT_MINUTES": ""})
    st = ut.wait_for(job, 0)
    assert st["status"] == "withdrawn" and st["reason"] == "expired after 2 min; ask again if still needed"


def test_watchdog_dead_runner_becomes_abandoned_but_not_before_launch(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    _watch(job, 1)
    assert ut.read_status(job)["status"] == "waiting_for_user"  # no runner yet (launch race): kept
    p = subprocess.Popen(["true"])
    p.wait()
    (job / "opened").write_text(f"{p.pid}\n")
    ut.wait_for  # noqa: B018
    (job / "status.json").write_text(json.dumps({"status": "running"}))
    (job / "start.lock").mkdir()
    (job / "start.lock" / "owner").write_text(f"runner {p.pid}\n")
    _watch(job, 3)
    st = ut.wait_for(job, 0)
    assert st["status"] == "abandoned" and st["ok"] is False


def test_remote_withdraw_of_an_unknown_id_errors_and_never_resumes(remote, monkeypatch):
    monkeypatch.setattr(ut, "owner_refusal", lambda sid: None)
    res = json.loads(ut.handle_remote({"action": "withdraw", "job_id": "x", "reason": "r", "wait_s": 1}))
    assert res["ok"] is False and res["code"] == "unknown_request" and "nothing was withdrawn" in res["error"]
    assert not _outbox(remote[0])



# ---------------------------------------------------------------- owned prompts: contract corrections

def test_create_job_records_card_owner_in_meta_by_default(tmp_path, monkeypatch):
    board = Board(tmp_path)
    board.install(ut, monkeypatch)
    board.caller(monkeypatch)
    job = ut.create_job("echo hi", "r", str(tmp_path))
    meta = json.loads((job / "meta.json").read_text())
    assert meta["owner"] == {"kind": "card", "board": "default", "task_id": "t_card",
                             "run_id": run_id(7), "session_id": board.session, "board_backend": "cp",
                             "profile_name": "default", "profile_home": str(tmp_path),
                             "store_id": board.store_id, "event_cursor": 1}
    assert meta["board_db"] is None and meta["board_event_cursor"] == 1
    assert (job / "runner.sh").read_text() == ut.CP_REFUSAL_RUNNER


def test_create_job_without_card_owns_by_session(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setenv("HERMES_SESSION_ID", "sess-9")
    job = ut.create_job("echo hi", "r", str(tmp_path))
    assert json.loads((job / "meta.json").read_text())["owner"] == {"kind": "session", "session_id": "sess-9"}


def test_non_default_board_db_resolves_under_kanban_home(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "persistence_assembly", None)  # explicitly local profile
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_db", None)  # compatibility path resolver
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_card")
    monkeypatch.setenv("HERMES_KANBAN_BOARD", "ops")
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "root"))
    db = tmp_path / "root" / "kanban" / "boards" / "ops" / "kanban.db"
    assert ut.job_owner()["board"] == "ops" and ut.board_db_path("ops") == str(db)
    with pytest.raises(RuntimeError, match="retired"):
        ut.create_job("echo hi", "r", str(tmp_path))
    assert not db.exists() and not (tmp_path / "jobs").exists()


def test_board_db_label_never_imports_retired_core_engine(tmp_path, monkeypatch):
    import types
    core = types.ModuleType("hermes_cli.kanban_db")
    core.kanban_db_path = lambda board=None: tmp_path / f"core-{board}.db"
    monkeypatch.setitem(sys.modules, "hermes_cli", types.ModuleType("hermes_cli"))
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_db", core)
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    assert ut.board_db_path("ops") == str(tmp_path / 'kanban' / 'boards' / 'ops' / 'kanban.db')


def test_watch_interval_defaults_to_15s():
    import inspect
    assert ut.WATCH_INTERVAL_S == 15
    assert inspect.signature(ut.watchdog).parameters["interval"].default == ut.WATCH_INTERVAL_S


@pytest.mark.parametrize("raw", ["inf", "-inf", "nan", "0", "-3", "abc", "1e400"])
def test_max_wait_minutes_must_be_finite_and_positive(monkeypatch, raw):
    monkeypatch.setenv("HERMES_USER_TERMINAL_MAX_WAIT_MINUTES", raw)
    assert ut.max_wait_minutes() == 120.0


def test_expiry_reason_is_exact(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setenv("HERMES_USER_TERMINAL_MAX_WAIT_MINUTES", "30")
    job = ut.create_job("echo hi", "r", str(tmp_path))
    meta = json.loads((job / "meta.json").read_text())
    meta["created"] -= 31 * 60
    (job / "meta.json").write_text(json.dumps(meta))
    (job / "opened").write_text("")
    st = ut.watch_once(job, {})
    assert st["status"] == "withdrawn" and st["reason"] == "expired after 30 min; ask again if still needed"


def test_resume_reconciles_job_whose_window_never_started(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    young = ut.create_job("echo hi", "r", str(tmp_path))
    old = ut.create_job("echo hi", "r", str(tmp_path))
    _age(old, ut.LAUNCH_GRACE_S + 5)
    res = json.loads(ut.handle({"job_id": old.name, "wait_s": 1}))
    # Contract change: no window after the launch grace is "abandoned" with the start gate fenced first ("failed"
    # stays for real opener errors, test_opener_error_still_reports_failed).
    assert res["status"] == "abandoned" and res["ok"] is False
    assert (old / "start.lock").is_dir()  # a window that opens late refuses
    res = json.loads(ut.handle({"job_id": young.name, "wait_s": 1}))
    assert res["status"] == "pending"  # inside the launch grace: kept


def test_any_call_sweeps_legacy_stale_jobs_without_watchdog(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    legacy = ut.create_job("echo hi", "r", str(tmp_path))
    _age(legacy, 7 * 3600, drop_new_keys=True)
    windowed = ut.create_job("echo hi", "r", str(tmp_path))
    _age(windowed, 7 * 3600, drop_new_keys=True)
    (windowed / "opened").write_text("")  # a window announced itself but never ran it
    monkeypatch.setattr(ut, "open_window", lambda job: "Terminal")
    json.loads(ut.handle({"command": "echo new", "cwd": str(tmp_path), "wait_s": 1}))
    assert ut.read_status(legacy)["status"] == "abandoned"  # fenced then abandoned (was "failed")
    assert json.loads((legacy / "status.json").read_text())["status"] == "abandoned"
    st = ut.read_status(windowed)
    assert st["status"] == "withdrawn" and st["reason"] == "expired after 120 min; ask again if still needed"


def test_withdraw_never_signals_legacy_pid_only_files(tmp_path, monkeypatch, victim):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    (job / "opened").write_text(f"{victim.pid}\n")
    (job / "cmd.pgid").write_text(f"{victim.pid}\n")
    ut.withdraw_job(job, "gone")
    time.sleep(0.3)
    assert victim.poll() is None, "a PID-only (unverified) process was signalled"


def test_withdraw_never_signals_pid_whose_start_time_differs(tmp_path, monkeypatch, victim):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    stale = "Mon Jan  1 00:00:00 2001"
    (job / "runners").write_text(f"{victim.pid} {stale}\n")
    (job / "opened").write_text(f"{victim.pid}\n")
    (job / "cmd.pgid").write_text(f"{victim.pid} {stale}\n")
    ut.withdraw_job(job, "gone")
    time.sleep(0.3)
    assert victim.poll() is None, "a reused pid (start time mismatch) was signalled"


def test_withdraw_signals_verified_command_group(tmp_path, monkeypatch, victim):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    (job / "cmd.pgid").write_text(f"{victim.pid} {ut._proc_start(victim.pid)}\n")
    ut.withdraw_job(job, "gone")
    assert victim.wait(5) is not None


@pytest.mark.parametrize("end", ["withdraw", "abandon"])
def test_status_json_reads_back_terminal_after_kill(tmp_path, monkeypatch, end):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    # the runner passed its gate just before the final gate was taken and writes "running" during the kill
    monkeypatch.setattr(ut, "_kill_command", lambda j, secs=3.0: (j / "status.json").write_text('{"status":"running"}'))
    st = ut.withdraw_job(job, "gone") if end == "withdraw" else ut.mark_abandoned(job, "window closed")
    on_disk = json.loads((job / "status.json").read_text())
    assert on_disk["status"] == st["status"] and on_disk["status"] in ("withdrawn", "abandoned")


def test_one_watchdog_per_job(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    cmd = [sys.executable, str(Path(ut.__file__)), "--watchdog", str(job), "30", "0.2"]
    first = subprocess.Popen(cmd, stderr=subprocess.PIPE)
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not (job / "watchdog.lock" / "owner").exists():
            time.sleep(0.05)
        second = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        assert second.returncode == 0 and "already watched" in second.stderr
        assert first.poll() is None
        ut.withdraw_job(job, "done")
        assert first.wait(10) == 0
        assert not (job / "watchdog.lock").exists()  # released on exit
    finally:
        first.kill()


def test_watchdog_crash_is_logged_not_swallowed(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    (job / "meta.json").write_text("[1, 2]")  # corrupt: not an object
    r = subprocess.run([sys.executable, str(Path(ut.__file__)), "--watchdog", str(job), "2", "0.2"],
                       capture_output=True, text=True, timeout=20)
    assert r.returncode != 0 and "Traceback" in r.stderr


def test_spawn_failure_is_logged(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))

    def boom(*a, **k):
        raise OSError("no python here")
    monkeypatch.setattr(ut.subprocess, "Popen", boom)
    _REAL_SPAWN(job)
    assert "no python here" in (job / "watchdog.log").read_text()


def test_spawned_watchdog_logs_to_job(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    (job / "meta.json").write_text("[1, 2]")
    _REAL_SPAWN(job)
    deadline = time.time() + 15
    while time.time() < deadline and "Traceback" not in ((job / "watchdog.log").read_text()
                                                         if (job / "watchdog.log").exists() else ""):
        time.sleep(0.1)
    assert "Traceback" in (job / "watchdog.log").read_text()


def test_board_check_refuses_unreadable_local_board(tmp_path):
    db = tmp_path / "kanban.db"
    before = b"not a sqlite file"
    db.write_bytes(before)
    with pytest.raises(RuntimeError, match="retired"):
        ut._board_check({"task_id": "t_card", "db": str(db)}, time.time())
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]


@needs_bsd_script
def test_runner_starts_one_watchdog_before_the_command(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_USER_TERMINAL_RUNNER_WATCHDOG", raising=False)
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("", "r", str(tmp_path))  # create_job() direct: no handle() spawn
    (job / "cmd.sh").write_text(f"[ -d {job}/watchdog.lock ] && cat {job}/watchdog.lock/owner > {tmp_path}/seen\n")
    try:
        _drive(job, ["\n"])
        seen = (tmp_path / "seen").read_text().split() if (tmp_path / "seen").exists() else []
        assert seen and seen[0].isdigit(), "no watchdog held the job when its command ran"
    finally:
        for line in [(job / "watchdog.lock" / "owner")]:
            try:
                os.kill(int(line.read_text().split()[0]), 9)
            except (OSError, ValueError, IndexError):
                pass


def test_unstarted_job_past_grace_is_fenced_then_abandoned_not_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    _age(job, ut.LAUNCH_GRACE_S + 5)
    st = ut.watch_once(job, {})
    assert st["status"] == "abandoned" and "nothing ran" in st["reason"]
    assert (job / "start.lock" / "owner").read_text().split()[0] == "fence"  # a late window refuses
    assert json.loads((job / "status.json").read_text())["status"] == "abandoned"
    assert ut.wait_for(job, 0)["ok"] is False


@needs_bsd_script
def test_late_window_after_fence_never_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    ran = tmp_path / "ran"
    job = ut.create_job(f"touch {ran}", "r", str(tmp_path))
    _age(job, ut.LAUNCH_GRACE_S + 5)
    assert ut.watch_once(job, {})["status"] == "abandoned"
    screen = _drive(job, [])
    assert not ran.exists()
    assert b"Hermes already gave up" in screen
    assert ut.read_status(job)["status"] == "abandoned"


def test_opener_error_still_reports_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))

    def boom(job):
        raise ut.OpenFailed("osascript exited 1: nope")
    monkeypatch.setattr(ut, "open_window", boom)
    res = json.loads(ut.handle({"command": "echo hi", "cwd": str(tmp_path), "wait_s": 1}))
    assert res["status"] == "failed" and "nope" in res["error"]  # the real opener error, not "abandoned"


def test_legacy_stale_2e0275_shape_becomes_abandoned(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    legacy = _legacy_job(tmp_path, 7 * 3600)  # waiting_for_user, no opened/start.lock/owner, older than max age
    monkeypatch.setattr(ut, "open_window", lambda job: "Terminal")
    ut.handle({"command": "echo new", "cwd": str(tmp_path), "wait_s": 1})  # any call sweeps
    st = ut.read_status(legacy)
    assert st["status"] == "abandoned", st
    assert (legacy / "start.lock").is_dir()


def test_dead_runner_is_abandoned_before_owner_or_expiry(tmp_path, monkeypatch):
    board = Board(tmp_path)
    job = board.job(ut, monkeypatch)
    board.status = "done"  # the card is finished AND the job is past max age
    _age(job, 7 * 3600)
    p = subprocess.Popen(["true"])
    p.wait()
    (job / "runners").write_text(f"{p.pid} Mon Jan  1 00:00:00 2001\n")
    (job / "opened").write_text(f"{p.pid}\n")
    (job / "start.lock").mkdir()
    (job / "start.lock" / "owner").write_text(f"runner {p.pid}\n")
    (job / "status.json").write_text(json.dumps({"status": "running"}))
    st = ut.watch_once(job, {})
    assert st["status"] == "abandoned", st


@needs_bsd_script
def test_runner_and_python_identities_match_across_locale_and_tz(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setenv("TZ", "America/Los_Angeles")  # the Hermes process
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    job = ut.create_job("sleep 4", "r", str(tmp_path))
    pid, fd = pty.fork()
    if pid == 0:  # the terminal window: another zone and locale
        os.environ.update({"SHELL": "/bin/bash", "TZ": "Asia/Kolkata", "LC_ALL": "fr_FR.UTF-8", "LANG": "fr_FR.UTF-8"})
        os.execv("/bin/bash", ["/bin/bash", str(job / "runner.sh"), str(job)])
    try:
        deadline = time.time() + 15
        while time.time() < deadline and not (job / "cmd.pgid").exists():
            if select.select([fd], [], [], 0.1)[0]:
                os.read(fd, 4096)
        runners = ut.runner_idents(job)
        assert runners and all(ut._same_process(p, s) for p, s in runners.items()), (runners, ut._proc_start(pid))
        ident = ut._cmd_ident(job)
        assert ident and ut._same_process(*ident), (ident, ut._proc_start(ident[0]) if ident else None)
        assert ut.watch_once(job, {}) is None  # a live runner is never judged dead
    finally:
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        ident = ut._cmd_ident(job)
        if ident:
            subprocess.run(["pkill", "-9", "-g", str(ident[0])], check=False)


@pytest.mark.parametrize("name", ["plain.db", "we?ird#file %41.db"])
def test_local_board_check_never_opens_sqlite(tmp_path, monkeypatch, name):
    import sqlite3
    db = _board(tmp_path, "done").rename(tmp_path / name)
    before = db.read_bytes()
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("attempted a SQLite open"))
    with pytest.raises(RuntimeError, match="retired"):
        ut._board_check({"task_id": "t_card", "db": str(db)}, time.time())
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]


def test_retired_ro_connect_never_opens_or_creates(tmp_path, monkeypatch):
    import sqlite3
    db = _board(tmp_path, "done")
    before = db.read_bytes()
    missing = tmp_path / "nope.db"
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("attempted a SQLite open"))
    for path in (db, missing):
        with pytest.raises(RuntimeError, match="retired"):
            ut._ro_connect(path)
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]
