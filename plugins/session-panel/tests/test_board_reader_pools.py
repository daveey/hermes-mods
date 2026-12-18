"""BoardLane reuses execution capacity, never per-batch reader snapshots."""
import threading
import time

import pytest
from test_core_readers import api


def test_lane_batches_reuse_all_executor_threads(api, tmp_path, monkeypatch):
    class Readers(api.CoreReaders):
        def __init__(self):
            super().__init__(state_db=tmp_path / 'state.db')

    core = api._load_feed()
    feed = core.Feed(Readers(), emit=lambda _: None)
    lane = core.BoardLane(feed, Readers)
    readers, threads = [], []

    def scope(reader, sessions):
        import contextlib

        @contextlib.contextmanager
        def batch():
            assert getattr(reader._local, 'batch', None) is None
            assert not reader._aurora_sessions_cache
            reader._aurora_sessions_cache['S'] = (0, {'id': 'S'})
            reader._local.batch = {'generation': len(readers)}
            readers.append(reader)
            io = reader._read_pool()
            deadline = time.monotonic() + 5
            io.submit(threading.get_ident, deadline).result(timeout=5)
            io.translate(threading.get_ident, deadline)
            io.coordinate(threading.get_ident).result(timeout=5)
            cards = reader._card_read_pool()
            cards.submit(threading.get_ident).result(timeout=5)
            threads.append((id(io.pool), id(io.translators), id(io.coordinators), id(cards)))
            try:
                yield
            finally:
                reader._local.batch = None
        return batch()

    monkeypatch.setattr(Readers, 'batch', scope)
    try:
        for _ in range(4):
            lane._read_batch([])
        assert len(set(threads)) == 1
        assert len({id(r) for r in readers}) == 4
        assert all(r._retired and not r._aurora_sessions_cache for r in readers)
        assert all(getattr(r._local, 'batch', None) is None for r in readers)
        owner = lane._reader_owner.owner
        io, cards = owner._aurora_io, owner._card_pool
        assert not io._closed.is_set() and not cards._shutdown
        for reader in readers:
            with pytest.raises(RuntimeError, match='retired'):
                reader._read_pool()
            with pytest.raises(RuntimeError, match='retired'):
                reader._card_read_pool()
    finally:
        lane.close()
        feed.readers.retire()
    lane.close()
    assert all(p._shutdown for p in (io.pool, io.translators, io.coordinators, cards))
    late = lane.reader_factory()
    try:
        with pytest.raises(RuntimeError, match='retired'):
            late._read_pool()
        with pytest.raises(RuntimeError, match='retired'):
            late._card_read_pool()
    finally:
        late.retire()


def test_retired_batch_rejects_transport_after_waiting_for_admission(api, tmp_path):
    class Readers(api.CoreReaders):
        def __init__(self):
            super().__init__(state_db=tmp_path / 'state.db')

    factory = Readers.board_reader_factory()
    reader = factory()
    io = reader._read_pool()
    acquired, resume, called = threading.Event(), threading.Event(), threading.Event()
    errors = []
    original = io.slots

    class PausedSlots:
        def acquire(self, **kwargs):
            result = original.acquire(**kwargs)
            acquired.set()
            assert resume.wait(5)
            return result

        def release(self):
            original.release()

    io.slots = PausedSlots()

    def submit():
        try:
            io.submit(called.set, time.monotonic() + 5).result(timeout=5)
        except RuntimeError as exc:
            errors.append(str(exc))

    worker = threading.Thread(target=submit)
    worker.start()
    try:
        assert acquired.wait(5)
        reader.retire()
        resume.set()
        worker.join(5)
        assert not worker.is_alive()
        assert errors == ['Aurora panel reader is retired']
        assert not called.is_set()
        # Retirement released its reservation without shutting down the owner.
        owner_io = factory.owner._read_pool()
        for _ in range(api._AURORA_READ_WORKERS):
            assert owner_io.slots.acquire(timeout=1)
        for _ in range(api._AURORA_READ_WORKERS):
            owner_io.slots.release()
        assert owner_io.submit(lambda: 42, time.monotonic() + 5).result() == 42
    finally:
        resume.set()
        worker.join(5)
        reader.retire()
        factory.close()


def test_retiring_batch_keeps_outstanding_io_bounded(api, tmp_path):
    class Readers(api.CoreReaders):
        def __init__(self):
            super().__init__(state_db=tmp_path / 'state.db')

    factory = Readers.board_reader_factory()
    release = threading.Event()
    readers = [factory(), factory()]
    io = readers[0]._read_pool()
    futures = []
    started = threading.Barrier(api._AURORA_READ_WORKERS + 1)

    def blocked():
        started.wait(5)
        return release.wait(5)
    try:
        for _ in range(api._AURORA_READ_WORKERS):
            futures.append(io.submit(blocked, time.monotonic() + 5))
        started.wait(5)  # every worker is running before retirement
        readers[0].retire()
        assert readers[1]._read_pool().pool is io.pool
        with pytest.raises(TimeoutError):
            readers[1]._read_pool().submit(lambda: None, time.monotonic() + 0.02)
    finally:
        release.set()
        for future in futures:
            future.result(timeout=5)
        for reader in readers:
            reader.retire()
        factory.close()
