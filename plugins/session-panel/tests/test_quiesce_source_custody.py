"""A mode/reload drain may not ignore off-lane snapshot readers."""
import threading
from types import SimpleNamespace as NS

import pytest
from test_fact_lifecycle import api


def owner(**kw):
    values = dict(lock=threading.RLock(), active={}, acquiring={},
                  service_worker=None, service_stop=threading.Event(),
                  service_wake=threading.Event(), closed=False, predecessor=None)
    values.update(kw)
    return NS(**values)


@pytest.mark.parametrize('role', ['acquiring', 'active', 'ancestor'])
def test_source_reader_holds_cutover_until_thread_exit(api, role):
    f = api._load_feed().PROCESS_FEED
    entered, release = threading.Event(), threading.Event()
    def reader():
        entered.set()
        release.wait(3)
    worker = threading.Thread(target=reader)
    lane = owner()
    if role == 'ancestor':
        lane.predecessor = NS(owner=owner(), workers=(worker,), parent=None)
    else:
        getattr(lane, role)['held'] = worker
    f._source_coordinator = f._board_lane = lane
    worker.start()
    assert entered.wait(1)
    try:
        assert not api._quiesce(f, timeout=.02)
        assert lane.closed and lane.service_stop.is_set()
        assert f._successor is None
    finally:
        release.set()
        worker.join(2)
    assert api._quiesce(f, timeout=.2)


@pytest.mark.parametrize('ancestral', [False, True])
def test_pending_installer_keeps_custody_without_polling(api, ancestral):
    f = api._load_feed().PROCESS_FEED
    installer = NS(installing=True, installers=(), predecessor=None, closed=False,
                   pending_install=True, feed=f)
    lane = (NS(installing=False, installers=(installer,), predecessor=None,
               closed=False, pending_install=True, feed=f) if ancestral else installer)
    f._source_coordinator = f._board_lane = lane
    assert not api._quiesce(f, timeout=.02)
    assert lane.closed and installer.closed
    assert f._successor is None
    installer.installing = False
    assert api._quiesce(f, timeout=.2)


def test_source_without_board_alias_is_drained(api):
    f = api._load_feed().PROCESS_FEED
    lane = owner()
    f._source_coordinator = lane
    assert api._quiesce(f, timeout=.1)
    assert lane.closed and lane.service_stop.is_set()


def test_coordinator_lock_uses_whole_drain_deadline(api):
    f = api._load_feed().PROCESS_FEED
    lane = owner()
    f._source_coordinator = f._board_lane = lane
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def lock_holder():
        with lane.lock:
            entered.set()
            release.wait(3)
    holder = threading.Thread(target=lock_holder)
    holder.start()
    assert entered.wait(1)
    result = []
    def drain():
        result.append(api._quiesce(f, timeout=.02))
        finished.set()
    draining = threading.Thread(target=drain)
    draining.start()
    try:
        assert finished.wait(.5), 'drain waited without its deadline'
        assert result == [False]
    finally:
        release.set()
        holder.join(2)
        draining.join(2)


def test_pending_owner_published_by_exiting_lane_is_rechecked(api):
    f = api._load_feed().PROCESS_FEED
    replacement = owner()
    def final_install():
        f.stopped.wait(2)
        with f.lock:
            f._source_coordinator = f._board_lane = replacement
    worker = threading.Thread(target=final_install)
    f._board_thread = worker
    worker.start()
    try:
        assert api._quiesce(f, timeout=.5)
        assert replacement.closed and replacement.service_stop.is_set()
    finally:
        f.stopped.set()
        worker.join(2)
