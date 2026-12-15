"""A batch shares membership, not speculative detail demand for hidden chats."""
import threading
import time
import pytest
from test_core_readers import api

from test_cards_batch import CountingCP, _current_core_reader


def test_batch_does_not_start_unserved_lineage_details(tmp_path, monkeypatch):
    cp = CountingCP(12)
    _, reader = _current_core_reader(monkeypatch, tmp_path, cp)
    unrelated = threading.Event()
    release = threading.Event()
    original = cp.get_card

    def get_card(cid):
        if cid.startswith('S') and not cid.startswith('S0-'):
            unrelated.set()
            assert release.wait(5)
        return original(cid)

    cp.get_card = get_card
    monkeypatch.setattr(reader, '_aurora_session_rows', lambda ids, **kw: {
        s: {'_lineage_ids': [s]} for s in ids})
    try:
        with reader.batch([f'S{i}' for i in range(12)]):
            # Give admitted speculation a chance to start before foreground work.
            assert not unrelated.wait(.2)
            rows = reader.linked(['S0'])
            records = reader.cards_batch([(row['id'], row['board']) for row in rows])
            assert {rec['detail']['task']['id'] for rec in records} == {'S0-a', 'S0-b'}
            assert not unrelated.is_set()
            # The next served chat still receives its real detail reads.
            release.set()
            rows = reader.linked(['S1'])
            assert all(reader.cards_batch([(row['id'], row['board']) for row in rows]))
            assert unrelated.is_set()
    finally:
        release.set()
        reader.retire()


@pytest.mark.parametrize('lane', ['raw', 'translation'])
def test_retired_pool_refuses_before_executor_admission(api, monkeypatch, lane):
    io = api._AuroraReadPool()
    io.shutdown()
    executor = io.pool if lane == 'raw' else io.translators
    monkeypatch.setattr(executor, 'submit', lambda *a: pytest.fail('submitted after shutdown'))
    call = io.submit if lane == 'raw' else io.translate
    with pytest.raises(RuntimeError, match='reader is retired'):
        call(lambda: None, time.monotonic() + 10)
    slot = io.slots if lane == 'raw' else io.translation_slot
    assert all(slot.acquire(blocking=False) for _ in range(api._AURORA_READ_WORKERS))
    io.shutdown()  # idempotent
    monkeypatch.setattr(io.coordinators, 'submit',
                        lambda *a: pytest.fail('coordinator submitted after shutdown'))
    with pytest.raises(RuntimeError, match='reader is retired'):
        io.coordinate(lambda: None)


@pytest.mark.parametrize('lane', ['raw', 'translation'])
def test_shutdown_between_slot_reservation_and_submit(api, monkeypatch, lane):
    io = api._AuroraReadPool()
    slot = io.slots if lane == 'raw' else io.translation_slot
    executor = io.pool if lane == 'raw' else io.translators
    acquire = slot.acquire

    def retire_after_reserving(*args, **kwargs):
        reserved = acquire(*args, **kwargs)
        io.shutdown()
        return reserved

    monkeypatch.setattr(slot, 'acquire', retire_after_reserving)
    monkeypatch.setattr(executor, 'submit',
                        lambda *a: pytest.fail('executor admitted work after retirement'))
    call = io.submit if lane == 'raw' else io.translate
    with pytest.raises(RuntimeError, match='reader is retired'):
        call(lambda: None, time.monotonic() + 10)
    # The rejected submission returns its reservation; shutdown must not leak it.
    assert all(acquire(blocking=False) for _ in range(api._AURORA_READ_WORKERS))


def test_shutdown_cancels_queued_coordinators_without_waiting(api):
    io = api._AuroraReadPool()
    release = threading.Event()
    started = threading.Barrier(api._AURORA_READ_WORKERS + 1)

    def blocked():
        started.wait(timeout=5)
        assert release.wait(5)

    workers = [io.coordinate(blocked) for _ in range(api._AURORA_READ_WORKERS)]
    queued = None
    try:
        started.wait(timeout=5)
        queued = io.coordinate(lambda: pytest.fail('cancelled work ran'))
        before = time.monotonic()
        io.shutdown()
        assert time.monotonic() - before < 1
        assert queued.cancelled()
    finally:
        release.set()
        for worker in workers:
            worker.result(timeout=5)
        io.shutdown()
