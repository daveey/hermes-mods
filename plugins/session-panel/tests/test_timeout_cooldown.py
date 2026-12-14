"""Timeout recovery cannot be rearmed at source-write frequency."""
import threading
import time
from types import SimpleNamespace

from test_cards_batch import _load_api
from test_mitigation import _api, _duty_feed
from test_board_batch import setup


def test_feed_timeouts_back_off_under_continuous_writes_and_reset(monkeypatch):
    api = _api(monkeypatch)
    clock = [100.0]
    f, ticks, _ = _duty_feed(api, monkeypatch, clock, cold=True)
    beats = []
    f.beat = lambda: beats.append(clock[0])
    f.heartbeat_s = 20
    f.stopped.is_set = lambda: len(ticks) >= 9
    def tick():
        ticks.append(clock[0])
        if len(ticks) != 7:
            raise TimeoutError('pass deadline')
    f.tick = tick
    api._run(f)
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert gaps[:6] == [6, 12, 24, 48, 96, 120]
    assert gaps[6:] == [3, 6]  # success clears consecutive timeout history
    assert max(b - a for a, b in zip(beats, beats[1:])) <= 20


def test_board_timeout_source_admission_preserves_per_session_cooldown(monkeypatch):
    f, lane = setup(monkeypatch, chats=('S1', 'S2'))
    clock = [100.0]
    f.clock = lambda: clock[0]
    lane.capacity = 0  # manually drive completions; no racing background reads
    token = f._watch_tokens['S1']
    monkeypatch.setattr(f, 'compute', lambda *a, **kw: (_ for _ in ()).throw(TimeoutError('deadline')))
    for delay in (6, 12, 24, 48, 96, 120, 120):
        lane._read('S1', token, f.bundles['S1']['bundle'], 0, reader=f.readers)
        lane.service()
        due = lane.retries['S1'][1]
        assert due == clock[0] + delay
        lane._admit({'S1', 'S2'}, 0)
        assert lane.retries['S1'][1] == due
        assert 'S2' not in lane.retries  # healthy owners are not held back
        clock[0] = due
    lane.completed.put(('S1', token, None, time.monotonic()))
    lane.pending.clear()
    lane.service()
    assert 'S1' not in lane.timeout_counts
    assert 'S1' not in lane.retries
    lane.close()


def test_long_lineage_prefetch_fits_absolute_pass_budget():
    api = _load_api()
    calls = []
    class Client:
        def list_cards(self, **kwargs):
            time.sleep(.02)
            calls.append(kwargs)
            return []
    shared = api._AuroraPassReads(Client(), deadline=time.monotonic() + .8)
    try:
        shared.prefetch([[f'S{i}' for i in range(50)]], {'ready'}, 24)
        for future in shared._prefetch_futures:
            future.result(timeout=1)
        assert len(calls) == 101  # one open board + two terminal pages per owner
        assert time.monotonic() < shared.deadline
    finally:
        shared.close()


def test_board_batch_session_admission_uses_same_absolute_budget(monkeypatch, tmp_path):
    api = _load_api()
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    start = time.monotonic()
    def rows(sessions, **kwargs):
        scope = reader._batch_scope()
        assert scope['deadline'] <= start + api._AURORA_BOARD_BATCH_BUDGET_S + .05
        time.sleep(.03)
        return {}
    monkeypatch.setattr(reader, '_aurora_session_rows', rows)
    monkeypatch.setattr(reader, '_aurora_pass_client', lambda scope: None)
    with reader.batch(['S']):
        assert reader._batch_scope()['deadline'] - time.monotonic() < api._AURORA_BOARD_BATCH_BUDGET_S - .02


def test_receipt_prefetch_does_not_wait_for_slow_open_board():
    api = _load_api()
    entered, release, receipt = threading.Event(), threading.Event(), threading.Event()
    class Client:
        def list_cards(self, **kwargs):
            if not kwargs.get('owning_session_id'):
                entered.set()
                release.wait(2)
            else:
                receipt.set()
            return []
    shared = api._AuroraPassReads(Client())
    try:
        shared.prefetch([['S']], {'ready'}, 24)
        assert entered.wait(1)
        assert receipt.wait(.2)
    finally:
        release.set()
        shared.close()


def test_pass_close_does_not_wait_for_late_coordinator():
    api = _load_api()
    from concurrent.futures import ThreadPoolExecutor
    release = threading.Event()
    shared = api._AuroraPassReads(SimpleNamespace())
    pool = ThreadPoolExecutor(max_workers=1)
    entered = threading.Event()
    def slow():
        entered.set()
        release.wait(3)
    shared._prefetch_futures.append(pool.submit(slow))
    assert entered.wait(1)
    shared.deadline = time.monotonic() + .03
    started = time.monotonic()
    try:
        shared.close()
        assert time.monotonic() - started < .3
    finally:
        release.set()
        pool.shutdown(wait=True)

def test_board_membership_starts_before_session_transport(monkeypatch, tmp_path):
    api = _load_api()
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    entered, release = threading.Event(), threading.Event()
    class Client:
        def list_cards(self, **kwargs):
            if not kwargs.get('owning_session_id'):
                entered.set()
                assert release.wait(2)
            return []
    shared = api._AuroraPassReads(Client())
    monkeypatch.setattr(reader, '_aurora_pass_client', lambda scope: shared)
    def rows(sessions, **kwargs):
        assert entered.wait(1)  # not serialized after lineage HTTP
        release.set()
        return {}
    monkeypatch.setattr(reader, '_aurora_session_rows', rows)
    try:
        with reader.batch(['S']):
            assert reader._batch_scope()['aurora_client'] is shared
    finally:
        release.set()
        shared.close()
        reader.retire()

def test_non_timeout_after_timeout_retains_failure_exhaustion(monkeypatch):
    f, lane = setup(monkeypatch, chats=('S1',))
    lane.capacity = 0
    token = f._watch_tokens['S1']
    errors = [TimeoutError('deadline')] + [ValueError('defect')] * 6
    try:
        for index, error in enumerate(errors):
            def compute(*a, **kw):
                raise error
            monkeypatch.setattr(f, 'compute', compute)
            lane._read('S1', token, f.bundles['S1']['bundle'], 0, reader=f.readers)
            lane.service()
            if index:
                assert lane.retries['S1'][0] == index
                assert 'S1' not in lane.timeout_counts
        assert lane.retries['S1'] == (6, None)
    finally:
        lane.close()
