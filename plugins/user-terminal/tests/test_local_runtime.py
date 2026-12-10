"""Regression tests for local runtime."""

import json
import pytest
import sys
import threading
import time

from user_terminal_test_support import (
    FakeCourier,
    _beat,
    _confirm_env,
    _job_files,
    _reap_fake_runners,
    _signal_after,
    interrupt_api,
    remote,
    ut,
)


def test_yield_returns_a_pending_local_job_at_once_and_leaves_it_running(tmp_path, monkeypatch, interrupt_api):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("read -r x", "", str(tmp_path))
    before = _job_files(job)
    tid = [threading.current_thread().ident]
    _signal_after(interrupt_api, tid, 1.0)
    t0 = time.time()
    out = json.loads(ut.handle({"job_id": job.name, "wait_s": 8}))
    took = time.time() - t0
    try:
        assert took < 2.5, f"yield ignored: waited {took:.1f}s of 8"
        assert out["ok"] and out.get("yielded") is True and out["job_id"] == job.name
        assert out["status"] not in ut.FINAL and "job_id" in out["note"] and "message" in out["note"]
        assert _job_files(job) == before and not (job / "final.lock").exists()  # never withdrawn or killed
    finally:
        interrupt_api.set_interrupt(False, tid[0])


def test_yield_during_a_new_local_request_keeps_the_window(tmp_path, monkeypatch, interrupt_api):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    tid = [threading.current_thread().ident]
    _signal_after(interrupt_api, tid, 1.0)
    t0 = time.time()
    out = json.loads(ut.handle({"command": "read -r x", "cwd": str(tmp_path), "wait_s": 8}))
    try:
        assert time.time() - t0 < 2.5 and out.get("yielded") is True and out["terminal"] == "fake", out
        assert ut.read_status(ut.jobs_dir() / out["job_id"])["status"] not in ut.FINAL
    finally:
        interrupt_api.set_interrupt(False, tid[0])


def test_yield_returns_a_relayed_job_at_once(remote, monkeypatch, tmp_path, interrupt_api):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 4)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    tid = [threading.current_thread().ident]
    try:
        first = json.loads(ut.handle_remote({"command": "read -r x", "cwd": str(tmp_path), "wait_s": 1}))
        assert first["ok"] and first["status"] == "pending", first
        job = ut.jobs_dir() / first["job_id"]
        _signal_after(interrupt_api, tid, 1.0)
        t0 = time.time()
        out = json.loads(ut.handle_remote({"job_id": first["job_id"], "wait_s": 10}))
        took = time.time() - t0
    finally:
        c.stop.set()
        interrupt_api.set_interrupt(False, tid[0])
    assert took < 2.5, f"yield ignored on the relay path: waited {took:.1f}s of 10"
    assert out["ok"] and out.get("yielded") is True and out["job_id"] == first["job_id"], out
    assert out["device"] == "macbook" and "job_id" in out["note"]
    assert ut.read_status(job)["status"] not in ut.FINAL and not (job / "final.lock").exists()


def test_stop_still_interrupts_and_is_not_a_yield(tmp_path, monkeypatch, interrupt_api):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path))
    job = ut.create_job("read -r x", "", str(tmp_path))
    tid = [threading.current_thread().ident]
    _signal_after(interrupt_api, tid, 1.0, kind="stop")
    t0 = time.time()
    try:
        out = json.loads(ut.handle({"job_id": job.name, "wait_s": 8}))
    finally:
        interrupt_api.set_interrupt(False, tid[0])
    assert time.time() - t0 < 2.5 and not out.get("yielded")
    assert out["status"] not in ut.FINAL and not (job / "final.lock").exists()


@pytest.mark.runtime_dispatch
def test_no_yield_without_core(monkeypatch):
    monkeypatch.setitem(sys.modules, "hermes_cli.plugin_runtime", None)
    with pytest.raises(ImportError):
        ut._tool_control()  # absence is explicit refusal, never healthy false
    with pytest.raises(ImportError):
        ut.launch_env()
    with pytest.raises(ImportError):
        ut.launch_argv(['/bin/false'])
