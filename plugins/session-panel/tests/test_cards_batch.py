from __future__ import annotations

import importlib.util
import sys
import threading
import time
import collections
import copy
from pathlib import Path
from typing import Any

import pytest


def _load_feed():
    root = Path(__file__).resolve().parents[1]
    path = root / "dashboard" / "feed.py"
    name = "_test_session_panel_feed_batch"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_compute_uses_cards_batch_for_multi_card_frontier():
    feed = _load_feed()
    batch_calls = []

    class BatchReaders:
        def lineage(self, session):
            return [session]

        def linked(self, lineage):
            return [
                {"id": "c1", "board": "default", "status": "blocked"},
                {"id": "c2", "board": "default", "status": "blocked"},
                {"id": "c3", "board": "default", "status": "running"},
            ]

        def done(self, lineage):
            return []

        def card(self, cid, board):
            return {
                "board": board,
                "detail": {
                    "task": {"id": cid, "status": "running", "board": board},
                    "links": {"parents": [], "children": []},
                    "runs": [],
                    "events": [],
                },
            }

        def cards_batch(self, items):
            batch_calls.append(list(items))
            out = []
            for cid, board in items:
                parents = ["p1"] if cid == "c1" else []
                status = "blocked" if cid in ("c1", "c2") else "running"
                out.append({
                    "board": board,
                    "detail": {
                        "task": {"id": cid, "status": status, "board": board},
                        "links": {"parents": parents, "children": []},
                        "runs": [],
                        "events": [],
                    },
                })
            return out

    f = feed.Feed(BatchReaders(), emit=lambda *_a, **_kw: None)
    bundle = f.compute("sess-1")
    assert batch_calls == [[("c1", "default"), ("c2", "default"), ("c3", "default")]]
    assert set(bundle["cards"].keys()) == {"c1", "c2", "c3", "p1"}


def test_core_readers_cards_batch_hydrates_concurrently_under_aurora(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    path = root / "dashboard" / "plugin_api.py"
    name = "_test_session_panel_plugin_api_batch"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)

    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    readers = mod.CoreReaders(state_db=tmp_path / "state.db")
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake_card(cid, board):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"board": board, "detail": {"task": {"id": cid, "status": "blocked"}}}

    monkeypatch.setattr(readers, "_card", fake_card)
    res = readers.cards_batch([("c1", "default"), ("c2", "default"), ("c3", "default"), ("c4", "default")])
    assert [r["detail"]["task"]["id"] for r in res] == ["c1", "c2", "c3", "c4"]
    assert peak >= 2, f"expected concurrent card hydration, peak concurrency was {peak}"


def _load_api():
    path = Path(__file__).resolve().parents[1] / 'dashboard' / 'plugin_api.py'
    spec = importlib.util.spec_from_file_location('_panel_aurora_pass_test', path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class CountingCP:
    """Injected raw transport; production selectors/translators remain real."""
    def __init__(self, sessions=6):
        import uuid
        self.scope_key = uuid.uuid4().hex
        self.cards = {}
        for sid in [*(f'S{i}' for i in range(sessions)), 'shared']:
            for suffix, status in [('a', 'blocked'), ('b', 'ready'), ('done', 'done')]:
                cid = f'{sid}-{suffix}'
                self.cards[cid] = {
                    'card': {'id': cid, 'title': cid, 'status': status, 'lane': 'example',
                             'owning_session_id': sid, 'version': 1,
                             'created_at': '2026-01-01T00:00:00Z'},
                    'dependencies': ['parent'] if status == 'blocked' else [],
                    'runs': [], 'comments': [],
                }
        self.cards['parent'] = {'card': {'id': 'parent', 'title': 'Shared parent',
                                       'status': 'ready', 'lane': 'example'}}
        self.calls = collections.Counter()
        self.lock = threading.Lock()
        self.active = self.peak = 0
        self.delay = 0.0

    def _read(self, key, fetch):
        with self.lock:
            self.calls[key] += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            return copy.deepcopy(fetch())
        finally:
            with self.lock:
                self.active -= 1

    def list_cards(self, **kwargs):
        def fetch():
            rows = [v['card'] for v in self.cards.values()]
            if 'owning_session_id' in kwargs:
                rows = [c for c in rows if c.get('owning_session_id') == kwargs['owning_session_id']]
            if kwargs.get('status'):
                rows = [c for c in rows if c['status'] == kwargs['status']]
            if not kwargs.get('include_terminal'):
                rows = [c for c in rows if c['status'] not in ('done', 'archived', 'cancelled')]
            return rows[:kwargs.get('limit', 500)]
        return self._read(('list', tuple(sorted(kwargs.items()))), fetch)

    def _cache_scope(self):
        return self.scope_key

    def get_cards_summary(self, ids):
        return self._read(('summary', tuple(sorted(ids))),
                          lambda: {cid: self.cards[cid]['card'] for cid in ids if cid in self.cards})

    def get_card(self, cid):
        return self._read(('card', cid), lambda: self.cards[cid])


def _current_core_reader(monkeypatch, tmp_path, cp):
    ak = pytest.importorskip('hermes_cli.aurora_kanban')
    if not hasattr(ak, 'session_tasks_for_panel'):
        pytest.skip('current core panel helpers required')
    api = _load_api()
    monkeypatch.setattr(ak, 'is_primary', lambda: True)
    monkeypatch.setattr(ak, 'AuroraKanbanClient', lambda: cp)
    if hasattr(ak, '_OPEN_CARDS_CACHE'):
        monkeypatch.setattr(ak, '_OPEN_CARDS_CACHE', None)
    else:
        ak.invalidate_kanban_cache()
    r = api.CoreReaders(state_db=tmp_path / 'state.db')
    monkeypatch.setattr(r, '_aurora_session_rows', lambda ids, **kw: {
        s: {'_lineage_ids': [s, 'shared']} for s in ids})

    monkeypatch.setattr(r, 'panel_inputs', lambda *a: {'requests': [], 'processes': [], 'outcome_json': None})
    monkeypatch.setattr(r, 'panel_stamps', lambda ids: {s: (None, (), '') for s in ids})
    monkeypatch.setattr(r, 'stamps', lambda: 1)
    monkeypatch.setattr(r, 'board_stamps', lambda: 1)
    monkeypatch.setattr(r, 'board_changes', lambda cursor: (api.BoardChanges(full=True), 1))
    return api, r


def test_aurora_tick_shares_raw_reads_across_chunks_and_matches_real_reducer(monkeypatch, tmp_path):
    cp = CountingCP()
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    feed = api._load_feed()
    monkeypatch.setattr(feed, 'CHUNK', 2)
    monkeypatch.setattr(feed, 'FIRST_CHUNK', 2)
    monkeypatch.setattr(api.time, 'time', lambda: 1800000000.0)
    sessions = [f'S{i}' for i in range(6)]
    plain = feed.Feed(r, emit=lambda _: None, clock=lambda: 1800000000.0)
    # The old serial path is an oracle, with the exact same core translation.
    oracle = {s: plain.compute(s)['model'] for s in sessions}
    serial_calls = sum(cp.calls.values())
    cp.calls.clear()
    batched = feed.Feed(r, emit=lambda _: None, clock=lambda: 1800000000.0)
    batched.watch(sessions)
    batched.tick()
    assert not batched.failures
    assert {s: batched.bundles[s]['bundle']['model'] for s in sessions} == oracle
    # One open listing + two status-filtered receipt lists per owner, not per chat.
    lists = {k: v for k, v in cp.calls.items() if k[0] == 'list'}
    assert len(lists) == 15 and set(lists.values()) == {1}, lists
    details = {k: v for k, v in cp.calls.items() if k[0] == 'card'}
    assert len(details) == 15 and set(details.values()) == {1}, details
    assert sum(cp.calls.values()) < serial_calls
    assert r._local.pass_reads is None


def test_thirty_watched_sessions_tick_under_one_second(monkeypatch, tmp_path):
    cp = CountingCP(30)
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    # 31 terminal membership reads + 65 details + shared open list. Serial
    # transport alone costs >4 seconds; all 30 models must actually complete.
    cp.delay = 0.04
    feed = api._load_feed()
    f = feed.Feed(r, emit=lambda _: None)
    sessions = [f'S{i}' for i in range(30)]
    f.watch(sessions)
    began = time.monotonic()
    assert f.tick() == 30
    elapsed = time.monotonic() - began
    assert elapsed < 1.0, elapsed
    assert set(f.bundles) == set(sessions)
    assert not f.failures
    assert 2 <= cp.peak <= api._AURORA_READ_WORKERS
    assert all(f.bundles[s]['bundle']['cards'][f'{s}-a'] for s in sessions)
    print(f'30-session tick: {elapsed:.3f}s; peak HTTP concurrency: {cp.peak}')


def test_ci_history_enrichment_cannot_escape_tick_deadline(monkeypatch, tmp_path):
    ak = pytest.importorskip('hermes_cli.aurora_kanban')
    cp = CountingCP(1)
    cp.cards = {'S0-a': cp.cards['S0-a']}
    cp.cards['S0-a']['dependencies'] = []
    cp.cards['S0-a']['card'].update(status='scheduled', metadata={
        'external_watch': {'adapter': 'github_pr_checks',
                           'url': 'https://github.com/example/repo/pull/1'}})
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(ak, 'AuroraKanbanClient', lambda **kw: cp)
    monkeypatch.setattr(ak, '_WAIT_HIST_CACHE', {})
    entered, release = threading.Event(), threading.Event()

    def history(**kwargs):
        entered.set()
        assert release.wait(5)
        return {'samples': {}}

    cp.get_wait_history = history
    f = api._load_feed().Feed(r, emit=lambda _: None)
    f.watch(['S0'])
    try:
        began = time.monotonic()
        f.tick()
        assert time.monotonic() - began < 1.0
        assert entered.is_set(), 'exercise core enrichment, not just raw card reads'
        assert f.failures or f._retry_sessions
        before = copy.deepcopy(f.bundles)
        release.set()
        r._aurora_io.pool.shutdown(wait=True)
        assert f.bundles == before, 'late translation cannot publish a model'
    finally:
        release.set()
        r._aurora_io.pool.shutdown(wait=True)


@pytest.mark.parametrize('stalled', ['card', 'membership'])
def test_shared_prefetch_followers_do_not_starve_other_lineages(stalled):
    """Speculative warmers must not all wait on the same shared ancestor."""
    api = _load_api()
    cp = CountingCP(api._AURORA_READ_WORKERS + 1)
    entered, release, tail = threading.Event(), threading.Event(), threading.Event()
    original_card, original_list = cp.get_card, cp.list_cards

    def get_card(cid):
        if stalled == 'card' and cid == 'shared-a':
            entered.set()
            assert release.wait(5)
        return original_card(cid)

    def list_cards(**kwargs):
        if stalled == 'membership' and kwargs.get('owning_session_id') == 'shared':
            entered.set()
            assert release.wait(5)
        if kwargs.get('owning_session_id') == f'S{api._AURORA_READ_WORKERS}':
            tail.set()
        return original_list(**kwargs)

    cp.get_card, cp.list_cards = get_card, list_cards
    shared = api._AuroraPassReads(cp, deadline=time.monotonic() + 4)
    try:
        shared.prefetch(([f'S{i}', 'shared'] for i in range(api._AURORA_READ_WORKERS + 1)),
                        {'blocked', 'ready'}, 24)
        assert entered.wait(1), 'exercise the shared ancestor read'
        assert tail.wait(1), 'duplicate warmers consumed every prefetch coordinator'
        assert not release.is_set()
    finally:
        release.set()
        # close now cancels speculation without draining the pass deadline.
        from concurrent.futures import wait
        wait(shared._prefetch_futures, timeout=2)
        shared.close()
    if stalled == 'card':
        assert cp.calls[('card', 'shared-a')] == 1
    assert cp.calls[('list', (('include_terminal', True), ('limit', 20),
                              ('owning_session_id', 'shared'), ('status', 'done')))] == 1


def test_prefetch_does_not_clone_the_open_board_per_lineage(monkeypatch):
    api = _load_api()
    opened: list[dict[str, Any]] = [dict(id=f'c{i}', owning_session_id=f'S{i}', status='blocked',
                   metadata={'nested': [{'value': i}]}) for i in range(30)]

    class Client:
        def list_cards(self, **kwargs):
            return opened if kwargs == dict(include_terminal=False, limit=500) else []

        def get_card(self, cid):
            return {'card': {'id': cid}}

    clones = []
    original = copy.deepcopy

    def tracked(value):
        if isinstance(value, list) and len(value) == len(opened):
            clones.append(threading.current_thread().name)
        return original(value)

    monkeypatch.setattr(api, 'copy', type('Copies', (), {'deepcopy': staticmethod(tracked)}))
    shared = api._AuroraPassReads(Client(), deadline=time.monotonic() + 5)
    try:
        shared.prefetch([[f'S{i}'] for i in range(30)], {'blocked'}, 64)
        shared._pool.shutdown(wait=True)
        # One owned snapshot, not thirty throwaway full-board consumer copies.
        assert len(clones) == 1, clones
        opened[0]['metadata']['nested'][0]['value'] = -1
        first = shared.list_cards(include_terminal=False, limit=500)
        assert first[0]['metadata']['nested'][0]['value'] == 0
        first[0]['metadata']['nested'][0]['value'] = 'consumer mutation'
        second = shared.list_cards(include_terminal=False, limit=500)
        assert second[0]['metadata']['nested'][0]['value'] == 0
        assert len(clones) == 3
    finally:
        shared.close()


def test_translation_waiting_does_not_consume_a_raw_pool_slot():
    api = _load_api()
    shared = api._AuroraPassReads(CountingCP(1))
    try:
        # Leave one raw slot free: a translation follower must not consume it.
        for _ in range(api._AURORA_READ_WORKERS - 1):
            assert shared._io.slots.acquire(timeout=1)
        assert shared.translate(lambda: shared.get_card('S0-a'))['card']['id'] == 'S0-a'
    finally:
        for _ in range(api._AURORA_READ_WORKERS - 1):
            shared._io.slots.release()
        shared.close()


def test_prefetch_owner_can_run_while_translation_follows_its_future(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    api = _load_api()
    shared = api._AuroraPassReads(CountingCP(1))
    owner_waiting, release_owner, following = (threading.Event() for _ in range(3))
    original_submit = shared._io.submit
    original_read = shared.get_card

    def gated_submit(fetch, deadline):
        if threading.current_thread().name.startswith('prefetch-probe'):
            owner_waiting.set()
            assert release_owner.wait(2)
        return original_submit(fetch, deadline)

    def follower():
        following.set()
        return original_read('S0-a')

    monkeypatch.setattr(shared._io, 'submit', gated_submit)
    for _ in range(api._AURORA_READ_WORKERS - 1):
        assert shared._io.slots.acquire(timeout=1)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='prefetch-probe') as owners, \
                ThreadPoolExecutor(max_workers=1) as callers:
            owner = owners.submit(shared.get_card, 'S0-a')
            assert owner_waiting.wait(1)
            translated = callers.submit(shared.translate, follower)
            assert following.wait(1)
            # Follower is waiting on the owner's pass-local Future. The last raw
            # slot must remain available, or neither can make forward progress.
            assert original_submit(lambda: 'free', shared.deadline).result(timeout=1) == 'free'
            release_owner.set()
            assert owner.result(timeout=1)['card']['id'] == 'S0-a'
            assert translated.result(timeout=1)['card']['id'] == 'S0-a'
    finally:
        release_owner.set()
        for _ in range(api._AURORA_READ_WORKERS - 1):
            shared._io.slots.release()
        shared.close()


@pytest.mark.parametrize('session_delay', [0.04, 1.2])
def test_offline_thirty_session_tick_budget(monkeypatch, tmp_path, session_delay):
    """CI without core still exercises Feed + CoreReaders batching + raw I/O."""
    cp = CountingCP(30)
    cp.delay = 0.04
    api = _load_api()
    # Keep a short injected ceiling only for the stalled-transport control.
    monkeypatch.setattr(api, '_AURORA_BOARD_BATCH_BUDGET_S', 0.85 if session_delay > 1 else 6.0)
    r = api.CoreReaders(state_db=tmp_path / 'state.db')
    io = api._AuroraReadPool()

    def client(held):
        if 'aurora_client' not in held:
            held['aurora_client'] = api._AuroraPassReads(cp, io_pool=io, deadline=held.get('deadline'))
        return held['aurora_client']

    def tasks(ids, statuses):
        raw = r._batch_scope()['aurora_client']
        if 'done' in statuses:
            rows = raw.list_cards(owning_session_id=ids[0], include_terminal=True, limit=200)
        else:
            rows = raw.list_cards(include_terminal=False, limit=500)
        return [dict(c, board='default', session_id=ids[0]) for c in rows
                if c.get('owning_session_id') in ids and c['status'] in statuses]

    monkeypatch.setattr(r, '_aurora_pass_client', client)
    import types
    parent = sys.modules.get('hermes_cli') or types.ModuleType('hermes_cli')
    fake = types.ModuleType('hermes_cli.aurora_sessions')
    fake.is_aurora_primary_enabled = lambda: True
    fake.aurora_cp_url = lambda: 'http://127.0.0.1:9'
    session_calls = []

    def sessions(ids, **kwargs):
        session_calls.append(list(ids))
        time.sleep(session_delay)
        return {s: {'id': s, 'profile_name': 'default', '_lineage_ids': [s]} for s in ids}

    fake.get_sessions_batch = sessions
    monkeypatch.setitem(sys.modules, 'hermes_cli', parent)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', fake)
    monkeypatch.setattr(parent, 'aurora_sessions', fake, raising=False)
    monkeypatch.setattr(r, '_session_credential', lambda url: 'fixture')
    monkeypatch.setattr(r, '_aurora_profile_gateway', lambda: ('default', ''))
    r._aurora_io = io
    def panel_stamps(ids):
        r._aurora_session_rows(ids, include_lineage=True)
        return {s: (None, (), '') for s in ids}

    monkeypatch.setattr(r, '_session_tasks', tasks)
    monkeypatch.setattr(r, '_card', lambda cid, board: {
        'board': board, 'detail': {'task': r._batch_scope()['aurora_client'].get_card(cid)['card']}})
    monkeypatch.setattr(r, 'panel_inputs', lambda *a: {'requests': [], 'processes': [], 'outcome_json': None})
    monkeypatch.setattr(r, 'panel_stamps', panel_stamps)
    monkeypatch.setattr(r, 'stamps', lambda: 1)
    monkeypatch.setattr(r, 'board_stamps', lambda: 1)
    monkeypatch.setattr(r, '_aurora_kanban_active', lambda: True)
    f = api._load_feed().Feed(r, emit=lambda _: None)
    f.watch([f'S{i}' for i in range(30)])
    try:
        began = time.monotonic()
        if session_delay < 1:
            pushed = f.tick()
        else:
            with pytest.raises(TimeoutError):
                f.tick()
        elapsed = time.monotonic() - began
        assert elapsed < (1.0 if session_delay > 1 else 6.0), elapsed
        assert len(session_calls) == 1
        assert set(session_calls[0]) == {f'S{i}' for i in range(30)}
        if session_delay < 1:
            assert pushed == 30
            assert not f.failures
            assert len(f.bundles) == 30
            assert 2 <= cp.peak <= api._AURORA_READ_WORKERS
        else:
            assert not f.bundles
            assert not r._aurora_sessions_cache
    finally:
        io.pool.shutdown(wait=True)
        io.translators.shutdown(wait=True)
    if session_delay > 1:
        # Even after the transport finishes, neither the TTL nor Feed may
        # publish data from the abandoned pass.
        assert not r._aurora_sessions_cache
        assert not f.bundles


def test_session_cache_lock_respects_pass_deadline(monkeypatch, tmp_path):
    import types
    api = _load_api()
    r = api.CoreReaders(state_db=tmp_path / 'state.db')
    parent = sys.modules.get('hermes_cli') or types.ModuleType('hermes_cli')
    fake = types.SimpleNamespace(is_aurora_primary_enabled=lambda: True,
                                 aurora_cp_url=lambda: 'http://127.0.0.1:9')
    entered, release = threading.Event(), threading.Event()
    def fetch(ids, **kwargs):
        entered.set()
        assert release.wait(3)
        return {s: {'id': s, 'profile_name': 'default'} for s in ids}
    fake.get_sessions_batch = fetch
    monkeypatch.setitem(sys.modules, 'hermes_cli', parent)
    monkeypatch.setattr(parent, 'aurora_sessions', fake, raising=False)
    monkeypatch.setattr(r, '_session_credential', lambda url: 'fixture')
    monkeypatch.setattr(r, '_aurora_profile_gateway', lambda: ('default', ''))
    # A catch-up outside pass_scope holds the cache lock during real transport.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as executor:
        other = executor.submit(r._aurora_session_rows, ['S0'])
        assert entered.wait(1)
        try:
            began = time.monotonic()
            with r.pass_scope(), pytest.raises(TimeoutError):
                r._aurora_session_rows(['S0'])
            assert time.monotonic() - began < 1
        finally:
            release.set()
        assert other.result(timeout=1)['S0']['id'] == 'S0'
    # Deadline refusal must not consume/release another owner's lock.
    assert r._aurora_sessions_lock.acquire(blocking=False)
    r._aurora_sessions_lock.release()


def test_model_snapshot_is_shared_only_inside_one_tick_pass():
    feed = _load_api()._load_feed()
    outside = feed._model()
    with feed._model_pass():
        first = feed._model()
        assert first is not outside
        assert feed._model() is first
        with feed._model_pass():
            assert feed._model() is first
    with feed._model_pass():
        assert feed._model() is not first
    assert feed._model() is not first


def test_optional_poller_import_is_resolved_once_per_io_pool(monkeypatch):
    import builtins
    api = _load_api()
    original = builtins.__import__
    attempts = []

    def without_core(name, *args, **kwargs):
        if name == 'hermes_cli.aurora_read_cache':
            attempts.append(name)
            raise ImportError('standalone panel')
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_core)
    io = api._AuroraReadPool()
    try:
        deadline = time.monotonic() + 1
        assert [io.submit(lambda: 1, deadline).result() for _ in range(20)] == [1] * 20
        assert len(attempts) == 1
    finally:
        io.pool.shutdown(wait=True)


def test_io_pool_rechecks_deadline_before_starting_transport(monkeypatch):
    api = _load_api()
    io = api._AuroraReadPool()
    queued = []
    calls = []
    now = [10.0]
    monkeypatch.setattr(api.time, 'monotonic', lambda: now[0])
    from concurrent.futures import Future
    future = Future()
    def enqueue(run):
        queued.append(run)
        return future
    monkeypatch.setattr(io.pool, 'submit', enqueue)
    try:
        io.submit(lambda: calls.append('transport'), 11.0)
        now[0] = 12.0
        with pytest.raises(TimeoutError) as expired:
            queued.pop()()
        future.set_exception(expired.value)
        assert calls == []
        # An expired job must release its reader-lifetime capacity too.
        assert io.slots.acquire(blocking=False)
        io.slots.release()
    finally:
        io.pool.shutdown(wait=True)


def test_hung_raw_reads_share_deadline_and_capacity_across_passes():
    api = _load_api()
    io = api._AuroraReadPool()
    release = threading.Event()
    entered = collections.Counter()
    lock = threading.Lock()

    class Blocked:
        def list_cards(self, **kwargs):
            with lock:
                entered['calls'] += 1
            assert release.wait(5)
            return []

    try:
        for _ in range(3):
            shared = api._AuroraPassReads(Blocked(), io_pool=io,
                                         deadline=time.monotonic() + 0.08)
            began = time.monotonic()
            shared.prefetch([[f'S{i}'] for i in range(30)], (), 64)
            with pytest.raises(TimeoutError):
                shared.list_cards(include_terminal=False, limit=500)
            shared.close()
            assert time.monotonic() - began < 0.25
        # Only the singleflight open-list request from each pass was admitted;
        # none of the 90 queued warmers may start transport after its deadline.
        assert entered['calls'] <= api._AURORA_READ_WORKERS
    finally:
        release.set()
        io.pool.shutdown(wait=True, cancel_futures=True)


def test_tick_deadline_is_failure_not_fresh_empty_and_recovers(monkeypatch, tmp_path):
    cp = CountingCP(30)
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(api, '_AURORA_PASS_BUDGET_S', 0.08)
    monkeypatch.setattr(api, '_AURORA_BOARD_BATCH_BUDGET_S', 0.08)
    release = threading.Event()
    original = cp.list_cards

    def blocked(**kwargs):
        assert release.wait(5)
        return original(**kwargs)

    cp.list_cards = blocked
    feed = api._load_feed()
    f = feed.Feed(r, emit=lambda _: None)
    f.watch([f'S{i}' for i in range(30)])
    try:
        began = time.monotonic()
        f.tick()
        assert time.monotonic() - began < 1.0
        assert len(f.failures) <= 1  # at most the in-flight chat fails; unstarted chats are deferred, not failed
        assert len(f._retry) == 30
        assert not f.bundles
        assert f._hydrate_retry_at is not None
    finally:
        release.set()
    r._aurora_io.pool.shutdown(wait=True)
    r._aurora_io = None
    cp.list_cards = original
    monkeypatch.setattr(api, '_AURORA_PASS_BUDGET_S', 0.75)
    monkeypatch.setattr(api, '_AURORA_BOARD_BATCH_BUDGET_S', 6.0)
    f.tick()  # no source stamp change is needed to recover failed hydration
    assert not f.failures
    assert len(f.bundles) == 30


def test_aurora_next_tick_sees_card_parent_run_and_membership_mutations(monkeypatch, tmp_path):
    cp = CountingCP(1)
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    feed = api._load_feed()
    f = feed.Feed(r, emit=lambda _: None, clock=lambda: 1800000000.0)
    f.watch(['S0'])
    f.tick()
    before = f.bundles['S0']['bundle']['model']
    cp.cards['S0-a']['card'].update(title='Changed card', version=2)
    cp.cards['parent']['card']['title'] = 'Changed parent'
    # Mutations without a listed-card version change must also be read again.
    cp.cards['S0-b']['comments'] = [{'id': 'c', 'body': 'Changed comment'}]
    cp.cards['S0-b']['runs'] = [{'id': 'r', 'status': 'completed', 'summary': 'New run'}]
    cp.cards['shared-b']['card']['owning_session_id'] = 'foreign'
    cp.calls.clear()
    f._retry.add('S0')
    f.tick()
    bundle = f.bundles['S0']['bundle']
    assert bundle['model'] != before
    assert bundle['cards']['S0-a']['detail']['task']['title'] == 'Changed card'
    assert bundle['cards']['parent']['detail']['task']['title'] == 'Changed parent'
    assert bundle['cards']['S0-b']['detail']['comments'][0]['body'] == 'Changed comment'
    assert bundle['cards']['S0-b']['detail']['runs'][0]['id'] == 'r'
    assert 'shared-b' not in {t['id'] for t in bundle['tasks']}
    assert cp.calls[('card', 'parent')] == 1


def test_aurora_raw_singleflight_copies_failures_and_scope_isolation():
    api = _load_api()
    cp = CountingCP(1)
    cp.delay = 0.02
    from concurrent.futures import ThreadPoolExecutor
    shared = api._AuroraPassReads(cp)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(shared.get_card, ['S0-a'] * 8))
        assert cp.calls[('card', 'S0-a')] == 1
        rows[0]['card']['title'] = 'consumer mutation'
        assert shared.get_card('S0-a')['card']['title'] == 'S0-a'
        for _ in range(2):
            with pytest.raises(KeyError):
                shared.get_card('missing')
        assert cp.calls[('card', 'missing')] == 2
        cp.cards['empty'] = {}
        assert shared.get_card('empty') == {}
        cp.cards['empty'] = {'card': {'id': 'empty', 'title': 'Now available'}}
        assert shared.get_card('empty')['card']['title'] == 'Now available'
        assert cp.calls[('card', 'empty')] == 2
        other = api._AuroraPassReads(CountingCP(1))
        try:
            other.client.cards['S0-a']['card']['title'] = 'Other owner'
            assert other.get_card('S0-a')['card']['title'] == 'Other owner'
            assert shared.get_card('S0-a')['card']['title'] == 'S0-a'
        finally:
            other.close()
    finally:
        shared.close()


def test_prefetch_enters_poller_scope_on_its_executor_thread(monkeypatch):
    import contextlib
    import contextvars
    import types

    active = contextvars.ContextVar('test_poller', default=False)

    @contextlib.contextmanager
    def poller_reads():
        token = active.set(True)
        try:
            yield
        finally:
            active.reset(token)

    cache = types.ModuleType('hermes_cli.aurora_read_cache')
    cache.poller_reads = poller_reads
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_read_cache', cache)
    api = _load_api()
    cp = CountingCP(1)
    original_list, original_card = cp.list_cards, cp.get_card
    observed = []
    fetched = threading.Event()

    def listed(**kwargs):
        observed.append(('list', active.get(), threading.get_ident()))
        return original_list(**kwargs)

    def detail(cid):
        observed.append(('detail', active.get(), threading.get_ident()))
        fetched.set()
        return original_card(cid)

    cp.list_cards, cp.get_card = listed, detail
    shared = api._AuroraPassReads(cp)
    try:
        shared.prefetch([['S0']], ('ready', 'blocked'), 64)
        assert fetched.wait(5)
    finally:
        shared.close()
    assert {kind for kind, _, _ in observed} == {'list', 'detail'}
    assert all(scoped and thread != threading.get_ident() for _, scoped, thread in observed)
    assert active.get() is False


def test_explicit_client_reuses_core_stamped_details_without_caching_fresh_reads(monkeypatch):
    ak = pytest.importorskip('hermes_cli.aurora_kanban')
    api = _load_api()
    ak.invalidate_kanban_cache()
    calls = collections.Counter()
    card = {'id': 't_display', 'title': 'first', 'version': 1, 'status': 'blocked'}

    class Client(ak.AuroraKanbanClient):
        def _request(self, method, path, **kwargs):
            calls[path] += 1
            return copy.deepcopy({'cards': [card]} if path == '/v1/cards' else {'card': card, 'comments': []})

    cp = Client('http://127.0.0.1:1', api_token='fixture')
    # Expire the ordinary detail TTL immediately: only list-stamp reuse can pass.
    monkeypatch.setattr(ak, '_KANBAN_READ_CACHE_TTL_S', 0)
    try:
        for expected in ('first', 'first', 'second'):
            if expected == 'second':
                card.update(title=expected, version=2)
            shared = api._AuroraPassReads(cp, implicit_client=False)
            try:
                shared.list_cards()
                assert shared.get_card('t_display')['card']['title'] == expected
            finally:
                shared.close()
        assert calls['/v1/cards/t_display'] == 2
        cp.get_card('t_display')
        cp.get_card('t_display')
        assert calls['/v1/cards/t_display'] == 4, 'fences and mutations retain fresh reads'
    finally:
        ak.invalidate_kanban_cache()


def test_aurora_prefetch_and_foreground_share_one_small_concurrency_budget():
    api = _load_api()
    cp = CountingCP(8)
    cp.delay = 0.01
    shared = api._AuroraPassReads(cp)
    try:
        shared.prefetch([[f'S{i}'] for i in range(8)], ('ready', 'blocked'), 64)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(shared.get_card, [f'S{i}-a' for i in range(8)]))
    finally:
        shared.close()
    assert 2 <= cp.peak <= api._AURORA_READ_WORKERS
    assert all(n == 1 for key, n in cp.calls.items() if key[0] == 'card')


@pytest.mark.parametrize('open_count', [201, 500, 501])
def test_singleton_lineage_keeps_core_open_listing_completeness(monkeypatch, tmp_path, open_count):
    cp = CountingCP(0)
    cp.cards = {
        f'c{i}': {'card': {'id': f'c{i}', 'title': f'Card {i}', 'status': 'ready',
                          'owning_session_id': 'root', 'lane': 'example'}}
        for i in range(open_count)
    }
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(r, '_aurora_session_rows', lambda ids, **kw: {s: {} for s in ids})
    # Disable the core's cross-pass open-list cache for this injected transport.
    import hermes_cli.aurora_kanban as ak
    monkeypatch.setattr(ak, '_cached_open_cards', lambda cli: cli.list_cards(include_terminal=False, limit=500))
    expected = r.linked(['root'])
    with r.pass_scope(), r.batch(['root']):
        actual = r.linked(['root'])
    assert [c['id'] for c in actual] == [c['id'] for c in expected]
    assert len(actual) == min(open_count, 500)


def test_full_terminal_page_never_hides_newer_open_membership(monkeypatch, tmp_path):
    cp = CountingCP(0)
    cp.cards = {
        f'd{i}': {'card': {'id': f'd{i}', 'title': 'Old completion', 'status': 'done',
                          'owning_session_id': 'root', 'lane': 'example'}}
        for i in range(200)
    }
    cp.cards['new'] = {'card': {'id': 'new', 'title': 'New work', 'status': 'ready',
                              'owning_session_id': 'root', 'lane': 'example'}}
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(r, '_aurora_session_rows', lambda ids, **kw: {s: {} for s in ids})
    with r.pass_scope(), r.batch(['root']):
        assert [c['id'] for c in r.linked(['root'])] == ['new']
        assert len(r.done(['root'])) == api._AURORA_TERMINAL_PER_STATUS


def test_explicitly_bound_core_client_keeps_its_singleton_limit(monkeypatch, tmp_path):
    import functools
    cp = CountingCP(0)
    cp.cards = {
        f'c{i}': {'card': {'id': f'c{i}', 'status': 'ready',
                          'owning_session_id': 'root', 'lane': 'example'}}
        for i in range(201)
    }
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    import hermes_cli.aurora_kanban as ak
    monkeypatch.setattr(r, '_aurora_session_rows', lambda ids, **kw: {s: {} for s in ids})
    for name in ('session_tasks_for_panel', 'session_card_detail_for_panel'):
        monkeypatch.setattr(ak, name, functools.partial(getattr(ak, name), client=cp))
    monkeypatch.setattr(ak, 'AuroraKanbanClient', lambda: pytest.fail('must retain bound client'))
    assert len(r.linked(['root'])) == 200
    with r.pass_scope(), r.batch(['root']):
        assert len(r.linked(['root'])) == 200


def test_prefetch_does_not_block_a_different_sessions_read_and_closes_on_error(monkeypatch, tmp_path):
    cp = CountingCP(2)
    entered, release = threading.Event(), threading.Event()
    original = cp.list_cards
    def blocked(**kwargs):
        if kwargs.get('owning_session_id') == 'S1' and kwargs.get('include_terminal'):
            entered.set()
            assert release.wait(5)
        return original(**kwargs)
    cp.list_cards = blocked
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    captured = []
    class StopProbe(Exception):
        pass
    try:
        with pytest.raises(StopProbe), r.pass_scope(), r.batch(['S0', 'S1']):
            captured.append(r._local.batch['aurora_client'])
            assert entered.wait(2)
            # No join of the slow session is needed before S0 can publish.
            assert r.linked(['S0', 'shared'])
            assert r.done(['S0', 'shared'])
            release.set()
            raise StopProbe()
    finally:
        release.set()
    assert r._local.batch is None and r._local.pass_reads is None
    assert cp.active == 0
    # Pass work drained, but its reader-lifetime coordinators remain reusable.
    assert not captured[0]._prefetch_futures and not captured[0]._reads
    assert captured[0]._pool is r._aurora_io.coordinators
    pool = r._aurora_io
    r.retire()
    for executor in (pool.coordinators, pool.pool, pool.translators):
        for thread in executor._threads:
            thread.join(2)
        assert all(not thread.is_alive() for thread in executor._threads)


def test_unavailable_raw_listing_is_not_a_pass_wide_empty_result():
    api = _load_api()
    cp = CountingCP(0)
    original = cp.list_cards
    calls = []
    def flaky(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise OSError('CP unavailable')
        return original(**kwargs)
    cp.list_cards = flaky
    shared = api._AuroraPassReads(cp)
    try:
        with pytest.raises(OSError, match='CP unavailable'):
            shared.list_cards(include_terminal=False, limit=500)
        assert shared.list_cards(include_terminal=False, limit=500)
        assert shared.list_cards(include_terminal=False, limit=500)
        assert len(calls) == 2
    finally:
        shared.close()


def test_standalone_batch_uses_board_batch_budget_while_pass_scope_keeps_pass_budget(monkeypatch, tmp_path):
    cp = CountingCP(2)
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(api, '_AURORA_PASS_BUDGET_S', 0.4)
    monkeypatch.setattr(api, '_AURORA_BOARD_BATCH_BUDGET_S', 5.0)

    t0 = time.monotonic()
    with r.batch(['S0', 'S1']):
        client = r._batch_scope()['aurora_client']
        remaining = client.deadline - t0
        assert remaining > 2.0
        assert not r.batch_deadline_expired()

    t1 = time.monotonic()
    with r.pass_scope(), r.batch(['S0', 'S1']):
        client = r._batch_scope()['aurora_client']
        remaining = client.deadline - t1
        assert remaining < 1.5


def test_tick_with_many_watched_sessions_fits_pass_budget_at_realistic_cp_latency(monkeypatch, tmp_path):
    """20+ watched chats at ~150ms/request must hydrate in one Feed.tick() without a single
    'Aurora panel pass deadline exceeded' failure (the fixed 0.85s pass budget used to expire mid-sweep)."""
    sessions = 24
    cp = CountingCP(sessions)
    cp.delay = 0.15
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    feed = api._load_feed()
    f = feed.Feed(r, emit=lambda _: None)
    f.watch([f'S{i}' for i in range(sessions)])
    # Admission uses transport before prepare_pass too: it cannot spend the old
    # fixed deadline before the multi-session hydration budget is established.
    original_stamps = r.panel_stamps
    def slow_stamps(ids):
        time.sleep(0.9)
        return original_stamps(ids)
    monkeypatch.setattr(r, 'panel_stamps', slow_stamps)
    began = time.monotonic()
    f.tick()
    elapsed = time.monotonic() - began
    try:
        assert not f.failures, {s: v['error'] for s, v in f.failures.items()}
        assert len(f.bundles) == sessions
        # Real transport latency dominated: the pass is bounded by its (scaled) budget, not unbounded.
        assert elapsed < api._AURORA_BOARD_BATCH_BUDGET_S + 1.0
    finally:
        if r._aurora_io is not None:
            r._aurora_io.pool.shutdown(wait=True)


def test_tick_defers_tail_before_deadline_without_failure_or_starvation(monkeypatch, tmp_path):
    cp = CountingCP(24)
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    feed = api._load_feed()
    f = feed.Feed(r, emit=lambda _: None)
    f.watch([f'S{i}' for i in range(24)])
    original_compute = f.compute
    remaining = [4]
    order = []
    def near():
        return remaining[0] <= 0
    def compute(session, **kwargs):
        remaining[0] -= 1
        order.append(session)
        return original_compute(session, **kwargs)
    monkeypatch.setattr(r, 'pass_near_deadline', near)
    monkeypatch.setattr(f, 'compute', compute)
    f.tick()
    assert len(f.bundles) == 4
    assert not f.failures
    assert len(f._retry) == 20
    deferred = set(f._retry)
    remaining[0] = 100
    f.tick()
    assert not f.failures and len(f.bundles) == 24
    assert not f._retry
    assert order[4] in deferred


def test_pass_budget_scales_with_dirty_sessions_but_is_capped(monkeypatch, tmp_path):
    cp = CountingCP(2)
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(api, '_AURORA_PASS_BUDGET_S', 0.5)
    monkeypatch.setattr(api, '_AURORA_PASS_BASE_SESSIONS', 5)
    monkeypatch.setattr(api, '_AURORA_BOARD_BATCH_BUDGET_S', 2.0)
    with r.pass_scope():
        held = r._local.pass_reads
        t0 = held['started']
        assert held['deadline'] - t0 == pytest.approx(0.5)
        r.extend_pass_budget(5)  # the base budget already covers 5 chats
        assert held['deadline'] - time.monotonic() <= 0.5
        r.extend_pass_budget(10)  # 2x the chats -> 2x the budget
        assert held['deadline'] - t0 == pytest.approx(1.0)
        before = held['deadline']
        r.extend_pass_budget(2)  # never shrinks
        assert held['deadline'] >= before
        r.extend_pass_budget(1000)  # capped at the board-batch budget
        assert held['deadline'] - t0 == pytest.approx(2.0)
        # Repeated hydration extensions never renew the absolute pass budget.
        time.sleep(0.02)
        r.extend_pass_budget(1000)
        assert held['deadline'] - t0 == pytest.approx(2.0)

def test_800_card_owner_bounds_terminal_translation_before_enrichment(monkeypatch, tmp_path):
    ak = pytest.importorskip('hermes_cli.aurora_kanban')
    cp = CountingCP(1)
    cp.cards = {}
    for i in range(800):
        status = 'ready' if i < 4 else ('done' if i % 2 else 'archived')
        cid = f'large-{i}'
        cp.cards[cid] = {'card': {'id': cid, 'title': cid, 'status': status,
            'lane': 'example', 'owning_session_id': 'S0', 'version': 1},
            'runs': [], 'comments': [], 'dependencies': []}
    api, r = _current_core_reader(monkeypatch, tmp_path, cp)
    monkeypatch.setattr(r, '_aurora_session_rows', lambda ids, **kw: {
        s: {'_lineage_ids': [s]} for s in ids})
    translated = []
    real = ak.translate_card
    def translate(card, *args, **kwargs):
        translated.append(card['id'])
        return real(card, *args, **kwargs)
    monkeypatch.setattr(ak, 'translate_card', translate)
    start, cpu = time.monotonic(), time.process_time()
    with r.batch(['S0']):
        bundle = api._load_feed().Feed(r, emit=lambda _: None).compute('S0')
        opened, done = bundle['tasks'], bundle['done']
    elapsed, consumed = time.monotonic() - start, time.process_time() - cpu
    assert len(opened) == 4
    assert len(done) == 40
    assert len(bundle['cards']) == 4
    assert len(translated) == 2 * len(opened) + len(done)
    assert set(t['status'] for t in done) == {'done', 'archived'}
    assert elapsed < 1.0 and consumed < 0.5, (elapsed, consumed)
    assert not any(dict(k[1]).get('include_terminal') and 'status' not in dict(k[1])
                   for k in cp.calls if k[0] == 'list')
    print(f'800-card owner: wall={elapsed:.4f}s cpu={consumed:.4f}s translated={len(translated)}')
