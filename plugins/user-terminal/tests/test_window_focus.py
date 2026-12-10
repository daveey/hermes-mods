"""Regression tests for window focus."""

import json
import pytest

from user_terminal_test_support import (
    FakeCourier,
    _beat,
    _confirm_env,
    _fake_runner,
    _pending_job,
    _reap_fake_runners,
    remote,
    ut,
)


def test_schema_offers_focus_and_says_when():
    assert "focus" in ut.SCHEMA["parameters"]["properties"]["action"]["enum"]
    assert "action=focus" in ut.SCHEMA["description"]


def test_pending_note_tells_the_agent_to_focus_not_send_a_link(tmp_path, monkeypatch):
    job = _pending_job(tmp_path, monkeypatch)
    res = ut.wait_for(job, 0.1)
    assert res["status"] == "pending"
    assert "action=focus" in res["note"] and "link" in res["note"]


def test_focus_raises_the_runner_window_by_its_tty(tmp_path, monkeypatch):
    job = _pending_job(tmp_path, monkeypatch)
    scripts = []
    monkeypatch.setattr(ut, "_tty_of", lambda pid: "/dev/ttys012" if pid == ut._test_runner_pid else "", raising=False)
    monkeypatch.setattr(ut, "_osascript_out", lambda script: scripts.append(script) or "iTerm", raising=False)
    out = json.loads(ut.handle({"action": "focus", "job_id": job.name, "wait_s": 1}))
    assert out["ok"] and out["focused"] == "iTerm" and out["job_id"] == job.name and out["status"] == "pending", out
    assert len(scripts) == 1 and '"/dev/ttys012"' in scripts[0] and "activate" in scripts[0]
    assert 'application "iTerm"' in scripts[0] and 'application "Terminal"' in scripts[0]
    assert not (job / "start.lock").exists()  # focusing never starts, answers or withdraws anything


def test_focus_window_not_found_is_an_error_not_a_claim(tmp_path, monkeypatch):
    job = _pending_job(tmp_path, monkeypatch)
    monkeypatch.setattr(ut, "_tty_of", lambda pid: "/dev/ttys012", raising=False)
    monkeypatch.setattr(ut, "_osascript_out", lambda script: "", raising=False)
    out = json.loads(ut.handle({"action": "focus", "job_id": job.name, "wait_s": 1}))
    assert out["ok"] is False and "focused" not in out and "window" in out["error"]


def test_focus_of_a_finished_job_says_so(tmp_path, monkeypatch):
    job = _pending_job(tmp_path, monkeypatch)
    (job / "status.json").write_text(json.dumps({"status": "ran", "exit_code": 0}))
    monkeypatch.setattr(ut, "_osascript_out", lambda script: pytest.fail("no AppleScript for a finished job"),
                        raising=False)
    out = json.loads(ut.handle({"action": "focus", "job_id": job.name, "wait_s": 1}))
    assert out["ok"] is False and out["status"] == "ran" and "ended" in out["error"]


def test_focus_round_trip_through_the_courier(remote, monkeypatch, tmp_path):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    monkeypatch.setattr(ut, "_tty_of", lambda pid: "/dev/ttys004", raising=False)
    monkeypatch.setattr(ut, "_osascript_out", lambda script: "Terminal" if "/dev/ttys004" in script else "",
                        raising=False)
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    try:
        first = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}))
        assert first["ok"] and first["status"] == "pending", first
        assert "action=focus" in first["note"]
        job = ut.jobs_dir() / first["job_id"]
        _fake_runner(job, monkeypatch)
        out = json.loads(ut.handle_remote({"action": "focus", "job_id": first["job_id"], "wait_s": 1}))
    finally:
        c.stop.set()
    assert out["ok"] and out["focused"] == "Terminal" and out["device"] == "macbook", out
    assert c.claimed[-1]["args"].get("focus") is True


def test_focus_through_an_old_courier_is_not_reported_as_focused(remote, monkeypatch, tmp_path):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook", old_focus=True)
    _beat(base, "macbook")
    c.start()
    try:
        first = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}))
        out = json.loads(ut.handle_remote({"action": "focus", "job_id": first["job_id"], "wait_s": 1}))
    finally:
        c.stop.set()
    assert out["ok"] is False and "focused" not in out and "update" in out["error"], out
