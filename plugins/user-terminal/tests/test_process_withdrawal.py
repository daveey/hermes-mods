"""Regression tests for process withdrawal."""

from cp_lifecycle_fixture import Board, run_id
import json
import os
import pytest
import subprocess
import sys
import threading
import time

from user_terminal_test_support import (
    _STUBBORN,
    _age,
    _board,
    _confirm_env,
    _fake_legacy_runner,
    _killpg_quiet,
    _legacy_job,
    _proc_gone,
    _reap_fake_runners,
    _wait_pid_file,
    ut,
    victim,
)


def test_withdraw_without_command_does_not_wait(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    t = time.time()
    assert ut.withdraw_job(job, "gone")["status"] == "withdrawn"
    assert time.time() - t < 1.0  # no cmd.pgid after the final gate: no command can still be launching


def test_withdraw_escalates_to_sigkill_for_verified_group(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    p = subprocess.Popen(["/bin/bash", "-c", "trap '' TERM; while :; do sleep 0.1; done"], start_new_session=True)
    try:
        time.sleep(0.3)
        (job / "cmd.pgid").write_text(f"{p.pid} {ut._proc_start(p.pid)}\n")
        ut.withdraw_job(job, "gone")
        assert p.wait(5) == -9
    finally:
        try:
            os.killpg(p.pid, 9)
        except (ProcessLookupError, PermissionError):  # already gone (macOS reports EPERM for a reaped group)
            pass


def test_withdraw_kills_term_ignoring_member_after_leader_dies_on_term(tmp_path, monkeypatch):
    """(a) the session leader exits on SIGTERM, a group member ignores it: the member must not survive."""
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    pidf = tmp_path / "member.pid"
    p = subprocess.Popen(["/bin/bash", "-c", f"/bin/bash -c \"{_STUBBORN}\" & echo $! > {pidf}; wait"],
                         start_new_session=True)
    # Reap the leader the moment it exits, as script(1) does for its child: an unreaped zombie leader still
    # "verifies" and would hide the bug.
    reaper = threading.Thread(target=p.wait, daemon=True)
    reaper.start()
    try:
        member = _wait_pid_file(pidf)
        time.sleep(0.3)
        (job / "cmd.pgid").write_text(f"{p.pid} {ut._proc_start(p.pid)}\n")
        assert os.getpgid(member) == p.pid
        assert ut.withdraw_job(job, "gone")["status"] == "withdrawn"
        reaper.join(5)
        assert p.returncode == -15  # the leader died of the SIGTERM
        assert _proc_gone(member, 5.0), "TERM-ignoring group member survived the withdrawal"
    finally:
        _killpg_quiet(p.pid)


def test_withdraw_kills_member_when_leader_already_exited(tmp_path, monkeypatch):
    """(b) the leader exited before the withdrawal while a member lives on in its group."""
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    pidf = tmp_path / "member.pid"
    p = subprocess.Popen(["/bin/bash", "-c", f"/bin/bash -c \"{_STUBBORN}\" & echo $! > {pidf}; sleep 0.5"],
                         start_new_session=True)
    try:
        member = _wait_pid_file(pidf)
        (job / "cmd.pgid").write_text(f"{p.pid} {ut._proc_start(p.pid)}\n")
        p.wait(5)  # leader exited and reaped: its identity no longer verifies
        assert not ut._same_process(p.pid, (job / "cmd.pgid").read_text().split(None, 1)[1].strip())
        assert ut._pid_alive(member) and os.getpgid(member) == p.pid
        assert ut.withdraw_job(job, "gone")["status"] == "withdrawn"
        assert _proc_gone(member, 5.0), "group member survived a withdrawal after its leader had exited"
    finally:
        _killpg_quiet(p.pid)


def test_kill_command_leaderless_group_needs_every_member_verified(tmp_path, monkeypatch):
    """Leader gone: the group is signalled only when every live member is in the recorded session and started at
    or after the recorded leader; otherwise (pid/pgid reuse) nothing is signalled."""
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    leader_start = "Sun Nov  1 07:08:54 2026"
    (job / "cmd.pgid").write_text(f"424242 {leader_start}\n")
    monkeypatch.setattr(ut, "_same_process", lambda pid, lstart: False)
    starts = {"later": "Sun Nov  1 07:08:55 2026", "same": "Sun Nov  1 07:08:54 2026",
              "earlier": "Sun Nov  1 07:08:53 2026"}
    cases = [
        ([(501, 424242, "later"), (502, 424242, "same")], True),
        ([(501, 424242, "later"), (502, 999, "later")], False),   # other session: not our group
        ([(501, 424242, "later"), (502, 424242, "earlier")], False),  # born before the leader: reused pgid
        ([], False),
    ]
    for members, expect in cases:
        sent = []
        monkeypatch.setattr(ut, "_group_members", lambda pg, m=members: [pid for pid, _, _ in m] if pg == 424242
                            else [])
        monkeypatch.setattr(ut.os, "getsid", lambda pid, m=members: {p: s for p, s, _ in m}[pid])
        monkeypatch.setattr(ut, "_proc_start", lambda pid, inherit=False, m=members:
                            starts[{p: k for p, _, k in m}[pid]])
        monkeypatch.setattr(ut.os, "killpg", lambda pg, sig: sent.append((pg, sig)))
        ut._kill_command(job, 0.2)
        assert bool(sent) is expect, (members, sent)
        assert all(pg == 424242 for pg, _ in sent)
    sent = []  # the leader pid is alive but not the recorded leader (reused): never signalled
    monkeypatch.setattr(ut, "_pid_alive", lambda pid: pid == 424242)
    monkeypatch.setattr(ut, "_group_members", lambda pg: [501])
    monkeypatch.setattr(ut.os, "getsid", lambda pid: 424242)
    monkeypatch.setattr(ut, "_proc_start", lambda pid, inherit=False: starts["later"])
    ut._kill_command(job, 0.2)
    assert sent == []


def test_kill_command_never_signals_own_group(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hi", "r", str(tmp_path))
    me = os.getpgrp()
    (job / "cmd.pgid").write_text(f"{me} {ut._proc_start(me)}\n")
    sent = []
    monkeypatch.setattr(ut.os, "killpg", lambda pg, sig: sent.append((pg, sig)))
    ut._kill_command(job, 0.3)
    assert sent == []


def test_withdraw_live_legacy_runner_is_unsupported_not_withdrawn(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = _legacy_job(tmp_path, 60)
    (job / "status.json").write_text(json.dumps({"status": "running"}))
    p = _fake_legacy_runner(job)
    try:
        time.sleep(0.3)
        res = json.loads(ut.handle({"action": "withdraw", "job_id": job.name, "reason": "card done"}))
        assert res["ok"] is False and res["status"] == "running" and "legacy" in res["error"], res
        assert not (job / "withdraw").exists() and not (job / "final.lock").exists()
        _age(job, 7 * 3600)  # past max age: still must not claim withdrawn while the old window lives
        assert ut.watch_once(job, {}) is None or ut.read_status(job)["status"] == "running"
        assert ut.read_status(job)["status"] == "running"
    finally:
        os.killpg(p.pid, 9)
        p.wait()
    st = ut.watch_once(job, {})  # the old window is gone: abandoned
    assert st and st["status"] == "abandoned", st


def test_unblock_before_request_is_excluded_by_cp_cursor(tmp_path, monkeypatch):
    board = Board(tmp_path)
    board.unblock(ago=-1)  # timestamp later than the request, but in its acknowledged cut
    job = board.job(ut, monkeypatch)
    assert ut.read_attachment(job)["event_cursor"] == 2
    assert ut.watch_once(job, {}) is None
    board.unblock(ago=11 * 60)  # older timestamp, but a new event ID
    st = ut.watch_once(job, {})
    assert st["status"] == "withdrawn" and "unblocked" in st["reason"]


def test_legacy_card_attachment_and_watch_refuse_without_mutation(tmp_path, monkeypatch):
    import sqlite3
    db = _board(tmp_path, "done")
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    monkeypatch.setitem(sys.modules, "persistence_assembly", None)  # explicitly local profile
    job = ut.create_job("true", "", str(tmp_path))
    meta = json.loads((job / "meta.json").read_text())
    meta.update(owner={"kind": "card", "task_id": "t_card", "run_id": 7, "board": "default"},
                board_db=str(db), board_event_cursor=1)
    (job / "meta.json").write_text(json.dumps(meta))
    (job / "opened").write_text(f"{os.getpid()}\n")
    # A prior watchdog created the serialization inode, not a policy decision.
    (job / "attachment.guard").touch()
    before = {p.name: p.read_bytes() for p in job.iterdir()}
    db_before = db.read_bytes()
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("opened retired local board"))
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_card")
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", "8")
    result = ut.attach_job(job)
    assert result["attached"] is False and "retired" in result["why"]
    assert {p.name: p.read_bytes() for p in job.iterdir()} == before
    with pytest.raises(RuntimeError, match="retired"):
        ut.watch_once(job, {})
    assert {p.name: p.read_bytes() for p in job.iterdir()} == before
    assert db.read_bytes() == db_before


def test_legacy_owner_without_cursor_cannot_use_timestamp_fallback(tmp_path):
    db = _board(tmp_path)
    before = db.read_bytes()
    owner = {"kind": "card", "task_id": "t_card", "db": str(db)}
    with pytest.raises(RuntimeError, match="retired"):
        ut._board_check(owner, time.time() - 1200)
    assert db.read_bytes() == before


def test_identity_recorded_by_pre_fix_runner_still_verifies(tmp_path, monkeypatch, victim):
    # A window started before runner.sh pinned LC_ALL=C TZ=UTC recorded lstart in its own locale/zone; that live
    # runner must not read as dead (abandoned) after the upgrade. A different start time still never matches.
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    old = " ".join(subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(victim.pid)], capture_output=True,
                                  text=True).stdout.split())
    assert old and old != ut._proc_start(victim.pid)
    assert ut._same_process(victim.pid, old)
    assert not ut._same_process(victim.pid, "Mon Jan  1 00:00:00 2001")
