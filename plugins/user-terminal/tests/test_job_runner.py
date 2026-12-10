"""Regression tests for job runner."""

import json
import os
import pty
import pytest
import select
import sys
import time

from user_terminal_test_support import (
    _confirm_env,
    _drive,
    _reap_fake_runners,
    needs_bsd_script,
    ut,
)


@needs_bsd_script
def test_default_runs_without_asking(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setattr(ut, "confirm_mode", lambda: "off")
    job = ut.create_job("echo hello-from-job; exit 3", "testing", str(tmp_path))
    assert not (job / "confirm").exists()
    screen = _drive(job, ["\n"])
    assert b"Run it?" not in screen and b"Ctrl-C cancels" in screen
    res = ut.wait_for(job, 1)
    assert res["status"] == "ran" and res["exit_code"] == 3
    assert "hello-from-job" in res["output"]


@pytest.mark.parametrize("env,mode", [("", "off"), ("off", "off"), ("remote", "remote"), ("all", "all"),
                                      ("1", "all"), ("bogus", "off")])
def test_confirm_mode_env(monkeypatch, env, mode):
    monkeypatch.setenv("HERMES_USER_TERMINAL_CONFIRM", env)
    monkeypatch.setitem(sys.modules, "hermes_cli", None)  # no config -> env only
    assert ut.confirm_mode() == mode


@pytest.mark.parametrize("mode,origin,asks", [("off", None, False), ("off", {"gateway": "g"}, False),
                                              ("remote", None, False), ("remote", {"gateway": "g"}, True),
                                              ("all", None, True)])
def test_confirm_file_follows_mode(tmp_path, monkeypatch, mode, origin, asks):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setattr(ut, "confirm_mode", lambda: mode)
    assert (ut.create_job("true", "", str(tmp_path), origin) / "confirm").exists() is asks


@needs_bsd_script
def test_confirm_runs_and_captures(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("echo hello-from-job; exit 3", "testing", str(tmp_path), confirm=True)
    _drive(job, ["y\n", "\n"])
    res = ut.wait_for(job, 1)
    assert res["status"] == "ran" and res["exit_code"] == 3
    assert "hello-from-job" in res["output"]


def test_decline(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("touch SHOULD_NOT_EXIST", "", str(tmp_path), confirm=True)
    _drive(job, ["n\n"])
    res = ut.wait_for(job, 1)
    assert res["status"] == "declined"
    assert not (tmp_path / "SHOULD_NOT_EXIST").exists()


def test_pending_then_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("true", "", str(tmp_path))
    res = ut.wait_for(job, 1)
    assert res["status"] == "pending" and res["job_id"] == job.name
    (job / "status.json").write_text(json.dumps({"status": "ran", "exit_code": 0}))
    out = json.loads(ut.handle({"job_id": job.name, "wait_s": 1}))
    assert out["status"] == "ran"


@needs_bsd_script
def test_withdrawn_close_prompt_ignores_late_notification(tmp_path, monkeypatch):
    """A kill notification arriving after script exited must not start a second close prompt."""
    import signal
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("true", "test", str(tmp_path))
    (job / "withdraw").write_text("already stopped")
    pid, fd = pty.fork()
    if pid == 0:
        os.execv("/bin/bash", ["/bin/bash", str(job / "runner.sh"), str(job)])
    buf = b""
    reaped = False
    try:
        end = time.monotonic() + 10
        while b"Press Enter" not in buf and time.monotonic() < end:
            if select.select([fd], [], [], .1)[0]:
                buf += os.read(fd, 4096)
        assert b"Press Enter" in buf
        os.kill(pid, signal.SIGUSR1)
        end = time.monotonic() + .5
        while time.monotonic() < end:
            if select.select([fd], [], [], .05)[0]:
                buf += os.read(fd, 4096)
        assert buf.count(b"Hermes withdrew this request:") == 1
        os.write(fd, b"\n")
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if select.select([fd], [], [], .05)[0]:
                try:
                    buf += os.read(fd, 4096)
                except OSError:
                    pass
            if os.waitpid(pid, os.WNOHANG)[0]:
                reaped = True
                break
            time.sleep(.05)
        assert reaped, "one Enter must close the window"
    finally:
        if not reaped:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        os.close(fd)


def test_clean_output_strips_ansi():
    assert ut.clean_output("\x1b[31mred\x1b[0m\r\nprogress 10%\rprogress 100%\n") == "red\nprogress 100%"
