"""Regression tests for remote relay."""

from pathlib import Path
import importlib.util
import json
import os
import pytest
import sys
import threading
import time

from user_terminal_test_support import (
    FakeCourier,
    ORIGIN,
    PLUGIN_ROOT,
    _beat,
    _confirm_env,
    _drive,
    _go_offline,
    _mac_jobs,
    _outbox,
    _reap_fake_runners,
    needs_bsd_script,
    remote,
    ut,
)


# Invariant 1 (confirm=remote|all): nothing relayed runs without the owner typing y in the Mac window.
@pytest.mark.parametrize("answer", ["\n", "n\n", "no\n"])
def test_relayed_job_runs_only_after_y(remote, monkeypatch, tmp_path, answer):
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    monkeypatch.setattr(ut, "confirm_mode", lambda: "remote")
    marker = tmp_path / "RAN"
    res = ut.start_relayed(f"touch {marker}", "why", str(tmp_path), ORIGIN)
    assert res["ok"] and res["status"] == "waiting_for_user"
    job = ut.jobs_dir() / res["job_id"]
    time.sleep(0.3)
    assert not marker.exists() and ut.read_status(job)["status"] == "waiting_for_user"
    _drive(job, [answer])
    assert ut.relayed_status(res["job_id"], "nous-1", 1)["status"] == "declined"
    assert not marker.exists()


def test_relayed_start_requires_origin_and_never_runs_on_open(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    assert not ut.start_relayed("true", "", "", None)["ok"]
    assert not ut.start_relayed("true", "", "", {"profile": "x"})["ok"]
    assert "cwd does not exist" in ut.start_relayed("true", "", "/nope/nope", ORIGIN)["error"]


# Invariant 2: only the owner's own sessions may call it; messaging/unknown surfaces are refused.
@pytest.mark.parametrize("env,ok", [
    ({"HERMES_SESSION_PLATFORM": "slack"}, False),
    ({"HERMES_SESSION_SOURCE": "desktop", "HERMES_SESSION_PLATFORM": "slack"}, False),
    ({"HERMES_SESSION_SOURCE": "cron"}, False),
    ({}, False),  # nothing known about the caller: default-deny
    ({"HERMES_SESSION_SOURCE": "desktop"}, True),
    ({"HERMES_SESSION_SOURCE": "tui"}, True),
    ({"HERMES_SESSION_PLATFORM": "api_server"}, True),
    ({"HERMES_SESSION_SOURCE": "cli"}, True),
])
def test_owner_gate(remote, monkeypatch, env, ok):
    base, _ = remote
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    out = json.loads(ut.handle_remote({"command": "echo ok", "wait_s": 1}))
    assert out["ok"] is False
    if ok:
        assert "refused" not in out["error"]  # passed the gate; failed only on "no Desktop connected"
    else:
        assert "refused" in out["error"] and "owner" in out["error"] and "paste" in out["error"]
        assert not _outbox(base)  # nothing was sent toward the Mac


def test_owner_gate_reads_session_row_source(remote, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    sources = {'s-slack': 'slack', 's-desk': 'desktop'}
    store = SimpleNamespace(sessions=SimpleNamespace(
        get=lambda sid: SimpleNamespace(source=sources[sid]) if sid in sources else None))
    monkeypatch.setattr(ut, '_cp_persistence_reader', lambda home: nullcontext(store))
    assert ut.owner_refusal('s-slack')
    assert ut.owner_refusal('s-desk') is None
    assert ut.owner_refusal('missing')


def test_owner_gate_cp_outage_retains_veto(remote, monkeypatch):
    monkeypatch.setenv('HERMES_SESSION_SOURCE', 'desktop')
    def unavailable(home):
        raise OSError('CP unavailable')
    monkeypatch.setattr(ut, '_cp_persistence_reader', unavailable)
    assert 'canonical_source_unavailable' in ut.caller_surfaces('s-slack')
    assert ut.owner_refusal('s-slack')
    assert not _outbox(remote[0])


def test_owner_dm_refusal_routes_to_ops_not_paste_it(remote, monkeypatch):
    import types
    monkeypatch.setitem(sys.modules, "hermes_cli.config", types.SimpleNamespace(
        load_config=lambda: {"owner": {"slack_user_ids": ["U0OWNER"]}}))
    base = {"HERMES_SESSION_PLATFORM": "slack", "HERMES_SESSION_CHAT_TYPE": "dm", "HERMES_SESSION_CHAT_ID": "D1",
            "HERMES_SESSION_USER_ID": "U0OWNER"}
    for k, v in base.items():
        monkeypatch.setenv(k, v)
    out = json.loads(ut.handle_remote({"command": "echo ok", "wait_s": 1}))
    assert (
        out["ok"] is False
        and "mac_ops_handoff" not in out["error"]
        and "This IS the owner's DM" in out["error"]
        and "Never hand over commands" in out["error"]
    )
    assert not _outbox(remote[0])  # still refused: nothing sent toward the Mac
    # a channel, or someone else's DM, keeps the non-owner refusal text
    for over in ({"HERMES_SESSION_CHAT_TYPE": "channel", "HERMES_SESSION_CHAT_ID": "C1"},
                 {"HERMES_SESSION_USER_ID": "U0STRANGER"}):
        for k, v in {**base, **over}.items():
            monkeypatch.setenv(k, v)
        out = json.loads(ut.handle_remote({"command": "echo ok", "wait_s": 1}))
        assert "This IS the owner's DM" not in out["error"] and "refused" in out["error"]


# Invariant 3: the window names the originating gateway, profile and session; control chars can't hide text.
def test_window_shows_origin_and_neutralises_escapes(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    monkeypatch.setattr(ut, "confirm_mode", lambda: "all")  # decline so the escape-laden command never runs
    res = ut.start_relayed("echo visible\x1b[2K\rhidden", "reason\x1b]0;x\x07", str(tmp_path),
                           {**ORIGIN, "title": "evil\x1b[31m"})
    job = ut.jobs_dir() / res["job_id"]
    screen = _drive(job, ["n\n"]).decode(errors="replace")
    assert "From another machine" in screen
    assert "Gateway nous-1 · profile mac-ops · session 20261021_000505_e1e78133" in screen
    assert "^[[2K^Mhidden" in screen and "^[]0;x^G" in screen and "evil^[[31m" in screen
    assert "Hermes (nous-1/mac-ops) wants to run a command" in screen  # window title
    assert (job / "cmd.sh").read_bytes() == b"echo visible\x1b[2K\rhidden\n"  # runs verbatim, shown visibly


# Invariant 4: no Desktop courier online -> an immediate error, never a silent hang.
def test_no_courier_errors_immediately(remote, monkeypatch):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    t = time.time()
    out = json.loads(ut.handle_remote({"command": "echo ok", "wait_s": 600}))
    assert time.time() - t < 2 and out["ok"] is False and "No Hermes Desktop" in out["error"]
    assert "do not hand them the command" in out["error"] and not _outbox(base)


def test_configured_mac_offline_or_stale_errors_immediately(remote, monkeypatch):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setenv("HERMES_USER_TERMINAL_DEVICE", "macbook")
    _beat(base, "mac-mini")
    _beat(base, "macbook", ["macbook", "laptop-1"])
    old = time.time() - 120
    os.utime(base / "couriers" / "macbook.json", (old, old))
    t = time.time()
    out = json.loads(ut.handle_remote({"command": "echo ok", "wait_s": 600}))
    assert time.time() - t < 2 and "`macbook`" in out["error"] and "mac-mini" in out["error"]
    assert not _outbox(base)


def test_courier_alive_but_never_claims_errors_fast(remote, monkeypatch):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "PICKUP_S", 0.6)
    _beat(base, "macbook")
    t = time.time()
    out = json.loads(ut.handle_remote({"command": "echo ok", "wait_s": 600}))
    assert time.time() - t < 3 and "did not pick up" in out["error"] and not _outbox(base)


def test_several_couriers_need_a_configured_device(remote, monkeypatch):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    _beat(base, "macbook")
    _beat(base, "mac-mini")
    assert "user_terminal.device" in json.loads(ut.handle_remote({"command": "x"}))["error"]


def test_status_only_for_the_origin_gateway(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    jid = ut.start_relayed("true", "", str(tmp_path), ORIGIN)["job_id"]
    assert ut.relayed_status(jid, "nous-1", 0)["status"] == "pending"
    assert ut.relayed_status(jid, "hermes-hub", 0)["ok"] is False
    assert ut.relayed_status(jid, "", 0)["ok"] is False
    local = ut.create_job("true", "", str(tmp_path))  # a local (non-relayed) job is never readable remotely
    assert ut.relayed_status(local.name, "nous-1", 0)["ok"] is False


@needs_bsd_script
def test_round_trip_remote_to_mac_and_back(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setenv("HERMES_USER_TERMINAL_DEVICE", "laptop-1")  # an alias resolves to the device
    monkeypatch.setattr(ut, "POLL_S", 1)
    screens = []

    def fake_window(job):  # default confirm=off: it runs at once, the owner only closes the window
        threading.Thread(target=lambda: screens.append(_drive(job, ["\n"])), daemon=True).start()
        return "fake"

    monkeypatch.setattr(ut, "open_window", fake_window)
    mbp, mini = FakeCourier(base, "macbook", aliases=["macbook", "laptop-1"]), FakeCourier(base, "mac-mini")
    _beat(base, "macbook", ["macbook", "laptop-1"])
    _beat(base, "mac-mini")
    mbp.start()
    mini.start()
    try:
        out = json.loads(ut.handle_remote({"command": "echo ok-$((40+2))", "reason": "test", "cwd": str(tmp_path),
                                           "wait_s": 20}, session_id="s1"))
    finally:
        mbp.stop.set()
        mini.stop.set()
    assert out["ok"] and out["status"] == "ran" and out["exit_code"] == 0, out
    assert "ok-42" in out["output"] and out["device"] == "macbook" and out["terminal"] == "fake"
    assert mbp.claimed and not mini.claimed  # routed to the named Mac only
    assert mbp.claimed[0]["action"] == "user_terminal" and mbp.claimed[0]["route"] == "macbook"
    assert "Gateway nous-1 · profile" in screens[0].decode(errors="replace")


def test_round_trip_pending_then_resume_with_job_id(remote, monkeypatch, tmp_path):
    base, _ = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    try:
        first = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}))
        assert first["ok"] and first["status"] == "pending" and "job_id" in first["note"]
        job = ut.jobs_dir() / first["job_id"]
        (job / "status.json").write_text(json.dumps({"status": "ran", "exit_code": 0}))
        again = json.loads(ut.handle_remote({"job_id": first["job_id"], "wait_s": 5}))
    finally:
        c.stop.set()
    assert again["ok"] and again["status"] == "ran" and again["job_id"] == first["job_id"]


def test_reconnect_running_job_polls_pending_then_real_result(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setenv("HERMES_USER_TERMINAL_DEVICE", "macbook")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    first = json.loads(ut.handle_remote({"command": "terraform apply", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
    assert first["ok"] and first["status"] == "pending", first
    job = mac / first["job_id"]
    (job / "status.json").write_text(json.dumps({"status": "running"}))
    _go_offline(base, c)  # the Mac's Desktop quits for an update: no courier, the window keeps running
    t = time.time()
    away = json.loads(ut.handle_remote({"job_id": first["job_id"], "wait_s": 600}, "s1"))
    assert time.time() - t < 2 and away["ok"] and away["status"] == "pending", away
    assert away["courier"] == "offline" and "Do not resend" in away["note"] and "unknown" not in json.dumps(away)
    (job / "status.json").write_text(json.dumps({"status": "ran", "exit_code": 0, "output": "Apply complete"}))
    back = FakeCourier(base, "macbook")  # the restarted Desktop's courier: new process, nothing in memory
    _beat(base, "macbook")
    back.start()
    try:
        done = json.loads(ut.handle_remote({"job_id": first["job_id"], "wait_s": 5}, "s1"))
    finally:
        back.stop.set()
    assert done["ok"] and done["status"] == "ran" and done["exit_code"] == 0 and done["job_id"] == first["job_id"]
    assert _mac_jobs(mac) == [job]


def test_courier_gone_mid_poll_reads_pending_not_an_error(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "PICKUP_S", 0.6)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    first = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
    c.stop.set()  # heartbeat still fresh, but nobody claims the next status poll
    c.join(2)
    out = json.loads(ut.handle_remote({"job_id": first["job_id"], "wait_s": 5}, "s1"))
    assert out["ok"] and out["status"] == "pending" and out["courier"] == "offline", out


@pytest.mark.parametrize("legacy", [False, True])
def test_lost_job_id_is_found_by_its_request_id(remote, monkeypatch, tmp_path, legacy):
    """The 2026-11-13 incident: the start answered with job 20261112-230727-c18e35, a core-update pause stamped
    over the tool result, and the agent polled with the courier request id. Now that id finds the job: through
    the gateway's ledger, and (new couriers) through the Mac's own request index even without the ledger."""
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook", legacy=legacy)
    _beat(base, "macbook")
    c.start()
    via_mac: dict = {}
    try:
        first = json.loads(ut.handle_remote({"command": "make apply", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
        rid = c.claimed[0]["id"]
        (mac / first["job_id"] / "status.json").write_text(json.dumps({"status": "ran", "exit_code": 0}))
        via_ledger = json.loads(ut.handle_remote({"job_id": rid, "wait_s": 5}, "s1"))
        if not legacy:
            import shutil

            shutil.rmtree(ut.ledger_dir(base))
            via_mac = json.loads(ut.handle_remote({"job_id": rid, "wait_s": 5}, "s1"))
    finally:
        c.stop.set()
    assert via_ledger["status"] == "ran" and via_ledger["job_id"] == first["job_id"], via_ledger
    if not legacy:
        assert via_mac["status"] == "ran" and via_mac["job_id"] == first["job_id"], via_mac


def test_record_really_lost_says_result_lost_not_unknown_job_id(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    try:
        out = json.loads(ut.handle_remote({"job_id": "684589fa119b473585210034b1f63b93", "wait_s": 5}, "s1"))
    finally:
        c.stop.set()
    assert out["ok"] is False and out["status"] == "result_lost" and out["error"].startswith("result lost:"), out
    assert "may have run" in out["error"] and "Do not resend" in out["error"] and "side effect" in out["error"]
    assert "unknown job_id" not in out["error"]


def test_unanswered_start_is_never_sent_twice(remote, monkeypatch, tmp_path):
    """The start's answer never reaches the gateway (Desktop quit, tool call cancelled): sending the same
    command again from that session polls the first request instead of opening a second window."""
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "START_RESULT_S", 0.5)
    monkeypatch.setattr(ut, "PICKUP_S", 0.5)  # claimed at once; the answer comes 3 s later, after the wait
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook", start_delay=3)
    _beat(base, "macbook")
    c.start()
    try:
        first = json.loads(ut.handle_remote({"command": "terraform apply", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
        assert first["ok"] is False and first["code"] == "no_answer" and "Do not resend" in first["note"], first
        time.sleep(3)  # the Mac's answer lands after the gateway stopped waiting: an orphaned result
        again = json.loads(ut.handle_remote({"command": "terraform apply", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
    finally:
        c.stop.set()
    assert again["not_resent"] and again["duplicate_of"] == first["job_id"] and "Not sent again" in again["note"]
    assert again["job_id"] != first["job_id"]  # resolved to the Mac's own job id through its request index
    assert len(_mac_jobs(mac)) == 1 and sum(1 for r in c.claimed if not r["args"].get("job_id")) == 1


def test_same_command_runs_again_once_its_result_was_read(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    try:
        first = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
        dup = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
        assert dup["not_resent"] and dup["job_id"] == first["job_id"] and dup["status"] == "pending"
        (mac / first["job_id"] / "status.json").write_text(json.dumps({"status": "ran", "exit_code": 0}))
        read = json.loads(ut.handle_remote({"job_id": first["job_id"], "wait_s": 5}, "s1"))
        assert read["status"] == "ran"
        other = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}, "s2"))
        rerun = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
    finally:
        c.stop.set()
    assert not other.get("not_resent") and not rerun.get("not_resent")  # another session; a read result
    assert len(_mac_jobs(mac)) == 3


def test_mac_start_is_idempotent_per_request_and_gateway(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    rid = "684589fa119b473585210034b1f63b93"
    one = ut.start_relayed("true", "", str(tmp_path), {**ORIGIN, "request_id": rid})
    two = ut.start_relayed("true", "", str(tmp_path), {**ORIGIN, "request_id": rid})
    assert two["job_id"] == one["job_id"] and two["duplicate_request"] and len(_mac_jobs(remote[1])) == 1
    assert ut.relayed_status(rid, "nous-1", 0)["job_id"] == one["job_id"]
    other = ut.relayed_status(rid, "hermes-hub", 0)  # another gateway never reads it, by either id
    assert other["ok"] is False and other["code"] == "job_not_found"
    assert ut.relayed_status("not-a-request-id", "nous-1", 0)["code"] == "job_not_found"


def test_register_picks_remote_handler_without_a_screen(monkeypatch):
    got = {}

    class Ctx:
        def register_tool(self, **kw):
            got.update(kw)

        def register_hook(self, *a):
            pass

    # Lifecycle is covered separately; registration must not start a host thread
    # against the test process's real plugin registry.
    monkeypatch.setattr(ut, "start_reconciler", lambda ctx: None)
    monkeypatch.setattr(ut, "has_screen", lambda: False)
    ut.register(Ctx())
    assert got["handler"] is ut.handle_remote and got["schema"]["parameters"] == ut.SCHEMA["parameters"]
    monkeypatch.setattr(ut, "has_screen", lambda: True)
    ut.register(Ctx())
    assert got["handler"] is ut.handle


def test_dashboard_routes_start_and_status(remote, monkeypatch, tmp_path):
    """The Mac-side REST routes the courier calls (dashboard/plugin_api.py), end to end over HTTP."""
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    import asyncio
    from types import SimpleNamespace

    import httpx

    spec = importlib.util.spec_from_file_location("ut_api", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    mod = api._ut()  # the route's own fresh copy of the plugin module
    # REST transport fixture does not prove launch environment policy.
    if importlib.util.find_spec('hermes_cli') is None:
        monkeypatch.setattr(mod, 'launch_env', lambda: dict(os.environ))
    monkeypatch.setattr(mod, "open_window", lambda job: "fake")
    monkeypatch.setattr(mod, "spawn_watchdog", lambda job: None)

    async def inline_call(fn, *args):
        return fn(*args)

    # Keep HTTP routing, payload validation and real backend handlers. The
    # sandbox does not reliably wake an event loop from a worker thread.
    monkeypatch.setattr(api, "asyncio", SimpleNamespace(to_thread=inline_call))
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/user-terminal")

    async def request_roundtrip():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as c:
            assert (await c.get("/api/plugins/user-terminal/ping")).json()["relay"] is True
            r = (await c.post("/api/plugins/user-terminal/start", json={"command": "echo hi", "reason": "r", "cwd": str(tmp_path),
                                                               "origin": ORIGIN})).json()
            assert r["ok"] and r["status"] == "waiting_for_user" and r["terminal"] == "fake"
            st = (await c.get(f"/api/plugins/user-terminal/status/{r['job_id']}?gateway=nous-1&wait_s=0")).json()
            assert st["status"] == "pending"
            assert (await c.get(f"/api/plugins/user-terminal/status/{r['job_id']}?gateway=other")).json()["ok"] is False
            assert (await c.post("/api/plugins/user-terminal/start", json={"command": "x"})).json()["ok"] is False  # no origin
            # withdrawal rides the same route (origin.withdraw), so a backend mounted before it existed serves it
            w = (await c.post("/api/plugins/user-terminal/start", json={"command": "", "origin": {
                "gateway": "nous-1", "request_id": "ab" * 16, "job_id": r["job_id"], "withdraw": "superseded"}})).json()
            assert w["ok"] and w["status"] == "withdrawn" and w["job_id"] == r["job_id"]

    asyncio.run(request_roundtrip())
