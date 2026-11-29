"""Real snapshot owners retain reader custody across the API drain gate."""
import threading

import pytest
from test_core_readers import api, board, kanban_db
from test_feed import feedmod
from test_source_coordinator_core import compose, drain, readers_for, strict_empty


def test_quiesce_refuses_older_source_without_full_call_accounting(api, board, monkeypatch):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    f = feedmod.Feed(r, emit=lambda _: None)
    lane = compose(f, r)
    # A prior API/source generation cannot retrospectively account for callers
    # already inside full(). No workers visible is not proof those readers exited.
    monkeypatch.setattr(type(lane), 'FULL_CALL_CUSTODY', False, raising=False)
    try:
        assert not api._quiesce(f, timeout=.02)
        assert f.stopped.is_set() and f._successor is None
    finally:
        f.stopped.set(); lane.close(); r.release(); conn.close()


@pytest.mark.parametrize('role', ['local', 'external', 'projection'])
def test_quiesce_real_completed_reader_waits_for_exit(api, board, monkeypatch, role):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    monkeypatch.setattr(r, 'external_capture', strict_empty)
    kanban_db.create_task(conn, title='Owned work', session_id='S')
    f = feedmod.Feed(r, emit=lambda _: None)
    f.watch(['S'])
    lane = compose(f, r)
    f.changes(['S']); drain(lane)
    entered, release = threading.Event(), threading.Event()
    errors = []
    name = '_project' if role == 'projection' else '_acquisition'
    original = getattr(lane, name)
    def held(*args):
        try:
            original(*args)
            entered.set()
            assert release.wait(5)
        except BaseException as exc:
            errors.append(exc)
    monkeypatch.setattr(lane, name, held)
    worker = None
    try:
        if role == 'projection':
            with lane.lock:
                lane._queue(['S'])
            lane.service()
            worker = lane.active['S']
        else:
            with lane.lock:
                setattr(lane, '_' + role + '_requested', True)
            lane.step()
            worker = lane.acquiring[role]
        assert entered.wait(3)
        with lane.lock:
            lane._queue(['S'])
            pending = dict(lane.pending)
        epoch = f.epoch
        assert not api._quiesce(f, timeout=.02)
        assert lane.closed and lane.service_stop.is_set()
        assert f.epoch == epoch and f._successor is None
        assert lane._retired_pending == pending
        release.set(); worker.join(2)
        assert not worker.is_alive() and not errors
        assert api._quiesce(f, timeout=.2)
        lane.retire()
        assert lane._retired_pending == pending
    finally:
        release.set()
        if worker is not None:
            worker.join(2)
        f.stopped.set(); lane.close(); r.release(); conn.close()


def test_quiesce_direct_full_reader_not_pool_thread_lifetime(api, board, monkeypatch):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    monkeypatch.setattr(r, 'external_capture', strict_empty)
    f = feedmod.Feed(r, emit=lambda _: None)
    f.watch(['S'])
    lane = compose(f, r)
    f.changes(['S']); drain(lane)
    entered, release, done, exit_pool = (threading.Event() for _ in range(4))
    original = r.panel_inputs
    errors = []
    def inputs(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(r, 'panel_inputs', inputs)
    def caller():
        try:
            f.compute('S')
        except RuntimeError as exc:
            errors.append(str(exc))
        finally:
            done.set()
        exit_pool.wait(5)
    thread = threading.Thread(target=caller)
    thread.start()
    assert entered.wait(2)
    try:
        assert not api._quiesce(f, timeout=.02)
        release.set()
        assert done.wait(2) and thread.is_alive()
        assert api._quiesce(f, timeout=.2), 'idle pool thread is not reader custody'
        assert errors == ['snapshot owner stopped']
        with pytest.raises(RuntimeError, match='snapshot owner stopped'):
            f.compute('S')
    finally:
        release.set(); exit_pool.set(); thread.join(2)
        f.stopped.set(); lane.close(); r.release(); conn.close()


def test_quiesce_real_pending_reader_constructor_releases_before_retry(api, board, monkeypatch):
    path, conn = board
    r = readers_for(api, path, monkeypatch)
    f = feedmod.Feed(r, emit=lambda _: None)
    pending = f._source_module().PendingSourceOwner(f, gateway='fixture', profile='default', predecessor=None)
    f._source_coordinator = f._board_lane = pending
    entered, release, released = threading.Event(), threading.Event(), threading.Event()
    class Candidate:
        def release(self):
            released.set()
    def factory():
        entered.set()
        assert release.wait(5)
        return Candidate()  # capability failure still requires release before installing clears
    thread = threading.Thread(target=f.ensure_snapshot_service, args=('new', factory))
    thread.start()
    assert entered.wait(2)
    try:
        assert not api._quiesce(f, timeout=.02)
        assert pending.installing and pending.closed and not released.is_set()
        release.set(); thread.join(2)
        assert not thread.is_alive() and released.is_set()
        assert not pending.installing and f._source_coordinator is pending
        assert api._quiesce(f, timeout=.2)
    finally:
        release.set(); thread.join(2)
        f.stopped.set(); r.release(); conn.close()
