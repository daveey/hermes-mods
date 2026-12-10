"""Regression tests for window ops."""

from pathlib import Path
import json
import os
import pytest
import subprocess
import sys
import threading
import time

from user_terminal_test_support import (
    FakeCourier,
    ORIGIN,
    _all_openers_fail,
    _assert_failed_status,
    _beat,
    _confirm_env,
    _drive,
    _finish,
    _only_job,
    _openers,
    _osa_timeout,
    _read_until,
    _reap_fake_runners,
    _simulate_runner_started,
    _spawn_runner,
    _timeout_after,
    _wait_status,
    needs_bsd_script,
    remote,
    ut,
    worker,
)


def test_terminal_order_prefers_iterm(monkeypatch):
    monkeypatch.delenv("HERMES_USER_TERMINAL", raising=False)
    monkeypatch.setattr(ut, "_has_iterm", lambda: True)
    assert ut.terminal_order()[:2] == ["iterm", "terminal"]
    monkeypatch.setattr(ut, "_has_iterm", lambda: False)
    assert ut.terminal_order()[0] == "terminal"
    monkeypatch.setenv("HERMES_USER_TERMINAL", "cmux")
    if ut.CMUX_BIN.exists():
        assert ut.terminal_order()[0] == "cmux"


def test_sudo_failure_hint_replaces_core_tip():
    out = "x\nsudo: a password is required\n\n\n💡 Tip: To enable sudo over messaging, add SUDO_PASSWORD to ~/.hermes/.env on the agent machine."
    new = ut.transform_terminal_output(command="sudo ls", output=out, returncode=1)
    assert "SUDO_PASSWORD to" not in new and "run_in_user_terminal" in new
    assert new.startswith("x\nsudo: a password is required")
    assert ut.transform_terminal_output(command="sudo ls", output=new) is None  # idempotent
    assert ut.transform_terminal_output(command="ls", output="ok") is None


@pytest.mark.parametrize("out", [
    "daveey@desk.local: Permission denied (publickey,password,keyboard-interactive).",
    "Permission denied (publickey,keyboard-interactive).",
    # nested: laptop -> hop -> host, the inner ssh's failure arrives on its own line
    "Warning: Permanently added 'desk.local' (ED25519) to the list of known hosts.\r\n"
    "you@desk.local: Permission denied (publickey,password,keyboard-interactive).\nexit 255",
    "Enter passphrase for key '/Users/you/.ssh/id_ed25519':",
    "you@desk.local's password: ",
    "/usr/bin/ssh-copy-id: ERROR: Permission denied (publickey).",
])
def test_ssh_password_auth_gets_ssh_copy_id_hint(out):
    new = ut.transform_terminal_output(command="ssh -o BatchMode=yes desk.local true", output=out)
    assert new and "run_in_user_terminal" in new and "ssh-copy-id -i ~/.ssh/id_ed25519.pub" in new
    assert "hand it back" in new
    assert ut.transform_terminal_output(command="ssh x", output=new) is None  # idempotent


@pytest.mark.parametrize("out", [
    "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
    "security: SecKeychainUnlock: User interaction is not allowed.",
])
def test_git_https_and_keychain_get_hint(out):
    new = ut.transform_terminal_output(command="git pull", output=out)
    assert new and "run_in_user_terminal" in new and "ssh-copy-id" not in new


@pytest.mark.parametrize("out", [
    "Permission denied (publickey).",                         # key-only server: a password can't help
    "73 sudo: a password is required",                        # a log/grep that mentions it, not sudo itself
    "grep: Permission denied (publickey,password) appears in auth.log",
    "ok",
])
def test_no_hint_for_mentions_or_key_only_servers(out):
    assert ut.transform_terminal_output(command="x", output=out) is None


@pytest.mark.parametrize("which", ["cmux", "terminal", "iterm"])
@pytest.mark.requires_core
def test_launchers_pass_scrubbed_env(worker, monkeypatch, which):
    calls, job = worker
    monkeypatch.setattr(ut, "terminal_order", lambda: [which])
    ut.open_window(job)
    assert calls
    for argv, kw in calls:
        env = kw.get("env")
        assert env is not None, argv
        assert "HERMES_KANBAN_TASK" not in env and "HERMES_KANBAN_RUN_ID" not in env
        assert "HERMES_KANBAN_WORKER_TASK" not in env


@pytest.mark.requires_core
def test_cmux_command_unsets_identity_first(worker, monkeypatch):
    calls, job = worker
    monkeypatch.setattr(ut, "terminal_order", lambda: ["cmux"])
    ut.open_window(job)
    cmd = next(a for a, _ in calls if "new-workspace" in a)[-1]
    import shlex
    from hermes_cli.plugin_runtime import interactive_launch_argv
    assert shlex.split(cmd.removesuffix('; exit')) == interactive_launch_argv(
        ['/bin/bash', str(job / 'runner.sh'), str(job)])


@pytest.mark.requires_core
def test_terminal_app_command_unsets_identity_first(worker, monkeypatch):
    calls, job = worker
    monkeypatch.setattr(ut, "terminal_order", lambda: ["terminal"])
    ut.open_window(job)
    script = calls[0][0][2]
    assert "do script \"env python3 -I -c " in script
    assert "HERMES_CONTROL_PLANE_" in script and 'runner.sh' in script


@pytest.mark.requires_core
def test_iterm_command_env_unsets_identity(worker, monkeypatch):
    calls, job = worker
    monkeypatch.setattr(ut, "terminal_order", lambda: ["iterm"])
    ut.open_window(job)
    script = calls[0][0][2]
    pre = script.split("runner.sh")[0]
    assert "env python3 -I -c " in pre and "HERMES_CONTROL_PLANE_" in pre


def test_handle_all_openers_fail_persists_failed_and_resume_returns_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    _all_openers_fail(monkeypatch)
    t = time.time()
    out = json.loads(ut.handle({"command": "true", "cwd": str(tmp_path), "wait_s": 3}))
    assert time.time() - t < 1.5
    job = _only_job(tmp_path / "jobs")
    _assert_failed_status(job, "iterm refused", "terminal refused")  # on disk first: not left waiting_for_user
    assert out["ok"] is False and out["status"] == "failed" and out["job_id"] == job.name, out
    assert "iterm refused" in out["error"] and "terminal refused" in out["error"]
    t = time.time()
    again = json.loads(ut.handle({"job_id": job.name, "wait_s": 3}))  # resume: no 3 s wait on a dead job
    assert time.time() - t < 1.5
    assert again["ok"] is False and again["status"] == "failed" and again["job_id"] == job.name
    assert "iterm refused" in again["error"]


def test_start_relayed_all_openers_fail_persists_failed_and_status_returns_at_once(remote, monkeypatch, tmp_path):
    _, mac = remote
    _all_openers_fail(monkeypatch)
    res = ut.start_relayed("true", "why", str(tmp_path), ORIGIN)
    job = _only_job(mac)
    _assert_failed_status(job, "terminal refused")  # on disk first: not left waiting_for_user
    assert res["ok"] is False and res["status"] == "failed" and res["job_id"] == job.name, res
    assert "on the Mac" in res["error"] and "terminal refused" in res["error"]
    t = time.time()
    st = ut.relayed_status(job.name, "nous-1", 3)  # the courier's resume path
    assert time.time() - t < 1.5
    assert st["ok"] is False and st["status"] == "failed" and st["job_id"] == job.name


def test_wait_for_treats_failed_as_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("true", "", str(tmp_path))
    ut.fail_job(job, "x broke")
    t = time.time()
    res = ut.wait_for(job, 3)
    assert time.time() - t < 1.5
    assert res == {**res, "ok": False, "status": "failed", "error": "x broke", "job_id": job.name}
    assert "note" in res and "pending" not in res["note"]


def test_fail_job_writes_atomically(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("true", "", str(tmp_path))
    seen = []
    real = ut.os.replace
    monkeypatch.setattr(ut.os, "replace", lambda a, b: (seen.append((Path(a).parent, Path(b).name)), real(a, b)))
    ut.fail_job(job, "e")
    assert seen == [(job, "status.json")]


@needs_bsd_script
def test_runner_refuses_a_job_already_marked_failed(tmp_path, monkeypatch):
    """A window that opens late (osascript timed out, then the user approved Automation) must not run a job the
    agent was already told failed: it would run twice if the agent retried."""
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    marker = tmp_path / "RAN"
    job = ut.create_job(f"touch {marker}", "", str(tmp_path))
    ut.fail_job(job, "timed out")
    screen = _drive(job, [], timeout=5)
    assert not marker.exists() and b"not running it" in screen
    assert ut.read_status(job)["status"] == "failed"


def test_remote_round_trip_reports_mac_open_failure(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    _all_openers_fail(monkeypatch)
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    try:
        out = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 5}))
    finally:
        c.stop.set()
    job = _only_job(mac)
    _assert_failed_status(job, "terminal refused")
    assert out["ok"] is False and out["status"] == "failed" and out["job_id"] == job.name, out


def test_osascript_timeout_names_responsible_process(tmp_path, monkeypatch):
    _osa_timeout(monkeypatch)
    monkeypatch.setattr(ut, "_responsible_pid", lambda pid: 4242)
    monkeypatch.setattr(ut, "_proc_info", lambda pid: {4242: (1, "/Applications/Example Host.app/Contents/MacOS/Example Host"),
                                                       ut.os.getpid(): (777, "python3"),
                                                       777: (4242, "zsh")}.get(pid))
    monkeypatch.setattr(ut, "terminal_order", lambda: ["terminal"])
    job = tmp_path / "job"
    job.mkdir()
    with pytest.raises(RuntimeError) as ei:
        ut.open_window(job)
    msg = str(ei.value)
    assert "osascript timed out after 20s" in msg
    assert "TCC responsible process: Example Host (pid 4242" in msg and "responsibility_get_pid_responsible_for_pid" in msg
    assert "not definitive" in msg and "zsh" in msg  # ancestry is shown, but labelled as not the TCC answer
    assert "tell application" not in msg  # the AppleScript body is not dumped into the error


def test_osascript_timeout_responsible_unknown_is_labelled(tmp_path, monkeypatch):
    _osa_timeout(monkeypatch)
    monkeypatch.setattr(ut, "_responsible_pid", lambda pid: None)
    monkeypatch.setattr(ut, "_proc_info", lambda pid: None)
    monkeypatch.setattr(ut, "terminal_order", lambda: ["iterm"])
    job = tmp_path / "job"
    job.mkdir()
    with pytest.raises(RuntimeError) as ei:
        ut.open_window(job)
    msg = str(ei.value)
    assert "iterm: osascript timed out" in msg and "TCC responsible process: unknown" in msg


def test_osascript_timeout_persists_diagnosis_while_awaiting_consent(tmp_path, monkeypatch):
    """A timeout is a pending consent prompt, not a failure (defect agent-2469206a31): the job waits
    awaiting_consent with the diagnosis on disk; tests/test_awaiting_consent.py covers retry, expiry and errors."""
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    _osa_timeout(monkeypatch)
    monkeypatch.setattr(ut, "_responsible_pid", lambda pid: 4242)
    monkeypatch.setattr(ut, "_proc_info", lambda pid: (1, "/x/Example Host") if pid == 4242 else None)
    monkeypatch.setattr(ut, "terminal_order", lambda: ["terminal"])
    monkeypatch.setattr(ut, "spawn_watchdog", lambda job: None)
    out = json.loads(ut.handle({"command": "true", "cwd": str(tmp_path), "wait_s": 3}))
    job = _only_job(tmp_path / "jobs")
    rec = ut.read_consent(job)
    assert out["status"] == "awaiting_consent" and "osascript timed out" in out["consent_error"], out
    assert ut.read_status(job)["status"] == "waiting_for_user" and not (job / "start.lock").exists()
    assert rec["diagnosis"]["responsible_process"]["name"] == "Example Host"
    assert rec["diagnosis"]["responsible_process"]["source"] == "responsibility_get_pid_responsible_for_pid"
    ut.withdraw_job(job, "test over")


def test_osascript_error_includes_stderr(tmp_path, monkeypatch):
    def fake_run(argv, **kw):
        raise subprocess.CalledProcessError(1, argv, output="", stderr="execution error: Not authorized to send Apple events to Terminal. (-1743)")
    monkeypatch.setattr(ut.subprocess, "run", fake_run)
    monkeypatch.setattr(ut, "terminal_order", lambda: ["terminal"])
    job = tmp_path / "job"
    job.mkdir()
    with pytest.raises(RuntimeError) as ei:
        ut.open_window(job)
    assert "-1743" in str(ei.value)


def test_responsible_pid_lookup_is_real_or_none():
    """Bounded real OS read (no window): a pid on macOS, None where the call does not exist."""
    r = ut._responsible_pid(os.getpid())
    assert r is None or (isinstance(r, int) and r > 0)
    if sys.platform == "darwin":
        assert r is not None and ut._proc_info(r) is not None


@pytest.mark.parametrize("status", ["running", "ran"])
def test_handle_opener_raises_after_runner_started_preserves_status_and_no_fallback(tmp_path, monkeypatch, status):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    calls = _openers(monkeypatch, _timeout_after(status))
    out = json.loads(ut.handle({"command": "true", "cwd": str(tmp_path), "wait_s": 1}))
    job = _only_job(tmp_path / "jobs")
    assert calls == []  # no second opener once a runner holds the gate
    assert ut.read_status(job)["status"] == status  # not overwritten with failed
    assert out["ok"] is True and out["status"] == status and out["terminal"] == "iTerm", out
    assert "osascript timed out" in out["opener_warning"]
    assert "nothing ran" not in json.dumps(out)
    again = json.loads(ut.handle({"job_id": job.name, "wait_s": 1}))  # resume path
    assert again["ok"] is True and again["status"] == status


@pytest.mark.parametrize("status", ["running", "ran"])
def test_start_relayed_opener_raises_after_runner_started_preserves_status(remote, monkeypatch, tmp_path, status):
    _, mac = remote
    calls = _openers(monkeypatch, _timeout_after(status))
    res = ut.start_relayed("true", "why", str(tmp_path), ORIGIN)
    job = _only_job(mac)
    assert calls == [] and ut.read_status(job)["status"] == status
    assert res["ok"] is True and res["job_id"] == job.name and res["status"] == status, res
    st = ut.relayed_status(job.name, "nous-1", 1)  # the courier's resume path
    assert st["ok"] is True and st["status"] == status and "osascript timed out" in st["opener_warning"]


def test_opener_raises_then_window_appears_within_grace_stops_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(ut, "OPEN_GRACE_S", 2.0, raising=False)

    def late(job):  # osascript gave up, but the window shows up a moment later
        threading.Timer(0.3, lambda: (job / "opened").write_text("1\n")).start()
        raise ut.OpenFailed("osascript timed out after 20s.")
    calls = _openers(monkeypatch, late)
    out = json.loads(ut.handle({"command": "true", "cwd": str(tmp_path), "wait_s": 1}))
    job = _only_job(tmp_path / "jobs")
    assert calls == [] and out["ok"] is True and out["status"] == "pending", out
    assert ut.read_status(job)["status"] == "waiting_for_user" and not (job / "start.lock").exists()


def test_all_openers_fail_takes_the_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    _all_openers_fail(monkeypatch)
    out = json.loads(ut.handle({"command": "true", "cwd": str(tmp_path), "wait_s": 1}))
    job = _only_job(tmp_path / "jobs")
    _assert_failed_status(job, "iterm refused", "terminal refused")
    assert (job / "start.lock").is_dir() and "fail_job" in (job / "start.lock" / "owner").read_text()
    assert out["ok"] is False and out["status"] == "failed" and "nothing ran" in out["note"]


@pytest.mark.parametrize("status", ["running", "ran", "declined"])
def test_fail_job_never_overwrites_a_started_or_decided_job(tmp_path, monkeypatch, status):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("true", "", str(tmp_path))
    if status == "declined":
        (job / "start.lock").mkdir()
        (job / "status.json").write_text(json.dumps({"status": "declined"}))
    else:
        _simulate_runner_started(job, status)
    st = ut.fail_job(job, "late error")
    assert st["status"] == status and ut.read_status(job)["status"] == status
    assert "late error" not in json.dumps(ut.read_status(job))


@needs_bsd_script
def test_real_runner_started_then_opener_raises_runs_once(tmp_path, monkeypatch):
    """Real runner.sh in a pty plays the window the opener created before osascript timed out (Finder centring)."""
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(ut, "confirm_mode", lambda: "off")
    marker = tmp_path / "RAN"
    screens = []

    def opener(job):
        threading.Thread(target=lambda: screens.append(_drive(job, ["\n"])), daemon=True).start()
        _wait_status(job, ("running", "ran"))
        raise ut.OpenFailed("osascript timed out after 20s.")

    def term(shell_cmd):  # a fallback would start a second runner on the same job
        job = Path(shell_cmd.split("runner.sh' ")[-1].split(";")[0].strip("'"))
        calls.append(1)
        threading.Thread(target=lambda: screens.append(_drive(job, ["\n"])), daemon=True).start()
        return "Terminal"

    calls = []
    monkeypatch.setattr(ut, "terminal_order", lambda: ["iterm", "terminal"])
    monkeypatch.setattr(ut, "_open_iterm", lambda c: opener(Path(c.split()[-1].strip("'"))))
    monkeypatch.setattr(ut, "_open_terminal_app", term)
    out = json.loads(ut.handle({"command": f"echo once >> {marker}", "cwd": str(tmp_path), "wait_s": 15}))
    time.sleep(1)
    assert calls == [] and out["status"] == "ran" and out["exit_code"] == 0, out
    assert marker.read_text() == "once\n"


@needs_bsd_script
@pytest.mark.parametrize("answer", ["y\n", "n\n"])
def test_confirm_waiting_then_fail_job_then_answer_never_runs(tmp_path, monkeypatch, answer):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    marker = tmp_path / "RAN"
    job = ut.create_job(f"touch {marker}", "", str(tmp_path), confirm=True)
    pid, fd = _spawn_runner(job)
    screen = _read_until(fd, b"Run it?")
    assert b"Run it?" in screen
    st = ut.fail_job(job, "osascript timed out after 20s.")  # Hermes gives up while the prompt waits
    assert st["status"] == "failed"
    os.write(fd, answer.encode())
    screen += _finish(pid, fd, timeout=8)
    assert not marker.exists() and not (job / "output.log").exists()
    assert ut.read_status(job)["status"] == "failed" and b"not running it" in screen


@needs_bsd_script
def test_duplicate_runners_run_the_command_once(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    marker = tmp_path / "RAN"
    job = ut.create_job(f"echo once >> {marker}; sleep 1", "", str(tmp_path), confirm=False)
    a, b = _spawn_runner(job), _spawn_runner(job)
    sa, sb = _finish(*a, answers=["\n"]), _finish(*b, answers=["\n"])
    assert marker.read_text() == "once\n"
    assert ut.read_status(job) == {"status": "ran", "exit_code": 0}
    assert len((job / "opened").read_text().split()) == 2  # both windows announced themselves
    assert (b"not running it" in sa) != (b"not running it" in sb)


def test_center_is_best_effort_inside_the_open_script():
    for script in (ut._center("Terminal"), ut._center("iTerm")):
        assert script.strip().startswith("try") and "with timeout of" in script and script.strip().endswith("end try")
