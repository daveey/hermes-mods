"""Owned prompts survive a card's unblock / new run for a re-attach grace (user_terminal.reattach_grace_minutes).

Contract: a card-owned job is withdrawn at once when the card is done/archived, on an explicit withdraw, at max
age, or when a later unattached run ENDED as completed/blocked/scheduled/review_requested. Other outcomes retain
the grace. An unblock or new run after the acknowledged point starts a grace (default 10 min) measured from the
earliest such board event; polls never reset it. The card's current run re-attaches with job_id: that records a per-job
attachment sidecar (run id + board event cursor) before any sweep/check, so the job keeps waiting/running and
returns its result. Other cards, other boards and stale runs cannot attach.

The portable tests use complete CP snapshots and fixture lease responses. Real
authentication is exercised separately in the CP acceptance lane. PTY tests use
an isolated runner protocol fixture, never a live terminal or board.
"""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
import pty
import select
import signal
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from cp_fixture import cp_home, cp_service
from cp_lifecycle_fixture import Board, run_id, stamp
from test_cp_card_lifecycle import live as cp_live, ut as cp_ut

_spec = importlib.util.spec_from_file_location("user_terminal_reattach",
                                               Path(__file__).resolve().parents[1] / "__init__.py")
ut = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ut)

needs_bsd_script = pytest.mark.skipif(sys.platform != "darwin",
                                      reason="job runner uses macOS `script -q FILE cmd` syntax (util-linux differs)")

GRACE_S = 10 * 60  # the default grace
CFG: dict = {}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch, request):
    if request.node.get_closest_marker('requires_core') is not None:
        # The acceptance case uses genuine CP authority, not our test transport.
        yield
        return
    for k in list(os.environ):
        if k.startswith(("HERMES_KANBAN", "HERMES_CONTROL_PLANE")) or k in ("HERMES_USER_TERMINAL_MAX_WAIT_MINUTES",
                                                  "HERMES_USER_TERMINAL_REATTACH_GRACE_MINUTES",
                                                  "HERMES_USER_TERMINAL_CONFIRM", "HERMES_SESSION_ID"):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HERMES_PLATFORM", "cli")
    monkeypatch.setattr(ut, "launch_env", lambda: dict(os.environ))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path / "kanban-home"))  # never the shared board
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("HERMES_USER_TERMINAL_RUNNER_WATCHDOG", "0")
    monkeypatch.setattr(ut, "spawn_watchdog", lambda job: None)
    monkeypatch.setattr(ut, "open_window", lambda job: "Terminal")
    # Hermes config: a controlled dict, never the user's real config.yaml.
    CFG.clear()
    cfg = types.ModuleType("hermes_cli.config")
    cfg.load_config = lambda: {"user_terminal": dict(CFG)}
    monkeypatch.setitem(sys.modules, "hermes_cli.config", cfg)
    yield


# ---------------------------------------------------------------- observation fixture

_board = Board


def _block(board):
    board.end(7, 'blocked')
    board.status = 'blocked'
    board.event('card.blocked')


def _unblock(board, ago=0):
    board.unblock(ago)


def _claim(board, run=8, ago=0):
    board.claim(run, ago)


def _end_run(board, run, outcome='crashed'):
    board.end(run, outcome)


def _age_events(board, secs):
    t = stamp(time.time() - secs)
    for event in board.events[1:]:
        if event['kind'] in ('card.human_unblock', 'card.claimed'):
            event['created_at'] = t
    for number, run in board.runs.items():
        if number != 7:
            run['started_at'] = t


def _owned_job(tmp_path, monkeypatch, board, command='echo hi', confirm=None, opened=True):
    return board.job(ut, monkeypatch, command, confirm, opened)


def _runner_job(tmp_path, monkeypatch, board, command, confirm):
    # Start with an ordinary isolated session runner for a synthetic command.
    # Attach fixture CP observations for the host watchdog only. This exercises
    # PTY cancellation/polling, not the production CP supervision handshake.
    board.install(ut, monkeypatch)
    job = ut.create_job(command, 'r', str(tmp_path), confirm=confirm,
                        owner={'kind': 'session', 'session_id': board.session})
    with monkeypatch.context() as env:
        board.caller(env)
        owner = ut._card_lifecycle_module().prepare(ut.job_owner(board.session), tmp_path)
        meta_path = job / 'meta.json'
        meta = json.loads(meta_path.read_text())
        meta_path.write_text(json.dumps({**meta, 'owner': owner, 'board_event_cursor': owner['event_cursor']}))
        assert ut.attach_job(job, board.session)['attached']
    return job


def _resume(monkeypatch, job, board, task='t_card', run=8, session_id=None):
    with monkeypatch.context() as env:
        if task is not None:
            board.caller(env, task, run)
        return json.loads(ut.handle({'job_id': job.name, 'wait_s': 1}, session_id=session_id))


def _status(job: Path) -> str:
    return ut.read_status(job).get("status")


# ---------------------------------------------------------------- config

def test_grace_default_env_config_and_persisted_at_creation(tmp_path, monkeypatch):
    assert ut.reattach_grace_minutes() == 10.0
    monkeypatch.setenv("HERMES_USER_TERMINAL_REATTACH_GRACE_MINUTES", "3")
    assert ut.reattach_grace_minutes() == 3.0
    for bad in ("0", "-1", "nan", "inf", "x"):
        monkeypatch.setenv("HERMES_USER_TERMINAL_REATTACH_GRACE_MINUTES", bad)
        assert ut.reattach_grace_minutes() == 10.0
    monkeypatch.setenv("HERMES_USER_TERMINAL_REATTACH_GRACE_MINUTES", "3")
    CFG["reattach_grace_minutes"] = 4
    assert ut.reattach_grace_minutes() == 4.0  # config wins over the env fallback
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    assert json.loads((job / "meta.json").read_text())["reattach_grace_minutes"] == 4


def test_persisted_grace_is_used_by_the_detached_check(tmp_path, monkeypatch):
    CFG["reattach_grace_minutes"] = 1
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    CFG.clear()  # the watchdog may not read config: meta carries the value
    _block(db)
    _unblock(db, ago=90)
    st = ut.watch_once(job, {})
    assert st and st["status"] == "withdrawn" and "1 min" in st["reason"], st


# ---------------------------------------------------------------- grace: unblock and new run

def test_unblock_keeps_job_for_grace_and_polls_never_reset_it(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db, ago=GRACE_S - 120)
    assert ut.watch_once(job, {}) is None
    before = (job / "attachment.json").read_bytes()
    # Polls by the chat session, by another card, and by the card's stale (ended) run attach nothing.
    for task, run, sid in ((None, None, "chat-1"), ("t_other", 30, None), ("t_card", 7, None)):
        res = _resume(monkeypatch, job, db, task, run, sid)
        assert res["status"] == "pending", res
    assert (job / "attachment.json").read_bytes() == before
    assert ut.watch_once(job, {}) is None
    _age_events(db, GRACE_S + 5)  # the same unblock, now older than the grace: polls did not extend it
    st = ut.watch_once(job, {})
    assert st and st["status"] == "withdrawn" and "unblocked" in st["reason"] and "grace" in st["reason"], st


def test_new_run_keeps_job_for_grace_then_withdraws_unattached(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _end_run(db, 7, "continued")
    _claim(db, 8, ago=60)  # a new run with no unblock (e.g. kanban_continue)
    assert ut.watch_once(job, {}) is None
    _age_events(db, GRACE_S + 5)
    st = ut.watch_once(job, {})
    assert st and st["status"] == "withdrawn" and f"newer run ({run_id(8)})" in st["reason"], st


@pytest.mark.parametrize("outcome", ["completed", "blocked", "scheduled", "review_requested"])
def test_later_run_that_ended_unattached_withdraws_at_once(tmp_path, monkeypatch, outcome):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    assert ut.watch_once(job, {}) is None  # within the grace
    _end_run(db, 8, outcome)  # explicit stop decision, not an infrastructure interruption
    st = ut.watch_once(job, {})
    assert st and st["status"] == "withdrawn" and f"run {run_id(8)} ended" in st["reason"], st


def test_incomplete_history_does_not_fall_back_to_current_run(tmp_path, monkeypatch):
    board = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, board)
    _claim(board, 9)
    del board.runs[7]
    before = {p.name: p.read_bytes() for p in job.iterdir()}
    with pytest.raises(RuntimeError, match='CP card lifecycle unavailable'):
        ut.watch_once(job, {})
    assert {p.name: p.read_bytes() for p in job.iterdir()} == before


def test_grace_starts_at_new_run_not_job_creation(tmp_path, monkeypatch):
    board = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, board)
    _claim(board, 9, ago=30)
    _, owner = ut._job_meta_owner(job)
    assert ut._board_check(owner, time.time() - 1200, ut.read_attachment(job)) is None


def test_watchdog_and_attach_share_decision_lock(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    assert ut._attach_lock(job)
    try:
        monkeypatch.setattr(ut, "ATTACH_LOCK_WAIT_S", 0.05)
        # Expiry cannot be committed while an attachment decision owns the lock.
        _age_events(db, GRACE_S + 5)
        assert ut.watch_once(job, {}) is None
        assert not (job / "withdraw").exists()
    finally:
        ut._attach_unlock(job)
    assert ut.watch_once(job, {})["status"] == "withdrawn"


@pytest.mark.parametrize("outcome", ["crashed", "blocked"])
def test_run_ending_before_attachment_lock_is_not_attached(tmp_path, monkeypatch, outcome):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    before = (job / "attachment.json").read_bytes()
    real = ut._attach_lock
    def ending_lock(job):
        _end_run(db, 8, outcome)
        return real(job)
    monkeypatch.setattr(ut, "_attach_lock", ending_lock)
    res = _resume(monkeypatch, job, db)
    assert res["attachment"]["attached"] is False
    assert (job / "attachment.json").read_bytes() == before


# ---------------------------------------------------------------- attaching

@pytest.mark.requires_core
def test_resumed_run_attaches_and_keeps_job_past_grace(cp_live, monkeypatch):
    # Preserve the positive legacy acceptance through real authenticated CP,
    # including the mandatory initial lease attachment before a prompt may open.
    # This is intentionally NOT weakened to expect the new immutable refusal.
    import uuid
    home, service, job, sid, card, run, token = cp_live
    assert cp_ut.attach_job(job, sid)['attached']
    meta_before = (job / 'meta.json').read_bytes()
    owner_before = (job / 'owner.json').read_bytes()
    later, later_token = str(uuid.uuid4()), str(uuid.uuid4())
    service.sql(f"""update card_runs set status='failed',outcome='continued',ended_at=now() where id='{run}';
        insert into card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at)
        values ('{later}','{card}','test-worker','{later_token}','running','{sid}',now()+interval '1 hour',now()+interval '1 hour',now());
        update cards set current_run_id='{later}',lease_token='{later_token}' where id='{card}';""")
    monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', later)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', later_token)
    res = json.loads(cp_ut.handle({'job_id': job.name, 'wait_s': 1}, session_id=sid))
    assert res['status'] == 'pending' and res['attachment']['attached'] is True and res['attachment']['run_id'] == later, res
    att = cp_ut.read_attachment(job)
    assert att['run_id'] == later and att['task_id'] == card
    assert (job / 'meta.json').read_bytes() == meta_before and (job / 'owner.json').read_bytes() == owner_before
    meta, owner = cp_ut._job_meta_owner(job)
    assert cp_ut._board_check(owner, meta['created'], att, now=time.time()+GRACE_S*3) is None
    st = {'status': 'ran', 'exit_code': 0}
    assert cp_ut._take_final(job, st)
    out = json.loads(cp_ut.handle({'job_id': job.name, 'wait_s': 1}, session_id=sid))
    assert out['status'] == 'ran' and out['exit_code'] == 0


def test_attachment_is_recorded_before_the_sweep_and_check(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db, ago=60)
    _claim(db, 8, ago=60)
    seen = []
    real = ut.sweep_jobs
    monkeypatch.setattr(ut, "sweep_jobs", lambda skip=None: (seen.append(ut.read_attachment(job)["run_id"]),
                                                             real(skip=skip))[1])
    _resume(monkeypatch, job, db, "t_card", 8)
    assert seen == [run_id(8)]


def test_attach_refused_for_other_card_board_or_stale_run(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db, ago=60)
    _claim(db, 9)
    _claim(db, 8, ago=60)
    before = (job / 'attachment.json').read_bytes()
    for task, run in (('t_other', 8), ('t_card', 7), ('t_card', 9)):
        res = _resume(monkeypatch, job, db, task, run)
        assert res['attachment']['attached'] is False, res
        assert (job / 'attachment.json').read_bytes() == before
    with monkeypatch.context() as foreign:
        foreign.setattr(db, 'store_id', 'foreign-store')
        res = _resume(foreign, job, db)
        assert res['attachment']['attached'] is False, res
        assert (job / 'attachment.json').read_bytes() == before
    _age_events(db, GRACE_S + 5)
    st = ut.watch_once(job, {})
    assert st and st["status"] == "withdrawn", st


def test_session_caller_cannot_attach(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    before = (job / "attachment.json").read_bytes()
    res = _resume(monkeypatch, job, db, None, None, "chat-1")
    assert res["attachment"]["attached"] is False and "authenticated attachment refused" in res["attachment"]["why"], res
    assert (job / "attachment.json").read_bytes() == before


def test_attached_run_that_ended_cannot_reattach(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    assert _resume(monkeypatch, job, db, "t_card", 8)["attachment"]["attached"] is True
    before = (job / "attachment.json").read_bytes()
    # run 8 has ended (the row is closed) although tasks.current_run_id still names it (mid-transition)
    db.runs[8].update(status='ended', outcome='crashed', ended_at=stamp(time.time()))
    res = _resume(monkeypatch, job, db, "t_card", 8)
    assert res["attachment"]["attached"] is False and "authenticated attachment refused" in res["attachment"]["why"], res
    assert (job / "attachment.json").read_bytes() == before


def test_grace_counts_from_the_earliest_unacknowledged_event(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db, ago=GRACE_S + 30)  # unblocked long ago ...
    _claim(db, 8, ago=60)  # ... a run started only a minute ago and never attached: no fresh grace
    st = ut.watch_once(job, {})
    assert st and st["status"] == "withdrawn" and "unblocked" in st["reason"], st


def test_attach_after_grace_elapsed_is_refused_and_withdrawn(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db, ago=GRACE_S + 30)
    _claim(db, 8, ago=GRACE_S + 30)
    res = _resume(monkeypatch, job, db, "t_card", 8)
    assert res["attachment"]["attached"] is False and res["status"] == "withdrawn", res


def test_attachment_sidecar_is_atomic_locked_and_never_moves_back(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    db.caller(monkeypatch, run=8)
    errs = []

    def go():
        try:
            assert ut.attach_job(job)["attached"] is True
        except Exception as e:  # noqa: BLE001
            errs.append(e)
    ths = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ths]
    [t.join(10) for t in ths]
    assert errs == []
    first = json.loads((job / "attachment.json").read_text())
    assert first["run_id"] == run_id(8)
    assert not list(job.glob(".attachment*")) and not (job / "attachment.lock").exists()
    # a stale lock (crashed holder) does not block the next attach
    (job / "attachment.lock").mkdir()
    (job / "attachment.lock" / "owner").write_text("999999 Mon Jan  1 00:00:00 2001\n")
    assert ut.attach_job(job)["attached"] is True
    # writes are tmp + os.replace (atomic), never in place
    replaced = []
    real_replace = ut.os.replace
    monkeypatch.setattr(ut.os, "replace", lambda a, b: (replaced.append((Path(a).name, Path(b).name)),
                                                        real_replace(a, b))[1])
    assert ut.attach_job(job)["attached"] is True
    assert replaced == [("attachment-observation.tmp", "attachment-observation.json"),
                        ("attachment.tmp", "attachment.json")]
    monkeypatch.setattr(ut.os, "replace", real_replace)
    # a live holder of attachment.lock (another process) is waited for, never overridden
    holder = subprocess.Popen(["sleep", "30"])
    try:
        (job / "attachment.lock").mkdir()
        (job / "attachment.lock" / "owner").write_text(f"{holder.pid} {ut._proc_start(holder.pid)}\n")
        monkeypatch.setattr(ut, "ATTACH_LOCK_WAIT_S", 0.3)
        before = (job / "attachment.json").read_bytes()
        res = ut.attach_job(job)
        assert res["attached"] is False and "in progress" in res["why"]
        assert (job / "attachment.json").read_bytes() == before
    finally:
        holder.kill()
        holder.wait()
    import shutil
    shutil.rmtree(job / "attachment.lock")
    # A previous caller cannot move a transferred lease back to its origin.
    before = (job / 'attachment.json').read_bytes()
    db.caller(monkeypatch, run=7)
    assert ut.attach_job(job)['attached'] is False
    assert (job / 'attachment.json').read_bytes() == before


def test_forged_attachment_for_another_card_fails_closed(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db, ago=GRACE_S + 5)
    path = job / 'attachment.json'
    path.write_text(json.dumps({**ut.read_attachment(job), 'card_id': 't_other', 'event_cursor': 10**6}))
    before = path.read_bytes()
    with pytest.raises(PermissionError, match='foreign or malformed'):
        ut.watch_once(job, {})
    assert path.read_bytes() == before
    assert not (job / 'withdraw').exists() and not (job / 'final.lock').exists()


# ---------------------------------------------------------------- unchanged immediate withdrawals

@pytest.mark.parametrize("status", ["done", "archived"])
def test_done_or_archived_withdraws_at_once_even_attached_in_grace(tmp_path, monkeypatch, status):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    assert _resume(monkeypatch, job, db, "t_card", 8)["attachment"]["attached"] is True
    db.status = status
    st = ut.watch_once(job, {})
    assert st and st["status"] == "withdrawn" and f"is {status}" in st["reason"], st


def test_explicit_withdraw_and_max_age_still_apply_when_attached(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    other = _owned_job(tmp_path, monkeypatch, db)
    _block(db)
    _unblock(db)
    _claim(db, 8)
    for j in (job, other):
        assert _resume(monkeypatch, j, db, "t_card", 8)["attachment"]["attached"] is True
    res = json.loads(ut.handle({"action": "withdraw", "job_id": job.name, "reason": "not needed"}))
    assert res["status"] == "withdrawn" and res["reason"] == "not needed"
    meta = json.loads((other / "meta.json").read_text())
    meta["created"] = time.time() - meta["max_wait_minutes"] * 60 - 5
    (other / "meta.json").write_text(json.dumps(meta))
    st = ut.watch_once(other, {})
    assert st and st["status"] == "withdrawn" and st["reason"].startswith("expired after 120 min"), st


# ---------------------------------------------------------------- guidance

def test_guidance_says_withdraw_immediately_and_how_to_reattach(tmp_path, monkeypatch):
    d = ut.SCHEMA["description"]
    assert "withdraw it immediately" in d and "reattach_grace_minutes" in d and "job_id" in d
    db = _board(tmp_path)
    job = _owned_job(tmp_path, monkeypatch, db)
    res = _resume(monkeypatch, job, db, "t_card", 7)
    assert "withdraw it immediately" in res["note"]
    assert "explicit typed enrollment" in res["note"] and "not authority" in res["note"]
    plain = ut.create_job("true", "", str(tmp_path))
    assert "withdraw it immediately" in ut.wait_for(plain, 0)["note"]


# ---------------------------------------------------------------- real runner under a pty

def _spawn_runner(job: Path):
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["SHELL"] = "/bin/bash"
        os.execv("/bin/bash", ["/bin/bash", str(job / "runner.sh"), str(job)])
    return pid, fd


def _pump(fd: int, buf: list, until=lambda: False, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline and not until():
        if select.select([fd], [], [], 0.1)[0]:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                return
            if not chunk:
                return
            buf.append(chunk)


def _screen(buf: list) -> bytes:
    return b"".join(buf)


def _finish(pid: int, fd: int, buf: list, timeout: float = 15) -> None:
    deadline = time.time() + timeout
    answered = False
    while time.time() < deadline:
        if select.select([fd], [], [], 0.1)[0]:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf.append(chunk)
        if not answered and b"Press Enter" in _screen(buf):
            os.write(fd, b"\n")
            answered = True
    _reap(pid, fd)


def _reap(pid: int, fd: int, timeout: float = 10.0) -> None:
    """SIGKILL the runner and reap it while draining the pty: on macOS a session leader's exit waits for its
    terminal's unread output, so a bare waitpid can hang forever."""
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            break
        if done:
            break
        if select.select([fd], [], [], 0.05)[0]:
            try:
                os.read(fd, 65536)
            except OSError:
                pass
    try:
        os.close(fd)
    except OSError:
        pass


def _kill_group(job: Path) -> None:
    ident = ut._cmd_ident(job)
    if ident:
        try:
            os.killpg(ident[0], signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


@needs_bsd_script
def test_pty_running_sleep30_blocked_unblocked_attached_then_ran(tmp_path, monkeypatch):
    db = _board(tmp_path)
    job = _runner_job(tmp_path, monkeypatch, db, "sleep 30; echo slept-ok", confirm=False)
    buf: list = []
    pid, fd = _spawn_runner(job)
    worker = ThreadPoolExecutor(max_workers=1)
    watch = worker.submit(ut.watchdog, job, interval=0.2, max_s=60)
    try:
        _pump(fd, buf, until=lambda: (job / "cmd.pgid").exists())
        assert _status(job) == "running"
        t0 = time.time()
        _block(db)  # run 7 blocks to wait on the user while its command runs
        _pump(fd, buf, until=lambda: time.time() - t0 >= 5, timeout=6)
        _unblock(db)  # at +5 s
        _claim(db, 8)
        _pump(fd, buf, timeout=1.5)  # watchdog observes the unblock and claim
        assert _status(job) == "running" and not (job / "withdraw").exists()
        res = _resume(monkeypatch, job, db, "t_card", 8)
        assert res["status"] == "running" and res["attachment"]["attached"] is True, res
        _finish(pid, fd, buf, timeout=45)
        st = ut.wait_for(job, 0)
        assert st["status"] == "ran" and st["exit_code"] == 0 and "slept-ok" in st["output"], st
        assert b"Hermes withdrew" not in _screen(buf)
        assert watch.result(timeout=20)["status"] == "ran"
    finally:
        _kill_group(job)
        _reap(pid, fd)
        worker.shutdown()


@needs_bsd_script
def test_pty_pending_prompt_unblock_attach_then_authorize_runs(tmp_path, monkeypatch):
    db = _board(tmp_path)
    marker = tmp_path / "RAN"
    job = _runner_job(tmp_path, monkeypatch, db, f"touch {marker}", confirm=True)
    buf: list = []
    pid, fd = _spawn_runner(job)
    try:
        _pump(fd, buf, until=lambda: b"Run it?" in _screen(buf))
        assert b"Run it?" in _screen(buf)
        _block(db)
        _unblock(db)
        _claim(db, 8)
        res = _resume(monkeypatch, job, db, "t_card", 8)
        assert res["status"] == "pending" and res["attachment"]["attached"] is True, res
        os.write(fd, b"y\n")
        _finish(pid, fd, buf)
        st = ut.wait_for(job, 0)
        assert st["status"] == "ran" and st["exit_code"] == 0, st
        assert marker.exists() and b"Hermes withdrew" not in _screen(buf)
    finally:
        _kill_group(job)
        _reap(pid, fd)


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@needs_bsd_script
@pytest.mark.parametrize("trigger", ["later_run_ended", "grace_expired"])
def test_pty_unattached_end_or_grace_kills_group_and_window_says_so(tmp_path, monkeypatch, trigger):
    db = _board(tmp_path)
    child_f = tmp_path / "child"
    job = _runner_job(tmp_path, monkeypatch, db, f"sleep 300 & echo $! > {child_f}; sleep 300; touch {tmp_path}/after",
                     confirm=False)
    buf: list = []
    pid, fd = _spawn_runner(job)
    child = None
    try:
        _pump(fd, buf, until=lambda: child_f.exists() and child_f.read_text().strip() != "", timeout=15)
        child = int(child_f.read_text())
        assert not _gone(child)
        _block(db)
        _unblock(db)
        _claim(db, 8)
        assert ut.watch_once(job, {}) is None  # within the grace: the command keeps running
        assert not _gone(child)
        if trigger == "later_run_ended":
            _end_run(db, 8, "blocked")
            want = f"run {run_id(8)} ended"
        else:
            _age_events(db, GRACE_S + 5)
            want = "grace"
        st = ut.watch_once(job, {})
        assert st and st["status"] == "withdrawn" and want in st["reason"], st
        deadline = time.time() + 5
        while time.time() < deadline and not _gone(child):
            time.sleep(0.05)
        assert _gone(child), "the command's process group survived"
        _pump(fd, buf, until=lambda: b"Nothing else to do here." in _screen(buf), timeout=10)
        assert f"Hermes withdrew this request: {st['reason']}".encode()[:60] in _screen(buf)
        assert not (tmp_path / "after").exists()
        assert ut.wait_for(job, 0)["status"] == "withdrawn"
    finally:
        if child:
            try:
                os.kill(child, 9)
            except ProcessLookupError:
                pass
        _kill_group(job)
        _reap(pid, fd)
