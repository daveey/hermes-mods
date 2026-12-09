"""An ended attempt is not necessarily a decision to abandon its terminal job."""
import os
import time

import pytest
from cp_lifecycle_fixture import run_id, stamp

from test_reattach_grace import (
    GRACE_S, _isolated, _board, _runner_job, _block, _unblock, _claim,
    _resume, _status, _spawn_runner, _pump, _finish, _screen,
    _kill_group, _reap, _gone, ut, needs_bsd_script,
)

GRACE_OUTCOMES = ["crashed", "reclaimed", "released", "rate_limited", "lease_lost",
                  "continued", None, "timed_out", "oom_killed", "signaled",
                  "changes_requested", "future_outcome"]


@pytest.mark.parametrize("outcome", GRACE_OUTCOMES)
@pytest.mark.parametrize("unblock", [True, False])
def test_infra_end_retains_earliest_grace_across_retries(tmp_path, outcome, unblock):
    # Lifetime policy is transport-independent; exercise the actual CP reducer
    # on a complete canonical observation, not the removed local-board reader.
    from pathlib import Path
    lifecycle = ut._load_helper_module(Path(ut.__file__).with_name('card_lifecycle.py'))
    board = _board(tmp_path)
    board.end(7, 'blocked')
    board.claim(8, ago=GRACE_S-90)
    board.end(8, outcome)
    if unblock:
        board.unblock(ago=GRACE_S-120)
    owner = {'task_id': 't_card', 'run_id': run_id(7), 'event_cursor': 1}
    now = time.time()

    def check():
        snap = board.card_snapshot(card_id='t_card', store_id=board.store_id, session_id=board.session)
        return lifecycle.reason(snap, owner, now-1200, None, GRACE_S/60, now)

    assert check() is None
    board.claim(9)
    board.end(9, outcome)
    assert check() is None
    # Expire only the earliest observation; a later fresh retry cannot reset it.
    if unblock:
        next(e for e in board.events if e['kind'] == 'card.human_unblock')['created_at'] = stamp(now-GRACE_S-5)
    else:
        board.runs[8]['started_at'] = stamp(now-GRACE_S-5)
    why = check()
    assert why and 'grace' in why


@needs_bsd_script
@pytest.mark.parametrize("outcome", GRACE_OUTCOMES[:7])
def test_pty_infra_end_next_run_attaches_sleep30_result(tmp_path, monkeypatch, outcome):
    db = _board(tmp_path)
    job = _runner_job(tmp_path, monkeypatch, db, "sleep 30; echo survived", confirm=False)
    buf = []
    pid, fd = _spawn_runner(job)
    try:
        _pump(fd, buf, until=lambda: (job / "cmd.pgid").exists())
        assert _status(job) == "running"
        _block(db)
        _unblock(db)
        _claim(db, 8)
        db.end(8, outcome)
        assert ut.watch_once(job, {}) is None
        assert _status(job) == "running" and not (job / "withdraw").exists()
        _claim(db, 9)
        res = _resume(monkeypatch, job, db, run=9)
        assert res["attachment"]["attached"] is True and res["status"] == "running", res
        _finish(pid, fd, buf, timeout=45)
        result = _resume(monkeypatch, job, db, run=9)
        assert result["status"] == "ran" and result["exit_code"] == 0, result
        assert "survived" in result["output"] and b"Hermes withdrew" not in _screen(buf)
    finally:
        _kill_group(job)
        _reap(pid, fd)


@needs_bsd_script
def test_pty_infra_end_expires_kills_group_and_shows_notice(tmp_path, monkeypatch):
    db = _board(tmp_path)
    child_file = tmp_path / "child"
    job = _runner_job(tmp_path, monkeypatch, db,
                     f"sleep 300 & echo $! > {child_file}; sleep 300", confirm=False)
    buf = []
    pid, fd = _spawn_runner(job)
    child = None
    try:
        _pump(fd, buf, until=lambda: child_file.exists() and bool(child_file.read_text().strip()))
        child = int(child_file.read_text())
        _block(db)
        _unblock(db)
        _claim(db, 8)
        db.end(8, "crashed")
        assert ut.watch_once(job, {}) is None and not _gone(child)
        next(e for e in db.events if e["kind"] == "card.human_unblock")["created_at"] = stamp(time.time()-GRACE_S-5)
        st = ut.watch_once(job, {})
        assert st["status"] == "withdrawn" and "grace" in st["reason"], st
        _pump(fd, buf, until=lambda: _gone(child) and b"Nothing else to do here." in _screen(buf))
        assert _gone(child), "command group child survived"
        assert b"Hermes withdrew this request:" in _screen(buf)
        assert ut.wait_for(job, 0)["status"] == "withdrawn"
    finally:
        if child and not _gone(child):
            os.kill(child, 9)
        _kill_group(job)
        _reap(pid, fd)
