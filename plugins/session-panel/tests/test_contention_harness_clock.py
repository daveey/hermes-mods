"""Contention harness clock keeps Feed's scheduler retries real (B3b, UNACTIVATED).

Feed reads one clock for presentation and for source/role/projection retry
deadlines. The contention harness once pinned it to a constant, which silently
disabled every finite retry: a local capture interrupted at its 2 s deadline
under contention was never retried, and the whole window ended with the local
scope missing. These tests drive the real service loop (no manual clock moves)
through disposable CoreReaders.
"""
import sqlite3
import threading
import time

from test_source_coordinator_core import api, board, kanban_db, readers_for, feedmod, compose, drain, strict_empty
from contention_snapshot import harness_clock, PRESENTATION_BASE


def test_harness_clock_starts_at_pinned_epoch_and_advances_with_monotonic_time():
    ticks = iter([100.0, 100.0, 100.25, 107.5])
    clock = harness_clock(monotonic=lambda: next(ticks))
    assert clock() == PRESENTATION_BASE
    assert clock() == PRESENTATION_BASE + 0.25
    assert clock() == PRESENTATION_BASE + 7.5


def _interrupted_local_capture_is_retried_by_service(api, board, monkeypatch, clock):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    monkeypatch.setattr(r, 'external_capture', strict_empty)
    kanban_db.create_task(conn, title='Local work', session_id='S')
    original = r.capture_local
    calls, retried = [], threading.Event()
    fail_next = [False]

    def capture_local(*args, **kwargs):
        calls.append(time.monotonic())
        if fail_next[0]:
            fail_next[0] = False
            # What the capture's progress handler raises at its deadline.
            raise sqlite3.OperationalError('interrupted')
        if len(calls) > 1 and not fail_next[0]:
            retried.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(r, 'capture_local', capture_local)
    f = feedmod.Feed(r, emit=lambda _: None, clock=clock)
    f.watch(['S'])
    lane = compose(f, r)
    try:
        f.changes(['S']); drain(lane)
        source = lane.sources[0]
        assert not lane.store.pending(source)
        # A new local write whose capture is interrupted at its deadline.
        calls.clear(); fail_next[0] = True
        conn.execute('UPDATE tasks SET title=?', ('Changed under contention',)); conn.commit()
        drain(lane)
        assert len(calls) == 1 and lane.store.pending(source)
        # Hold the source unchanged from here: only the scheduler's own retry
        # may capture again. Then let the real service loop run.
        stamp = lane._local_stamp
        monkeypatch.setattr(r, 'board_stamps', lambda: stamp)
        lane.start_service()
        recovered = retried.wait(3)
        deadline = time.monotonic() + 3
        while recovered and lane.store.pending(source) and time.monotonic() < deadline:
            time.sleep(.02)
        return recovered, len(calls), lane.store.pending(source)
    finally:
        f.stopped.set(); lane.service_stop.set(); lane.service_wake.set(); lane.close(); r.release(); conn.close()


def test_harness_clock_lets_service_retry_an_interrupted_local_capture(api, board, monkeypatch):
    recovered, calls, pending = _interrupted_local_capture_is_retried_by_service(
        api, board, monkeypatch, harness_clock())
    assert recovered and calls == 2, 'interrupted local capture was never retried by the service loop'
    assert not pending, 'local scope still missing after the retry'


def test_constant_clock_control_never_retries(api, board, monkeypatch):
    # Control documenting the harness defect: the former constant clock never
    # reaches any backoff deadline, so the retry above never fires.
    recovered, calls, pending = _interrupted_local_capture_is_retried_by_service(
        api, board, monkeypatch, lambda: PRESENTATION_BASE)
    assert not recovered and calls == 1 and pending
