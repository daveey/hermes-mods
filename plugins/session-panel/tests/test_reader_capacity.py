"""Reader capacity belongs to completed Futures, not worker entry."""
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

import pytest
from test_core_readers import api


def test_concurrent_translations_do_not_head_of_line_block(api):
    io = api._AuroraReadPool()
    entered, release = threading.Event(), threading.Event()
    def slow():
        entered.set()
        assert release.wait(3)
        return 'slow'
    try:
        with ThreadPoolExecutor(max_workers=2) as callers:
            first = callers.submit(io.translate, slow, time.monotonic() + 2)
            assert entered.wait(1)
            try:
                # Another chat's cached translation must not wait for hidden I/O.
                assert io.translate(lambda: 'ready', time.monotonic() + .1) == 'ready'
            finally:
                release.set()
            assert first.result(1) == 'slow'
    finally:
        release.set()
        io.shutdown()


@pytest.mark.parametrize('lane', ['raw', 'translation'])
def test_cancel_before_worker_entry_releases_capacity(api, monkeypatch, lane):
    io = api._AuroraReadPool()
    executor = io.pool if lane == 'raw' else io.translators
    slot = io.slots if lane == 'raw' else io.translation_slot
    pending = []
    def enqueue(fn):
        future = Future()
        pending.append(future)
        return future
    monkeypatch.setattr(executor, 'submit', enqueue)
    try:
        if lane == 'raw':
            io.submit(lambda: None, time.monotonic() + 1)
        else:
            with pytest.raises(TimeoutError):
                io.translate(lambda: None, time.monotonic() + .01)
        assert pending[0].cancel()
        acquired = [slot.acquire(blocking=False) for _ in range(api._AURORA_READ_WORKERS)]
        assert all(acquired)
        for _ in acquired:
            slot.release()
    finally:
        io.shutdown()


def test_repeated_ancestors_are_deduplicated_before_queue(api, monkeypatch):
    io = api._AuroraReadPool()
    pending = []
    def enqueue(fn, *args):
        pending.append((fn, args))
        return Future()
    monkeypatch.setattr(io.coordinators, 'submit', enqueue)
    shared = api._AuroraPassReads(object(), io_pool=io)
    try:
        shared.prefetch([['child' + str(i), 'ancestor'] for i in range(16)], ('ready',), 16)
        # Global page + two terminal pages per distinct owner + one warm per lineage.
        assert len(pending) == 1 + 2 * 17 + 16
    finally:
        shared.close()
        io.shutdown()


def test_close_does_not_wait_for_running_speculation(api):
    io = api._AuroraReadPool()
    shared = api._AuroraPassReads(object(), io_pool=io, deadline=time.monotonic() + 20)
    future = Future()
    future.set_running_or_notify_cancel()
    shared._prefetch_futures.append(future)
    try:
        start = time.monotonic()
        shared.close()
        assert time.monotonic() - start < .2
    finally:
        future.set_result(None)
        io.shutdown()


def test_saturated_board_routing_survives_new_reader_without_caching_rows(api):
    class CP:
        base_url = 'http://example.invalid/capacity-test'
        def list_cards(self, **kwargs):
            if not kwargs.get('owning_session_id'):
                return [{'id': str(i)} for i in range(500)]
            return [{'id': 'fresh'}]
    first = api._AuroraPassReads(CP())
    try:
        assert len(first.list_cards(include_terminal=False, limit=500)) == 500
    finally:
        first.close()
    second = api._AuroraPassReads(CP())
    try:
        assert second._io.open_board_full
        assert second.list_cards(owning_session_id='owner', include_terminal=False, limit=200) == [{'id': 'fresh'}]
        assert second.session_tasks_client(['owner']) is second
    finally:
        second.close()


def test_explicit_multi_owner_shrink_keeps_completeness_and_singleton_limit(api):
    class CP:
        base_url = 'http://example.invalid/shrink-test'
        count = 500
        def list_cards(self, **kwargs):
            if kwargs.get('owning_session_id') == 'ancestor':
                return []
            return [{'id': str(i), 'owning_session_id': 'root'}
                    for i in range(min(self.count, kwargs['limit']))]
    cp = CP()
    first = api._AuroraPassReads(cp, implicit_client=False)
    try:
        first.list_cards(include_terminal=False, limit=500)
    finally:
        first.close()
    cp.count = 201
    second = api._AuroraPassReads(cp, implicit_client=False)
    try:
        assert second._io.open_board_full
        multi = second.session_tasks_client(['root', 'ancestor'])
        assert len(multi.list_cards(owning_session_id='root', include_terminal=False, limit=200)) == 201
        singleton = second.session_tasks_client(['root'])
        assert len(singleton.list_cards(owning_session_id='root', include_terminal=False, limit=200)) == 200
        cp.count = 202
        # A fresh reader must revalidate owner rows, not reuse prior membership.
        third = api._AuroraPassReads(cp, implicit_client=False)
        try:
            assert len(third.session_tasks_client(['root', 'ancestor']).list_cards(
                owning_session_id='root', include_terminal=False, limit=200)) == 202
        finally:
            third.close()
    finally:
        second.close()


def test_implicit_detail_bounds_apply_to_prefetch_and_concurrent_consumers(api):
    calls = []
    class CP:
        def list_cards(self, **kwargs):
            if kwargs.get('include_terminal'):
                return []
            return [{'id': 'card/one', 'status': 'ready', 'owning_session_id': 'S'}]
        def get_card(self, cid):
            pytest.fail('unbounded history/cache decode must not run')
        def _request(self, method, path, *, query):
            calls.append((method, path, query))
            return {'card': {'id': 'card/one', 'status': 'ready'},
                    'runs': [], 'events': [], 'comments': []}
    shared = api._AuroraPassReads(CP(), deadline=time.monotonic() + 2)
    try:
        shared.prefetch([['S']], {'ready'}, 80)
        with ThreadPoolExecutor(max_workers=4) as callers:
            values = list(callers.map(shared.get_card, ['card/one'] * 4))
        assert len(calls) == 1
        assert calls[0] == ('GET', '/v1/cards/card%2Fone', {
            'summary': True, 'events_limit': 30, 'runs_limit': 10, 'comments_limit': 10})
        values[0]['card']['status'] = 'changed'
        assert values[1]['card']['status'] == 'ready'
    finally:
        shared.close()


def test_implicit_membership_uses_summary_pages_for_open_and_receipts(api):
    calls = []
    class CP:
        def list_cards(self, **kwargs):
            pytest.fail('full-row list/cache decode must not run')
        def _fetch_card_pages(self, query, limit, offset):
            calls.append((query, limit, offset))
            return [{'id': 'one', 'status': query.get('status', 'ready')}]
    shared = api._AuroraPassReads(CP(), deadline=time.monotonic() + 2)
    try:
        assert shared.list_cards(include_terminal=False, limit=500)[0]['id'] == 'one'
        terminal = shared.terminal_tasks_client()
        assert len(terminal.list_cards(owning_session_id='S', include_terminal=True)) == 2
        assert len(calls) == 3
        assert all(q['view'] == 'summary' for q, _, _ in calls)
        assert calls[0][1:] == (500, 0)
        assert [q.get('status') for q, _, _ in calls[1:]] == ['done', 'archived']
        assert all(limit == 20 for _, limit, _ in calls[1:])
    finally:
        shared.close()


def test_bound_detail_retains_explicit_client_contract(api):
    class CP:
        def _request(self, *args, **kwargs):
            pytest.fail('explicit transport must not be replaced')
        def get_card(self, cid):
            return {'card': {'id': cid}}
    shared = api._AuroraPassReads(CP(), implicit_client=False)
    try:
        assert shared.get_card('one') == {'card': {'id': 'one'}}
    finally:
        shared.close()


def test_retired_reader_cannot_resurrect_card_executor(api, tmp_path, monkeypatch):
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    monkeypatch.setattr(reader, '_aurora_kanban_active', lambda: True)
    reader.retire()
    monkeypatch.setattr(reader, '_card', lambda *args: None)
    with pytest.raises(RuntimeError, match='reader is retired'):
        reader.cards_batch([('one', 'default'), ('two', 'default')])
    assert reader._card_pool is None
