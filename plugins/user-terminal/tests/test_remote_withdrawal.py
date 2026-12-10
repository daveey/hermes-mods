"""Regression tests for remote withdrawal."""

import json
import os
import pytest
import threading
import time

from user_terminal_test_support import (
    FakeCourier,
    ORIGIN,
    _beat,
    _confirm_env,
    _ledger,
    _mac_jobs,
    _outbox,
    _reap_fake_runners,
    _sent_unclaimed,
    remote,
    rf,
    ut,
)


def test_withdraw_unclaimed_relayed_request_and_the_reconnecting_mac_never_opens_it(remote, monkeypatch, tmp_path):
    """Tool call path + the Mac's outbox pickup after reconnect: a withdrawn request never opens a window."""
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setenv("HERMES_USER_TERMINAL_DEVICE", "macbook")
    opened = []
    monkeypatch.setattr(ut, "open_window", lambda job: opened.append(job) or "fake")
    _beat(base, "macbook")
    first = _sent_unclaimed(base, monkeypatch, tmp_path)
    rid = first["job_id"]
    assert _ledger(base, rid)["state"] == "sent"
    old = time.time() - 120  # the Desktop quits before claiming it
    os.utime(base / "couriers" / "macbook.json", (old, old))
    out = json.loads(ut.handle_remote({"action": "withdraw", "job_id": rid, "reason": "superseded by cce3417"}, "s1"))
    assert out["ok"] is True and out["status"] == "withdrawn" and out["where"] == "gateway outbox", out
    assert not _outbox(base)  # gone from the hub outbox
    led = _ledger(base, rid)
    assert led["state"] == "withdrawn" and led["withdraw_confirmed"] and led["withdraw_reason"] == "superseded by cce3417"
    back = FakeCourier(base, "macbook")  # the Desktop reconnects and drains the outbox
    _beat(base, "macbook")
    back.start()
    try:
        time.sleep(1.0)
        polled = json.loads(ut.handle_remote({"job_id": rid, "wait_s": 1}, "s1"))
    finally:
        back.stop.set()
    assert not back.claimed and not opened and _mac_jobs(mac) == []  # nothing claimed, no window, no job
    assert polled["ok"] and polled["status"] == "withdrawn", polled
    again = json.loads(ut.handle_remote({"action": "withdraw", "job_id": rid, "reason": "x"}, "s1"))
    assert again["ok"] and again["already"]  # idempotent


def test_hub_claim_and_withdraw_race_exactly_one_wins(remote, monkeypatch, tmp_path):
    """The courier's claim (os.replace out of the outbox) and withdraw (unlink) race on the same file."""
    base, _ = remote
    monkeypatch.setattr(ut, "PICKUP_S", 0.05)
    monkeypatch.setattr(ut, "WITHDRAW_RESULT_S", 1.0)  # past pickup, so an unclaimed withdrawal reads not_picked_up
    claims = withdraws = 0
    for _ in range(60):
        rid = ut._queue_request(base, "macbook", {"command": "true", "cwd": str(tmp_path)}, {"platform": "desktop"}, 20)
        ut.ledger_put(base, {"request_id": rid, "job_id": None, "device": "macbook", "session_id": "s1", "key": "k",
                             "created": time.time(), "state": "sent"})
        go, got = threading.Barrier(2), {}

        def claim():
            go.wait()
            got["claimed"] = [r["id"] for r in rf.claim_pending(base, home=False, courier="macbook", reach=["nous-1"])]

        def withdraw():
            go.wait()
            got["w"] = ut.withdraw_remote(base, rid, "superseded")

        ts = [threading.Thread(target=claim), threading.Thread(target=withdraw)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        claimed = rid in got["claimed"]
        from_outbox = got["w"].get("where") == "gateway outbox"
        assert claimed != from_outbox, (got, rid)  # exactly one of the two took the request
        if claimed:  # the loser's withdrawal goes on to the Mac (queued: nobody answers here)
            assert got["w"].get("status") == "withdraw_queued", got
        claims += claimed
        withdraws += from_outbox
        for p in _outbox(base):
            p.unlink()
    assert claims + withdraws == 60


def test_take_back_and_courier_claim_race_exactly_one_wins(tmp_path):
    """The primitive under withdraw and relay_once's pickup timeout. Both sides look the name up first (as
    claim_pending and withdraw_remote do): with unlink as the take-back, APFS let both succeed in ~1 of 5 races."""
    (tmp_path / "outbox").mkdir()
    (tmp_path / "claimed").mkdir()
    for _ in range(300):
        path = tmp_path / "outbox" / "r.json"
        path.write_text("{}")
        go, got = threading.Barrier(2), {}

        def look():
            try:
                path.read_text()
            except OSError:
                pass

        def claim():
            go.wait()
            look()
            try:
                os.replace(path, tmp_path / "claimed" / path.name)  # relay_files.claim_pending's claim
                got["claimed"] = True
            except OSError:
                got["claimed"] = False

        def take_back():
            go.wait()
            look()
            got["taken"] = ut._take_back(path)

        ts = [threading.Thread(target=claim), threading.Thread(target=take_back)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        assert got["claimed"] != got["taken"], got
        assert (tmp_path / "claimed" / "r.json").exists() == got["claimed"]
        assert not path.exists() and not list((tmp_path / "outbox").iterdir())  # no taken copy left behind
        (tmp_path / "claimed" / "r.json").unlink(missing_ok=True)


def test_relay_once_claimed_at_the_pickup_deadline_waits_for_its_answer(remote, monkeypatch):
    """A courier that claims the request just as pickup expires: relay_once must not say not_picked_up (a start
    reported unclaimed may be resent while the Mac opens its window); it waits for that courier's answer."""
    base, _ = remote
    monkeypatch.setattr(ut, "PICKUP_S", 0.05)
    real, claimed = ut._take_back, []

    def courier_first(path):
        if not claimed:  # the courier wins the outbox file, then answers a moment later
            claimed.extend(rf.claim_pending(base, home=False, courier="macbook", reach=["nous-1"]))
            threading.Timer(0.3, rf.write_result, (path.stem, {"ok": True, "status": "running", "job_id": "j1"},
                                                   base)).start()
        return real(path)

    monkeypatch.setattr(ut, "_take_back", courier_first)
    res = ut.relay_once(base, "macbook", {"job_id": "j1"}, {"platform": "desktop"}, 5.0)
    assert [r["args"] for r in claimed] == [{"job_id": "j1"}], claimed
    assert res == {"ok": True, "status": "running", "job_id": "j1"}, res
    assert not _outbox(base)


def test_take_back_is_self_contained(tmp_path):
    """Always use the local os.replace protocol, independent of sibling installation/version."""
    path = tmp_path / "r.json"
    path.write_text("{}")
    assert ut._take_back(path) is True
    assert not list(tmp_path.iterdir())
    assert ut._take_back(path) is False


@pytest.mark.parametrize("pickup_s", [1.0, 30.0])
def test_start_withdrawn_while_waiting_for_pickup_answers_withdrawn_and_keeps_the_withdrawal(remote, monkeypatch,
                                                                                               tmp_path, pickup_s):
    """withdraw_remote takes the start back while its own tool call still waits: that call answers withdrawn (not
    "claimed but sent no answer") as soon as the ledger says so, well before a 30 s pickup window ends, and the
    ledger keeps the withdrawal, so a repeat withdraw says already."""
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setenv("HERMES_USER_TERMINAL_DEVICE", "macbook")
    monkeypatch.setattr(ut, "PICKUP_S", pickup_s)
    monkeypatch.setattr(ut, "START_RESULT_S", 20.0)
    _beat(base, "macbook")
    got = {}
    t = threading.Thread(target=lambda: got.update(out=json.loads(ut.handle_remote(
        {"command": "terraform apply", "cwd": str(tmp_path), "wait_s": 1}, "s1"))))
    t0 = time.time()
    t.start()
    while not _outbox(base) and time.time() - t0 < 5:
        time.sleep(0.01)
    [req] = _outbox(base)
    w = ut.withdraw_remote(base, req.stem, "superseded")
    assert w["ok"] and w["status"] == "withdrawn" and w["where"] == "gateway outbox", w
    t.join(10)
    out = got["out"]
    assert out["ok"] is True and out["status"] == "withdrawn" and out["job_id"] == req.stem, out
    assert time.time() - t0 < 5  # not after the pickup window (30 s) or START_RESULT_S
    led = _ledger(base, req.stem)
    assert led["state"] == "withdrawn" and led["withdraw_confirmed"] and led["withdraw_reason"] == "superseded", led
    again = ut.withdraw_remote(base, req.stem, "x")
    assert again["ok"] and again.get("already"), again
    assert _mac_jobs(mac) == []


def test_mac_start_observes_withdraw_marker_before_final_result(remote, monkeypatch, tmp_path):
    """The withdrawal marker is published before final.lock/result.json."""
    real_create = ut.create_job
    opened = []

    def create_then_begin_withdraw(*args, **kwargs):
        job = real_create(*args, **kwargs)
        (job / "withdraw").write_text("superseded")
        assert ut.read_status(job)["status"] == "waiting_for_user"
        return job

    monkeypatch.setattr(ut, "create_job", create_then_begin_withdraw)
    monkeypatch.setattr(ut, "open_window", lambda job: opened.append(job) or "fake")
    result = ut.start_relayed("true", "", str(tmp_path), {**ORIGIN, "request_id": "a" * 32})
    assert result["ok"] is False and result["status"] == "withdrawn", result
    assert result["code"] == "withdrawn" and "nothing ran" in result["error"]
    assert not opened


def test_mac_start_and_withdraw_of_one_request_exactly_one_wins(remote, monkeypatch, tmp_path):
    """Mac side: a claimed start racing its withdrawal. Withdraw first -> the start is refused before any job or
    window; start first -> the job exists and is withdrawn (the error-free result names the Mac job dir)."""
    _, mac = remote
    opened = []
    monkeypatch.setattr(ut, "open_window", lambda job: opened.append(job) or "fake")
    rid = "e2aafe9a2ec443a3a651405b8f90c8ab"
    w = ut.withdraw_relayed(rid, "nous-1", "superseded")
    assert w["ok"] and w["status"] == "withdrawn" and w["job_id"] is None
    late = ut.start_relayed("terraform apply", "", str(tmp_path), {**ORIGIN, "request_id": rid})
    assert late["ok"] is False and late["status"] == "withdrawn" and "nothing ran" in late["error"]
    assert not opened and _mac_jobs(mac) == []
    assert ut.relayed_status(rid, "nous-1", 0)["status"] == "withdrawn"
    assert ut.relayed_status(rid, "hermes-hub", 0)["ok"] is False  # another gateway's tombstone is not its own
    rid2 = "e2aafe9a2ec443a3a651405b8f90c8ac"
    started = ut.start_relayed("terraform apply", "", str(tmp_path), {**ORIGIN, "request_id": rid2})
    assert started["ok"] and opened
    w2 = ut.withdraw_relayed(rid2, "nous-1", "superseded")
    assert w2["ok"] and w2["status"] == "withdrawn" and w2["job_id"] == started["job_id"]
    assert w2["job_dir"] == str(mac / started["job_id"]) and ut.read_status(mac / started["job_id"])["status"] == "withdrawn"
    other = ut.start_relayed("true", "", str(tmp_path), {**ORIGIN, "request_id": "f" * 32})
    ut.withdraw_relayed("f" * 32, "hermes-hub", "x")  # another gateway never reaches nous-1's job
    assert ut.read_status(mac / other["job_id"])["status"] != "withdrawn"
    # concurrent: whichever wins, a job that exists is withdrawn and nothing is left waiting
    for i in range(20):
        r = f"{i:032x}"
        go, got = threading.Barrier(2), {}

        def start():
            go.wait()
            got["s"] = ut.start_relayed("true", "", str(tmp_path), {**ORIGIN, "request_id": r})

        def withdraw():
            go.wait()
            got["w"] = ut.withdraw_relayed(r, "nous-1", "superseded")

        ts = [threading.Thread(target=start), threading.Thread(target=withdraw)]
        [t.start() for t in ts]
        [t.join(10) for t in ts]
        assert got["w"]["ok"] and got["w"]["status"] == "withdrawn", got
        job = ut.find_relayed_by_request(r, "nous-1")
        if got["s"]["ok"]:
            assert job is not None and ut.read_status(job)["status"] == "withdrawn"
        else:
            assert got["s"]["status"] == "withdrawn" and (job is None or ut.read_status(job)["status"] == "withdrawn")


def test_claimed_then_mac_offline_withdraw_is_queued_and_applied_on_reconnect(remote, monkeypatch, tmp_path):
    """The e2aafe9a shape: the MacBook's courier claimed the start, then its Desktop quit. The withdrawal waits in
    the outbox; the reconnecting Mac applies it, and a late start of the held request never opens a window."""
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setenv("HERMES_USER_TERMINAL_DEVICE", "macbook")
    monkeypatch.setattr(ut, "POLL_S", 1)
    opened = []
    monkeypatch.setattr(ut, "open_window", lambda job: opened.append(job) or "fake")
    _beat(base, "macbook")
    first = _sent_unclaimed(base, monkeypatch, tmp_path)
    rid = first["job_id"]
    held = rf.claim_pending(base, home=False, courier="macbook", reach=["nous-1"])  # claimed; Desktop then quits
    assert [r["id"] for r in held] == [rid]
    old = time.time() - 120
    os.utime(base / "couriers" / "macbook.json", (old, old))
    out = json.loads(ut.handle_remote({"action": "withdraw", "job_id": rid, "reason": "superseded"}, "s1"))
    assert out["ok"] and out["status"] == "withdraw_queued" and "do not resend" in out["note"], out
    queued = [json.loads(p.read_text()) for p in _outbox(base)]
    assert len(queued) == 1 and queued[0]["args"]["withdraw_request"] == rid and queued[0]["ttl"] == ut.WITHDRAW_QUEUE_S
    assert _ledger(base, rid)["state"] == "withdrawn" and not _ledger(base, rid)["withdraw_confirmed"]
    back = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    back.start()
    try:
        deadline = time.time() + 5
        while time.time() < deadline and not back.claimed:
            time.sleep(0.1)
        time.sleep(0.3)
        req = held[0]  # the held start arrives late (a retried /start): refused, nothing opens
        late = ut.start_relayed(req["args"]["command"], "", req["args"]["cwd"], {**ORIGIN, "request_id": rid})
        polled = json.loads(ut.handle_remote({"job_id": rid, "wait_s": 1}, "s1"))
    finally:
        back.stop.set()
    assert late["status"] == "withdrawn" and not opened and _mac_jobs(mac) == []
    assert polled["ok"] and polled["status"] == "withdrawn", polled


def test_withdraw_claimed_running_job_through_a_live_courier(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    monkeypatch.setattr(ut, "open_window", lambda job: "fake")
    c = FakeCourier(base, "macbook")
    _beat(base, "macbook")
    c.start()
    try:
        first = json.loads(ut.handle_remote({"command": "sleep 600", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
        job = mac / first["job_id"]
        (job / "status.json").write_text(json.dumps({"status": "running"}))
        out = json.loads(ut.handle_remote({"action": "withdraw", "job_id": first["job_id"], "reason": "superseded"}, "s1"))
        polled = json.loads(ut.handle_remote({"job_id": first["job_id"], "wait_s": 1}, "s1"))
    finally:
        c.stop.set()
    assert out["ok"] and out["status"] == "withdrawn" and out["job_id"] == first["job_id"], out
    assert out["job_dir"] == str(job) and (job / "withdraw").read_text() == "superseded"
    assert polled["status"] == "withdrawn"
    rid = next(e["request_id"] for e in ut.ledger_entries(base))
    assert _ledger(base, rid)["withdraw_confirmed"]


def test_withdraw_through_an_old_mac_says_nothing_was_withdrawn(remote, monkeypatch, tmp_path):
    base, mac = remote
    monkeypatch.setenv("HERMES_SESSION_SOURCE", "desktop")
    monkeypatch.setattr(ut, "POLL_S", 1)
    opened = []
    monkeypatch.setattr(ut, "open_window", lambda job: opened.append(job) or "fake")
    c = FakeCourier(base, "macbook", old_withdraw=True)
    _beat(base, "macbook")
    c.start()
    try:
        first = json.loads(ut.handle_remote({"command": "true", "cwd": str(tmp_path), "wait_s": 1}, "s1"))
        out = json.loads(ut.handle_remote({"action": "withdraw", "job_id": first["job_id"], "reason": "r"}, "s1"))
    finally:
        c.stop.set()
    assert out["ok"] is False and out["code"] == "mac_too_old" and "nothing was withdrawn" in out["error"], out
    assert len(opened) == 1 and len(_mac_jobs(mac)) == 1  # the withdrawal itself opened nothing
