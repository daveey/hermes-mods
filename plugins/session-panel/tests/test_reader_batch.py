"""CP graph fixtures and batch retry/resource custody regressions."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from test_core_readers import api
from test_cards_batch import CountingCP, _current_core_reader


@pytest.fixture
def graph(tmp_path, monkeypatch):
    cp = CountingCP(0)
    cp.cards = {cid: {'card': {'id': cid, 'title': title, 'status': 'running',
                             'owning_session_id': 'S0', 'lane': 'default'}}
                for cid, title in [('shared-first', 'Shared CP card'), ('shared-second', 'Second CP card')]}
    _, reader = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(reader, '_aurora_session_rows', lambda ids, **kw: {
        s: {'_lineage_ids': list(dict.fromkeys([s, 'S0']))} for s in ids})
    try:
        yield reader, 'shared-first', 'shared-second', cp
    finally:
        reader.retire()


@pytest.fixture
def session_reader(tmp_path, monkeypatch):
    from test_aurora_inputs_and_reply import _fake_aurora_readers
    api, reader, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    reader._local = threading.local()
    try:
        yield api, reader, rows, calls
    finally:
        reader.retire()


def session_read(reader, ids, budget=0.6, **kwargs):
    reader._local.pass_reads = {'deadline': time.monotonic() + budget}
    try:
        return reader._aurora_session_rows(ids, **kwargs)
    finally:
        del reader._local.pass_reads


def test_distinct_session_batches_do_not_serialize_network_io(session_reader, monkeypatch):
    _, reader, _, _ = session_reader
    import sys
    barrier = threading.Barrier(8)
    calls = []
    def fetch(ids, **kwargs):
        calls.append(tuple(ids))
        time.sleep(0.25)
        return {sid: {'id': sid, 'profile_name': 'default'} for sid in ids}
    monkeypatch.setattr(sys.modules['hermes_cli.aurora_sessions'], 'get_sessions_batch', fetch)
    def read(i):
        barrier.wait(5)
        return session_read(reader, [str(i)])
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(read, range(8)))
    assert time.monotonic() - started < 0.6
    assert len(calls) == 8
    assert [list(result) for result in results] == [[str(i)] for i in range(8)]


def test_overlapping_session_batches_share_only_matching_keys(session_reader, monkeypatch):
    import sys
    _, reader, _, _ = session_reader
    entered, release, disjoint = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def fetch(ids, *, include_lineage, **kwargs):
        calls.append((tuple(ids), include_lineage))
        if ids == ['shared', 'first']:
            entered.set()
            assert release.wait(5)
        else:
            disjoint.set()
        return {sid: {'id': sid, 'profile_name': 'default',
                      **({'_lineage_ids': [sid]} if include_lineage else {})} for sid in ids}
    monkeypatch.setattr(sys.modules['hermes_cli.aurora_sessions'], 'get_sessions_batch', fetch)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(session_read, reader, ['shared', 'first'], 5)
        assert entered.wait(5)
        second = pool.submit(session_read, reader, ['shared', 'second'], 5)
        try:
            assert disjoint.wait(2), 'disjoint portion must fetch before shared flight ends'
            # Lineage requests have a distinct flight key and cannot join a plain read.
            lineage = pool.submit(session_read, reader, ['shared'], 5, include_lineage=True)
            assert lineage.result(2)['shared']['_lineage_ids'] == ['shared']
        finally:
            release.set()
        one, two = first.result(5), second.result(5)
    assert sorted(calls) == sorted([(('shared', 'first'), False), (('second',), False),
                                   (('shared',), True)])
    one['shared']['id'] = 'mutated'
    assert two['shared']['id'] == 'shared'
    assert reader._aurora_session_rows(['shared'], include_lineage=True)['shared']['_lineage_ids'] == ['shared']
    assert not reader._aurora_sessions_inflight


def test_session_waiters_have_independent_deadlines(session_reader, monkeypatch):
    import sys
    _, reader, _, _ = session_reader
    entered, release, joined = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def fetch(ids, **kwargs):
        calls.append(tuple(ids))
        entered.set()
        assert release.wait(5)
        return {'shared': {'id': 'shared', 'profile_name': 'default'}}
    monkeypatch.setattr(sys.modules['hermes_cli.aurora_sessions'], 'get_sessions_batch', fetch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(session_read, reader, ['shared'], 0.15)
        assert entered.wait(5)
        # Observe the follower joining the exact existing future before releasing
        # transport; no timing guess about the follower's thread scheduling.
        future = next(iter(reader._aurora_sessions_inflight.values()))
        original_result = future.result
        def result(*args, **kwargs):
            joined.set()
            return original_result(*args, **kwargs)
        monkeypatch.setattr(future, 'result', result)
        waiter = pool.submit(session_read, reader, ['shared'], 2)
        try:
            assert joined.wait(5)
            with pytest.raises(TimeoutError):
                owner.result(2)
            assert not reader._aurora_sessions_cache
        finally:
            release.set()
        assert waiter.result(2)['shared']['id'] == 'shared'
    assert calls == [('shared',)]
    assert reader._aurora_sessions_cache['shared'][1]['id'] == 'shared'


def test_session_waiter_retries_admission_after_owner_deadline(session_reader, monkeypatch):
    import sys
    api, reader, _, _ = session_reader
    io = reader._aurora_io = api._AuroraReadPool()
    for _ in range(api._AURORA_READ_WORKERS):
        assert io.slots.acquire(timeout=1)
    calls, joined = [], threading.Event()
    monkeypatch.setattr(sys.modules['hermes_cli.aurora_sessions'], 'get_sessions_batch',
                        lambda ids, **kw: calls.append(tuple(ids)) or {
                            sid: {'id': sid, 'profile_name': 'default'} for sid in ids})
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(session_read, reader, ['shared'], 0.15)
        # Synchronize at transport submission, after the shared key reservation.
        limit = time.monotonic() + 2
        while not reader._aurora_sessions_inflight and time.monotonic() < limit:
            time.sleep(0.001)
        future = next(iter(reader._aurora_sessions_inflight.values()))
        original_result = future.result
        def result(*args, **kwargs):
            joined.set()
            return original_result(*args, **kwargs)
        monkeypatch.setattr(future, 'result', result)
        waiter = pool.submit(session_read, reader, ['shared'], 2)
        try:
            assert joined.wait(2)
            with pytest.raises(TimeoutError):
                owner.result(2)
        finally:
            for _ in range(api._AURORA_READ_WORKERS):
                io.slots.release()
        assert waiter.result(2)['shared']['id'] == 'shared'
    assert calls == [('shared',)]


@pytest.mark.parametrize('change', ['invalidation', 'identity', 'retire'])
def test_session_flights_cannot_publish_across_generation_change(session_reader, monkeypatch, change):
    import sys
    api, reader, _, _ = session_reader
    entered, release = threading.Event(), threading.Event()
    def fetch(ids, **kwargs):
        entered.set()
        assert release.wait(5)
        return {'shared': {'id': 'shared', 'profile_name': 'default'}}
    monkeypatch.setattr(sys.modules['hermes_cli.aurora_sessions'], 'get_sessions_batch', fetch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(session_read, reader, ['shared'], 5)
        assert entered.wait(5)
        try:
            if change == 'invalidation':
                monkeypatch.setattr(api, '_AURORA_INVALIDATION', api._AURORA_INVALIDATION + 1)
            elif change == 'identity':
                monkeypatch.setattr(reader, '_session_credential', lambda url: 'rotated')
                reader._aurora_session_rows([])  # establish the new identity
            else:
                reader.retire()
        finally:
            release.set()
        assert pending.result(5)['shared']['id'] == 'shared'
    assert not reader._aurora_sessions_cache
    assert not reader._aurora_sessions_inflight


def test_session_shared_failure_is_evicted_and_scope_filter_preserved(session_reader, monkeypatch):
    import sys
    _, reader, _, _ = session_reader
    entered, release, joined = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def fetch(ids, **kwargs):
        calls.append(tuple(ids))
        entered.set()
        assert release.wait(5)
        raise RuntimeError('offline')
    fake = sys.modules['hermes_cli.aurora_sessions']
    monkeypatch.setattr(fake, 'get_sessions_batch', fetch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(session_read, reader, ['shared'], 5)
        assert entered.wait(5)
        future = next(iter(reader._aurora_sessions_inflight.values()))
        original_result = future.result
        def result(*args, **kwargs):
            joined.set()
            return original_result(*args, **kwargs)
        monkeypatch.setattr(future, 'result', result)
        waiter = pool.submit(session_read, reader, ['shared'], 5)
        try:
            assert joined.wait(5)
        finally:
            release.set()
        for pending in (owner, waiter):
            with pytest.raises(RuntimeError, match='offline'):
                pending.result(5)
    assert calls == [('shared',)]
    assert not reader._aurora_sessions_cache and not reader._aurora_sessions_inflight
    monkeypatch.setattr(fake, 'get_sessions_batch', lambda ids, **kwargs: {
        'shared': {'id': 'shared', 'profile_name': 'default'},
        'wrong-id': {'id': 'other', 'profile_name': 'default'},
        'wrong-profile': {'id': 'wrong-profile', 'profile_name': 'foreign'},
        'malformed': 'invalid'})
    assert session_read(reader, ['shared', 'wrong-id', 'wrong-profile', 'malformed']) == {
        'shared': {'id': 'shared', 'profile_name': 'default'}}


def stable(value):
    # Evidence clocks remain real in production; compare their content/identity, not sequential probe times.
    if isinstance(value, dict):
        return {k: stable(v) for k, v in value.items()
                if k not in ('observed_at', 'observed_at_ms', 'age_ms', 'age_s', 'read_at', 'computed_at', 'computed_seq', 'canonical_seq')}
    if isinstance(value, list):
        return [stable(v) for v in value]
    return value



def test_batch_reuses_cp_membership_without_losing_associations(graph):
    reader, first, second, cp = graph
    sessions = [f'S{i}' for i in range(23)]
    with reader.batch(sessions):
        for session in sessions:
            rows = reader.linked(reader.lineage(session))
            assert {row['id'] for row in rows} == {first, second}
            assert {row['session'] for row in rows} == {'S0'}
    lists = {k: n for k, n in cp.calls.items() if k[0] == 'list'}
    assert lists and all(n == 1 for n in lists.values())


def test_transient_missing_card_is_not_memoized_for_the_pass(graph, monkeypatch):
    r, card, _, _ = graph
    original = r._card
    calls = []
    def flaky(*args):
        calls.append(1)
        return None if len(calls) == 1 else original(*args)
    monkeypatch.setattr(r, '_card', flaky)
    with r.batch(['S0', 'S1']):
        assert r.card(card, 'default') is None
        assert r.card(card, 'default') is not None
        assert r.card(card, 'default') is not None
    assert len(calls) == 2


def test_summary_reads_are_singleflight_detached_and_bounded(api):
    from concurrent.futures import ThreadPoolExecutor
    cp = CountingCP(0)
    cp.delay = 0.02
    reads = api._AuroraPassReads(cp)
    try:
        assert reads.get_cards_summary([]) == {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(lambda _: reads.get_cards_summary(['parent', 'parent']), range(6)))
        assert cp.calls == {('summary', ('parent',)): 1}
        assert cp.peak == 1
        rows[0]['parent']['title'] = 'mutated'
        assert reads.get_cards_summary(['parent'])['parent']['title'] == 'Shared parent'
        assert cp.cards['parent']['card']['title'] == 'Shared parent'
    finally:
        reads.close()


def test_closed_pass_releases_snapshots_even_when_failure_retains_pass(api):
    import weakref
    reads = api._AuroraPassReads(CountingCP(0))
    reads.get_cards_summary(['parent'])
    snapshot = weakref.ref(next(iter(reads._reads.values())))
    retained_failure = None
    try:
        reads._read(('failed',), lambda: (_ for _ in ()).throw(TimeoutError('offline')))
    except TimeoutError as exc:
        retained_failure = exc
    assert retained_failure is not None and retained_failure.__traceback__ is not None
    reads.close()
    assert snapshot() is None
    assert not reads._reads
    with pytest.raises(RuntimeError, match='pass is closed'):
        reads.get_cards_summary(['parent'])
    assert not reads._reads


def test_close_during_inflight_read_does_not_retain_late_snapshot(api):
    from concurrent.futures import ThreadPoolExecutor
    entered, finish = threading.Event(), threading.Event()
    reads = api._AuroraPassReads(CountingCP(0))
    def fetch():
        entered.set()
        assert finish.wait(5)
        return {'payload': ['large snapshot'] * 100}
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(reads._read, ('late',), fetch)
        assert entered.wait(5)
        reads.close()
        finish.set()
        assert pending.result(5)['payload']
    assert not reads._reads


def test_prefetch_does_not_clone_discarded_consumer_result(api):
    class Counted(dict):
        copies = 0
        def __deepcopy__(self, memo):
            type(self).copies += 1
            return type(self)(self)

    class Client:
        def list_cards(self, **kwargs):
            return [] if kwargs.get('include_terminal') else [
                {'id': 'one', 'owning_session_id': 'S', 'status': 'running'}]

        def get_card(self, cid):
            return Counted(card={'id': cid, 'title': 'original'})

    reads = api._AuroraPassReads(Client())
    try:
        reads._warm(['S'], {'running'}, 10)
        assert Counted.copies == 1  # owned snapshot only, no discarded consumer clone
        first = reads.get_card('one')
        assert Counted.copies == 2
        first['card'] = {'id': 'changed'}
        assert reads.get_card('one')['card']['id'] == 'one'
    finally:
        reads.close()


def test_prefetch_workers_are_reused_across_passes(api):
    import time
    io = api._AuroraReadPool()
    workers = set()
    try:
        for _ in range(12):
            reads = api._AuroraPassReads(CountingCP(0), io_pool=io,
                                         deadline=time.monotonic() + 5)
            assert reads._pool is io.coordinators
            finished = threading.Event()
            def warm(*args):
                workers.add(threading.current_thread())
                finished.set()
            reads._warm = warm
            reads.prefetch([['S']], {'running'}, 10)
            assert finished.wait(5)
            reads.close()
            assert not reads._prefetch_futures and not reads._reads
        assert len(workers) <= api._AURORA_READ_WORKERS
        assert not io.coordinators._shutdown
    finally:
        io.shutdown()
    assert io.coordinators._shutdown and io.pool._shutdown and io.translators._shutdown


def test_retire_releases_reader_lifetime_workers(api, tmp_path):
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    pool = reader._aurora_io = api._AuroraReadPool()
    reader._aurora_sessions_cache['S'] = (0, {'id': 'S'})
    reader.retire()
    reader.retire()
    assert reader._aurora_io is None and not reader._aurora_sessions_cache
    assert all(p._shutdown for p in (pool.pool, pool.translators, pool.coordinators))


def test_card_workers_are_reused_and_retired(api, tmp_path, monkeypatch):
    import time
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    monkeypatch.setattr(reader, '_aurora_kanban_active', lambda: True)
    workers, scopes = set(), []
    def card(cid, board):
        workers.add(threading.current_thread())
        scopes.append(getattr(reader._local, 'batch', None))
        time.sleep(0.002)
        return {'id': cid}
    monkeypatch.setattr(reader, '_card', card)
    try:
        for i in range(12):
            client = object()
            reader._local.batch = {'aurora_client': client, 'cards': {}}
            assert reader.cards_batch([('one', 'b'), ('two', 'b')]) == [
                {'id': 'one'}, {'id': 'two'}]
            assert all(s['aurora_client'] is client for s in scopes[-2:])
        pool = reader._card_pool
        assert len(workers) <= api._AURORA_READ_WORKERS
        # The injected pass must not leak into the next task on a reused thread.
        assert pool.submit(lambda: getattr(reader._local, 'batch', None)).result() is None
    finally:
        reader.retire()
    assert pool._shutdown and reader._card_pool is None


def test_board_batch_retires_its_owned_reader(api, tmp_path):
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    pool = reader._aurora_io = api._AuroraReadPool()
    core = api._load_feed()
    f = core.Feed(reader, emit=lambda _: None)
    lane = core.BoardLane(f, lambda: reader)
    lane._read_batch([])
    assert reader._aurora_io is None
    assert all(p._shutdown for p in (pool.pool, pool.translators, pool.coordinators))


def test_feed_thread_releases_its_own_cp_reader_on_stop(api, tmp_path, monkeypatch):
    r = api.CoreReaders(state_db=tmp_path / 'state.db')
    f = api._load_feed().Feed(r, emit=lambda _: None)
    released, retired, ticks = [], [], []
    pool = r._aurora_io = api._AuroraReadPool()
    monkeypatch.setattr(r, 'release', lambda: released.append(threading.get_ident()))
    original_retire = r.retire
    def retire():
        retired.append(threading.get_ident())
        original_retire()
    monkeypatch.setattr(r, 'retire', retire)
    def tick():
        ticks.append(threading.get_ident())
        f.stopped.set()
    f.tick = tick
    th = threading.Thread(target=api._run, args=(f,), daemon=True)
    try:
        th.start()
        th.join(5)
        assert not th.is_alive() and len(ticks) == 1
        assert released and set(released) == set(ticks)
        assert retired == ticks
        assert pool.coordinators._shutdown and pool.pool._shutdown and pool.translators._shutdown
        assert ticks[0] != threading.get_ident()
    finally:
        f.stopped.set()
        f._wake.set()
        th.join(5)
