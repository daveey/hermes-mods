# Board invalidation and pass-local Aurora reads.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
@dataclasses.dataclass
class BoardChanges:
    """Semantic invalidation, preserving each source's board coordinate."""
    sources: dict[tuple[str, str], set[str]] = dataclasses.field(default_factory=dict)
    sessions: set[str] = dataclasses.field(default_factory=set)
    full: bool = False

    def affects(self, held):
        if self.full or held['lineage'] & self.sessions:
            return True
        bundle = held['bundle']
        rows = list(bundle.get('tasks', [])) + list(bundle.get('done', []))
        rows += [dict(rec.get('detail', {}).get('task', {}), board=rec.get('board', 'default'))
                 for rec in bundle.get('cards', {}).values() if isinstance(rec, dict)]
        rows += [dict(id=parent, board=rec.get('board', 'default'))
                 for rec in bundle.get('cards', {}).values() if isinstance(rec, dict)
                 for parent in _diagnostic_refs(rec.get('detail', {}))]
        # Local and replica sources may share a board slug. Keep their cursors
        # and changed IDs separate; conservatively match both against that board's
        # held inputs (legacy chain records don't always retain gateway scope).
        return any(str(row.get('id')) in ids and (row.get('board') or 'default') == board
                   for row in rows for (_path, board), ids in self.sources.items())




# Bound HTTP work across membership prefetch and foreground/detail reads together.
# More concurrent sessions must not multiply the load on a single CP worker.
_AURORA_READ_WORKERS = 8
_AURORA_PASS_BUDGET_S = 0.85
# Feed.tick() hydrates every dirty chat inside one shared deadline. A fixed 0.85s only fits a
# handful of chats at real CP latency (100-230ms/request), so a sweep of 15-30 chats expired
# mid-pass and failed most of them at once. The hydration budget grows with the chats about to be
# read, up to _AURORA_BOARD_BATCH_BUDGET_S (the same ceiling BoardLane batches use).
# The base budget covers this many chats; each further chat adds base/this to the deadline.
_AURORA_PASS_BASE_SESSIONS = 1
# Background BoardLane batches hydrate up to BATCH_MAX (16) sessions on a
# dedicated worker thread outside Feed.tick(), where a 0.85s tick budget causes
# healthy multi-session batches to expire mid-batch and thrash on retries.
_AURORA_BOARD_BATCH_BUDGET_S = 6.0
# The panel shows recent receipts, not an owner's lifetime terminal archive.
# Filter at CP before decoding/enriching; never cap or replace open membership.
_AURORA_TERMINAL_PER_STATUS = 20
# Routing hint only, not a data cache. Board batches own fresh CoreReaders;
# retain saturation across them so startup does not download 500 full rows
# again for every batch. Owner queries remain fresh even if the board shrinks.
import threading

_AURORA_FULL_BOARDS = set()
_AURORA_FULL_BOARDS_LOCK = threading.Lock()


class _BoardReaderFactory:
    """Lane-owned execution capacity, never shared reader snapshots or thread locals."""
    def __init__(self, reader_type):
        self.reader_type = reader_type
        self.owner = reader_type()

    def __call__(self):
        reader = self.reader_type()
        reader._pool_owner = self.owner
        return reader

    def close(self):
        self.owner.retire()


class _AuroraReadPool:
    """Reader-lifetime I/O capacity: hung transports cannot grow subsequent passes."""
    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        self.pool = ThreadPoolExecutor(max_workers=_AURORA_READ_WORKERS,
                                       thread_name_prefix='panel-aurora-io')
        self.slots = threading.BoundedSemaphore(_AURORA_READ_WORKERS)
        # Core enrichment has occasional hidden I/O. Bound it separately
        # without serializing unrelated chats behind one slow translator.
        self.translators = ThreadPoolExecutor(max_workers=_AURORA_READ_WORKERS,
                                             thread_name_prefix='panel-aurora-translate')
        self.translation_slot = threading.BoundedSemaphore(_AURORA_READ_WORKERS)
        # Coordinators also allocate/decode large snapshots. Reuse their threads
        # across passes instead of leaving a new set of allocator arenas behind
        # on every hydration sweep.
        self.coordinators = ThreadPoolExecutor(max_workers=_AURORA_READ_WORKERS,
                                              thread_name_prefix='panel-aurora-read')
        self.open_board_full = False
        self._admission_lock = threading.Lock()
        self._closed = threading.Event()
        self._owner_closed = self._closed
        self._resolve_poller_reads()

    def borrow(self):
        # Share capacity, not the retirement fence. Admission and shutdown use
        # the same lock so a retired batch cannot enqueue work on the live owner.
        view = object.__new__(type(self))
        view.__dict__ = self.__dict__.copy()
        view._closed = threading.Event()
        view._owner_closed = self._closed
        return view

    def shutdown(self):
        # Serialize final executor admission with retirement, not network work.
        # A retained pass must not submit to an executor already shut down.
        with self._admission_lock:
            self._closed.set()
            if self._owner_closed is not self._closed:
                return
            for pool in (self.coordinators, self.translators, self.pool):
                pool.shutdown(wait=False, cancel_futures=True)

    def _resolve_poller_reads(self):
        # Resolve optional core integration once, not once per HTTP request.
        # Failed imports are not cached by Python and can repeatedly scan slow
        # import paths in standalone/no-core panel hosts.
        try:
            from hermes_cli.aurora_read_cache import poller_reads
        except ImportError:
            poller_reads = contextlib.nullcontext
        self.poller_reads = poller_reads

    def submit(self, fetch, deadline):
        if self._closed.is_set() or self._owner_closed.is_set():
            raise RuntimeError('Aurora panel reader is retired')
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not self.slots.acquire(timeout=remaining):
            raise TimeoutError('Aurora panel pass deadline exceeded')
        return self._submit_reserved(self.pool, self.slots, fetch, deadline)

    def _submit_reserved(self, pool, slot, fetch, deadline):
        # Future completion owns the reservation, including cancellation before
        # run() starts. A finally inside run leaks slots on queued cancellation.
        def run():
            if self._closed.is_set() or self._owner_closed.is_set():
                raise RuntimeError('Aurora panel reader is retired')
            if time.monotonic() >= deadline:
                raise TimeoutError('Aurora panel pass deadline exceeded')
            with self.poller_reads():
                return fetch()
        try:
            with self._admission_lock:
                if self._closed.is_set() or self._owner_closed.is_set():
                    raise RuntimeError('Aurora panel reader is retired')
                future = pool.submit(run)
        except BaseException:
            slot.release()
            raise
        future.add_done_callback(lambda _future: slot.release())
        return future

    def coordinate(self, fn, *args):
        with self._admission_lock:
            if self._closed.is_set() or self._owner_closed.is_set():
                raise RuntimeError('Aurora panel reader is retired')
            return self.coordinators.submit(fn, *args)

    def translate(self, fetch, deadline):
        if self._closed.is_set() or self._owner_closed.is_set():
            raise RuntimeError('Aurora panel reader is retired')
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not self.translation_slot.acquire(timeout=remaining):
            raise TimeoutError('Aurora panel pass deadline exceeded')

        future = self._submit_reserved(self.translators, self.translation_slot, fetch, deadline)
        return future.result(timeout=max(0.0, deadline - time.monotonic()))


class _AuroraPassReads:
    """One display pass's raw reads, shared by translators and prefetch workers.

    Cache raw responses, not enriched rows: execution ages and per-lineage
    selection remain owned by core. This pass adds no cross-pass TTL or version
    assumption; reads opt into core's bounded display cache on their actual
    executor thread (comments, parents and run heartbeats still revalidate).
    """
    def __init__(self, client, *, implicit_client=True, io_pool=None, deadline=None):
        self.client = client
        self.deadline = deadline if deadline is not None else time.monotonic() + _AURORA_PASS_BUDGET_S
        self._owns_io = io_pool is None
        self._io = io_pool if io_pool is not None else _AuroraReadPool()
        self._implicit_client = implicit_client
        endpoint = getattr(client, 'base_url', None)
        self._endpoint = endpoint if isinstance(endpoint, str) else None
        with _AURORA_FULL_BOARDS_LOCK:
            if self._endpoint in _AURORA_FULL_BOARDS:
                self._io.open_board_full = True
        self._lock = threading.Lock()
        self._reads = {}
        self._warming = set()
        self._warming_reads = set()
        self._queued_warms = set()
        self._stopped = threading.Event()
        self._pool = self._io.coordinators
        self._prefetch_futures = []

    def __getattr__(self, name):
        return getattr(self.client, name)

    def _read(self, key, fetch, *, cacheable=lambda value: True, copy_result=True):
        from concurrent.futures import Future
        with self._lock:
            if self._stopped.is_set():
                raise RuntimeError('Aurora panel pass is closed')
            future = self._reads.get(key)
            owner = future is None
            if owner:
                future = self._reads[key] = Future()
        if owner:
            try:
                raw = self._io.submit(fetch, self.deadline)
                value = raw.result(timeout=max(0.0, self.deadline - time.monotonic()))
                keep = cacheable(value)
                # Neither translators nor consumers can modify another read's snapshot.
                future.set_result(copy.deepcopy(value))
                if not keep:
                    with self._lock:
                        if self._reads.get(key) is future:
                            del self._reads[key]
            except BaseException as exc:
                future.set_exception(exc)
                with self._lock:
                    if self._reads.get(key) is future:
                        del self._reads[key]  # an outage/404 is never a successful empty read
        result = future.result(timeout=max(0.0, self.deadline - time.monotonic()))
        return copy.deepcopy(result) if copy_result else result

    def translate(self, fn, *args, **kwargs):
        # Core enrichment can do I/O outside the injected client (wait history).
        return self._io.translate(lambda: fn(*args, **kwargs), self.deadline)

    def list_cards(self, **kwargs):
        if (self._implicit_client and self._io.open_board_full
                and kwargs.get('owning_session_id') and not kwargs.get('include_terminal')
                and kwargs.get('limit') == 200):
            # A board can shrink below 500 after saturation. Query enough owner
            # rows to retain the implicit path's small-board completeness then.
            kwargs = {**kwargs, 'limit': 500}
        key = ('list', tuple(sorted(kwargs.items())))
        return self._read(key, lambda: self._list_cards(**kwargs))

    def _list_cards(self, **kwargs):
        pages = getattr(self.client, '_fetch_card_pages', None)
        if self._implicit_client and callable(pages):
            # Full rows carry arbitrary bodies and metadata and are capped to 50
            # per page. The panel consumes the canonical summary projection;
            # retain core's validated continuation and the same membership cap.
            limit = max(1, min(int(kwargs.get('limit', 500)), 500))
            offset = max(0, int(kwargs.get('offset', 0)))
            rows = pages({**kwargs, 'view': 'summary', 'limit': limit}, limit, offset)
        else:
            rows = self.client.list_cards(**kwargs)
        if kwargs == {'include_terminal': False, 'limit': 500} and len(rows) >= 500:
            # A full global page cannot answer membership. Remember only this
            # routing fact, never its rows: later passes query owners directly.
            self._io.open_board_full = True
            if self._endpoint is not None:
                with _AURORA_FULL_BOARDS_LOCK:
                    _AURORA_FULL_BOARDS.add(self._endpoint)
        return rows

    def _fetch_card(self, card_id):
        # Production core's get_card display cache decodes the entire lifetime
        # graph even on cache hits. Ask CP for exactly the histories the panel
        # retains, before JSON decoding, singleflight copies and translation.
        # Explicit injected clients retain their transport contract.
        request = getattr(self.client, '_request', None)
        if self._implicit_client and callable(request):
            from urllib.parse import quote
            return request('GET', '/v1/cards/' + quote(str(card_id), safe=''), query={
                'summary': True, 'events_limit': _CardDetailReaders._MAX_CARD_EVENTS,
                'runs_limit': _CardDetailReaders._MAX_CARD_RUNS,
                'comments_limit': _CardDetailReaders._MAX_CARD_COMMENTS,
            })
        return self.client.get_card(card_id)

    def get_card(self, card_id):
        return self._read(('card', card_id), lambda: self._fetch_card(card_id),
                          cacheable=lambda value: isinstance(value, dict)
                          and isinstance(value.get('card'), dict) and bool(value['card'].get('id')))

    def get_cards_summary(self, card_ids):
        ids = tuple(sorted({str(cid).strip() for cid in card_ids if str(cid).strip()}))
        if not ids:
            return {}
        return self._read(('summary', ids), lambda: self.client.get_cards_summary(list(ids)))

    def terminal_tasks_client(self):
        """Restrict core's terminal-inclusive listing before translation.

        Open tasks have their own independent read. A mixed first page can be
        filled by open tasks and hide all receipts (or translate open tasks twice).
        Server-side status queries bound both payload and enrichment work.
        """
        shared = self

        class TerminalClient:
            def __getattr__(self, name):
                return getattr(shared, name)

            def list_cards(self, **kwargs):
                if kwargs.get('include_terminal') and kwargs.get('owning_session_id'):
                    return [row for status in ('done', 'archived')
                            for row in shared.list_cards(**{
                                **kwargs, 'status': status,
                                'limit': _AURORA_TERMINAL_PER_STATUS})]
                return shared.list_cards(**kwargs)

        return TerminalClient()

    def session_tasks_client(self, ids):
        # Core's implicit-client singleton path uses the complete open board
        # (<500), whereas its explicit-client singleton path queries only 200.
        # Preserve the implicit path's membership when injecting this client.
        unique = list(dict.fromkeys(str(s).strip() for s in ids if str(s).strip()))
        shared = self
        if len(unique) > 1 and self._io.open_board_full:
            class OwnerClient:
                def __getattr__(self, name):
                    return getattr(shared, name)

                def list_cards(self, **kwargs):
                    if kwargs.get('owning_session_id') and not kwargs.get('include_terminal'):
                        kwargs = {**kwargs, 'limit': 500}
                    return shared.list_cards(**kwargs)
            return OwnerClient()
        if len(unique) != 1 or not self._implicit_client or self._io.open_board_full:
            return self
        sid = unique[0]

        class SingletonClient:
            def __getattr__(self, name):
                return getattr(shared, name)

            def list_cards(self, **kwargs):
                if kwargs == {'owning_session_id': sid, 'include_terminal': False, 'limit': 200}:
                    opened = shared.list_cards(include_terminal=False, limit=500)
                    if len(opened) < 500:
                        return [c for c in opened if str(c.get('owning_session_id') or '').strip() == sid]
                return shared.list_cards(**kwargs)

        return SingletonClient()

    def prefetch(self, lineages, statuses, card_limit):
        """Start only this chunk's reads; callers need not wait for other chats.

        Mirror core's exact open-board fast path and per-owner terminal query.
        Never use a truncated terminal list as authority for open membership.
        """
        # Membership is independent of lineage transport. Start it immediately
        # so a slow session batch and the open-board snapshot share wall time.
        opened_kwargs = dict(include_terminal=False, limit=500)
        if self._stopped.is_set():
            return
        try:
            if not self._io.open_board_full:
                self._queue_warm(('list', tuple(sorted(opened_kwargs.items()))),
                                 lambda: self._list_cards(**opened_kwargs))
        except RuntimeError:
            return
        for ids in lineages:
            if self._stopped.is_set():
                return
            ids = tuple(ids)
            if ids not in self._warming:
                self._warming.add(ids)
                try:
                    # A long resumed lineage can have 50 owners: warm receipt
                    # pages on bounded lanes rather than serializing 100 reads.
                    # Start receipt pages independently of the (potentially
                    # large/slow) open-board snapshot, not serially after it.
                    for sid in ids:
                        for status in ('done', 'archived'):
                            kwargs = dict(owning_session_id=sid, include_terminal=True,
                                          status=status, limit=_AURORA_TERMINAL_PER_STATUS)
                            key = ('list', tuple(sorted(kwargs.items())))
                            self._queue_warm(key,
                                lambda kwargs=kwargs: self._list_cards(**kwargs))
                    self._prefetch_futures.append(
                        self._io.coordinate(self._warm, ids, frozenset(statuses), card_limit))
                except RuntimeError:
                    return

    def _queue_warm(self, key, fetch):
        # Deduplicate BEFORE executor admission. Shared ancestors can occur in
        # every resumed chat's lineage; singleflight inside the worker alone
        # still queues thousands of redundant closures ahead of useful work.
        with self._lock:
            if self._stopped.is_set() or key in self._queued_warms:
                return
            self._queued_warms.add(key)
        self._prefetch_futures.append(self._io.coordinate(self._warm_once, key, fetch))

    def _warm_once(self, key, fetch, *, cacheable=lambda value: True):
        # A speculative follower need not wait for the owner's result. Otherwise
        # every coordinator can queue behind one shared ancestor while unrelated
        # lineages and raw HTTP slots sit idle. Foreground consumers still join
        # _read's Future, including errors; this is only prefetch admission.
        with self._lock:
            if key in self._reads or key in self._warming_reads:
                return
            self._warming_reads.add(key)
        # Populate the same singleflight snapshot without cloning a consumer
        # result which prefetch immediately discards. Keep foreground reads detached.
        self._read(key, fetch, cacheable=cacheable, copy_result=False)

    def _warm(self, ids, statuses, card_limit):
        try:
            # Internal membership filtering only reads this owned snapshot. Do not
            # clone the entire board once per watched lineage; external consumers
            # still receive independent deep copies through list_cards().
            opened_kwargs = dict(include_terminal=False, limit=500)
            opened = None if self._io.open_board_full else self._read(
                ('list', tuple(sorted(opened_kwargs.items()))),
                lambda: self._list_cards(**opened_kwargs), copy_result=False)
            seen = set()
            for sid in ids:
                if self._stopped.is_set():
                    return
                # Match done()'s server-filtered recent receipt reads exactly.
                for status in ('done', 'archived'):
                    kwargs = dict(owning_session_id=sid, include_terminal=True,
                                  status=status, limit=_AURORA_TERMINAL_PER_STATUS)
                    self._warm_once(('list', tuple(sorted(kwargs.items()))),
                                    lambda kwargs=kwargs: self._list_cards(**kwargs))
                rows = ([c for c in opened if str(c.get('owning_session_id') or '').strip() == sid]
                        if opened is not None and len(opened) < 500 and (len(ids) > 1 or self._implicit_client) else
                        self.list_cards(owning_session_id=sid, include_terminal=False, limit=200))
                for card in rows:
                    if self._stopped.is_set():
                        return
                    cid = card.get('id')
                    if not cid or cid in seen or card.get('status') not in statuses:
                        continue
                    seen.add(cid)
                    if len(seen) > card_limit:
                        return
                    try:
                        self._warm_once(('card', cid), lambda: self._fetch_card(cid),
                                        cacheable=lambda value: isinstance(value, dict)
                                        and isinstance(value.get('card'), dict) and bool(value['card'].get('id')))
                    except Exception:
                        pass  # foreground read owns failure reporting and retry
        except Exception:
            pass  # do not turn a prefetch failure into cached deletion

    def close(self):
        self._stopped.set()
        # Speculation must not spend the remaining display budget on close.
        # Running reads own detached Futures; stopped admission and clearing the
        # cache below prevent late work from publishing into another pass.
        for future in self._prefetch_futures:
            future.cancel()
        self._prefetch_futures.clear()
        if self._owns_io:
            self._io.shutdown()
        # A timed-out translator may retain this pass in an exception traceback.
        # Do not retain every successful raw snapshot until cyclic GC runs.
        with self._lock:
            self._reads.clear()
            self._warming.clear()
            self._warming_reads.clear()
            self._queued_warms.clear()


