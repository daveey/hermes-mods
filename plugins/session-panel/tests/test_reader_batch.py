"""CP graph fixtures and batch retry/resource custody regressions."""
import threading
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
        reader.release()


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


def test_feed_thread_releases_its_own_cp_reader_on_stop(api, tmp_path, monkeypatch):
    r = api.CoreReaders(state_db=tmp_path / 'state.db')
    f = api._load_feed().Feed(r, emit=lambda _: None)
    released, ticks = [], []
    monkeypatch.setattr(r, 'release', lambda: released.append(threading.get_ident()))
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
        assert ticks[0] != threading.get_ident()
    finally:
        f.stopped.set()
        f._wake.set()
        th.join(5)
