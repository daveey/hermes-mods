# Control Plane session readers and pass-local caches.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
class _AuroraSessionAdmissionExpired(TimeoutError):
    """A shared flight expired before it could start transport."""


class CoreReaders(_CardDetailReaders):
    """Canonical Control Plane reads with thread/pass-local hydration."""

    def __init__(self, state_db: Optional[Path] = None):
        self._local = threading.local()
        self._aurora_io_lock = threading.Lock()
        self._aurora_io = None
        self._retired = False
        self._pool_owner = self
        self._card_pool = None
        self._aurora_sessions_lock = threading.Lock()
        self._aurora_sessions_cache = collections.OrderedDict()
        self._aurora_sessions_inflight = {}
        self._unavailable_lock = threading.Lock()
        self._unavailable_hits: set[str] = set()
        self.unavailable_scopes = frozenset()
        if state_db is None:
            from hermes_constants import get_hermes_home
            state_db = Path(get_hermes_home()) / 'state.db'
        self._state_db = Path(state_db)

    @classmethod
    def board_reader_factory(cls):
        """Fresh per-batch snapshots borrowing one lane's bounded executors."""
        return _BoardReaderFactory(cls)

    def _read_pool(self):
        with self._aurora_io_lock:
            if self._retired:
                raise RuntimeError('Aurora panel reader is retired')
            owner = self._pool_owner
            if owner is not self:
                if self._aurora_io is None:
                    self._aurora_io = owner._read_pool().borrow()
                return self._aurora_io
            if self._aurora_io is None:
                self._aurora_io = _AuroraReadPool()
            return self._aurora_io

    def _card_read_pool(self):
        import concurrent.futures

        with self._aurora_io_lock:
            if self._retired:
                raise RuntimeError('Aurora panel reader is retired')
            owner = self._pool_owner
            if owner is not self:
                return owner._card_read_pool()
            if self._card_pool is None:
                self._card_pool = concurrent.futures.ThreadPoolExecutor(
                    max_workers=_AURORA_READ_WORKERS, thread_name_prefix='panel-card-read')
            return self._card_pool

    def cache_identity(self):
        return ('legacy', str(self._state_db))

    def require_scope(self, scope: str):
        """Legacy readers never fail explicit-home scope checks."""
        return None

    def unavailable_seen(self) -> frozenset:
        with self._unavailable_lock:
            return frozenset(self._unavailable_hits)

    @staticmethod
    def _env_aurora_primary() -> bool:
        return os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in ('1', 'true', 'yes', 'on')

    @staticmethod
    def _env_aurora_kanban() -> bool:
        return os.environ.get('HERMES_AURORA_KANBAN', '').strip().lower() in ('1', 'true', 'yes', 'on')

    @classmethod
    def _aurora_kanban_active(cls) -> bool:
        try:
            from hermes_cli import aurora_kanban as _ak

            is_prim = getattr(_ak, 'is_primary', None)
            is_enab = getattr(_ak, 'is_enabled', None)
            if callable(is_prim) or callable(is_enab):
                return bool((callable(is_prim) and is_prim()) or (callable(is_enab) and is_enab()))
        except ImportError:
            pass
        return cls._env_aurora_primary() or cls._env_aurora_kanban()

    def boards(self) -> list[tuple[str, Path]]:
        return []

    def board_paths(self) -> list[Path]:
        return []

    def state_db(self) -> Path:
        return self._state_db

    def release(self) -> None:
        """Read resources are owned by the pass context."""

    def retire(self) -> None:
        self.release()
        with self._aurora_io_lock:
            self._retired = True
            pool, self._aurora_io = self._aurora_io, None
            cards, self._card_pool = self._card_pool, None
        if pool is not None:
            pool.shutdown()
        if cards is not None:
            cards.shutdown(wait=False, cancel_futures=True)
        with self._aurora_sessions_lock:
            self._aurora_sessions_cache.clear()
            self._aurora_sessions_inflight.clear()

    def stamps(self):
        return self.external_stamps()

    def external_capture(self, held, *, include_inventory=False):
        """Retired SQLite origin/replica inventories never regain authority."""
        empty = {s: () for s in held}
        if include_inventory:
            return empty, {'origin': [], 'history': [], 'replica': None, 'gateway': None, 'profile': None}
        return empty

    def diagnostic_stale(self, held):
        """The local actionability producer was retired; no diagnostic authority."""
        return set()



    @staticmethod
    def _external_refs(held):
        bundle = held.get('bundle') or {}
        rows = list(bundle.get('tasks', ())) + list(bundle.get('done', ()))
        for card_id, record in bundle.get('cards', {}).items():
            task = record.get('detail', {}).get('task', {})
            rows.append({**task, 'id': task.get('id') or card_id,
                         **{key: record[key] for key in ('gateway', 'profile', 'board')
                            if record.get(key)}})
        refs = {}
        for row in rows:
            if row.get('id') in held['refs']:
                refs.setdefault(row['id'], []).append(
                    {key: row.get(key) for key in ('gateway', 'profile', 'board')})
        # Old/restored bundles may lack hydrated scope. Preserve invalidation
        # until hydration supplies it; absence is not proof of another owner.
        for card_id in held['refs']:
            refs.setdefault(card_id, [{}])
        return refs

    @staticmethod
    def _pull_observation(row):
        # canonical hub projections have no source='replica' tag. Only these
        # known producers define synced_at as an observation, not task evidence.
        return row.get('source') == 'replica' or (
            row.get('remote') is True and row.get('via') in ('shepherd', 'origin'))

    @staticmethod
    def external_semantic(captured):
        """Replica pull time is observation metadata, not a changed card.

        Keep stale, executor evidence and every ledger field. The raw capture is
        retained separately so advance_external can carry the actual observation
        into the reducer; dropping its clock would prematurely expire evidence.
        """
        if captured is None:
            return None
        rows = [json.loads(row) for row in captured]
        for row in rows:
            if CoreReaders._pull_observation(row):
                row.pop('synced_at', None)
        return tuple(sorted(json.dumps(row, sort_keys=True, separators=(',', ':')) for row in rows))

    @staticmethod
    def advance_external(bundle, captured):
        """Pure observation carriage; never renew board reads or execution leases."""
        def identity(row):
            # Selection adds source='origin-obligation' to canonical rows. It
            # does not change the observation producer; board replicas do.
            producer = 'replica' if row.get('source') == 'replica' else row.get('via')
            binding = tuple(row.get(k) for k in (
                'origin_gateway', 'origin_profile', 'origin_session', 'binding_id')) if producer == 'origin' else ()
            return tuple(row.get(k) for k in ('gateway', 'profile', 'board', 'id', 'session')) + (producer,) + binding
        rows = [json.loads(row) for row in captured]
        clocks = {identity(row): row['synced_at'] for row in rows
                  if CoreReaders._pull_observation(row) and 'synced_at' in row}
        result = dict(bundle)
        for field in ('tasks', 'done'):
            result[field] = [{**row, 'synced_at': clocks[identity(row)]}
                             if CoreReaders._pull_observation(row) and identity(row) in clocks else row
                             for row in bundle[field]]
        return result

    def external_stamps(self):
        return tuple((str(p), self._stat(p)) for p in self.external_paths())

    def board_changes(self, cursor):
        """There is no local board cursor under CP."""
        return BoardChanges(), ()

    def lineage(self, session: str) -> list[str]:
        scope = getattr(self._local, 'batch', None)
        if scope is not None and session in scope['lineages']:
            result = scope['lineages'][session]
            if isinstance(result, tuple):
                # Replaying one batch failure must not accumulate every earlier
                # chat's compute frames on the same exception object.
                exc, traceback = result
                raise exc.with_traceback(traceback)
            return list(result)
        rows = self._aurora_session_rows([session], include_lineage=True)
        return list(dict.fromkeys([session, *((rows.get(session) or {}).get('_lineage_ids') or [])]))[:50]

    @contextmanager
    def batch(self, sessions):
        """Thread/pass-local canonical hydration shared across sessions."""
        previous = getattr(self._local, 'batch', None)
        if previous is not None:
            yield
            return
        sessions = list(dict.fromkeys(sessions))
        held = getattr(self._local, 'pass_reads', None)
        scope: dict[str, Any] = {'lineages': {}, 'cards': {}, 'deadline':
            held['deadline'] if held is not None else time.monotonic() + _AURORA_BOARD_BATCH_BUDGET_S}
        self._local.batch = scope
        try:
            client = self._aurora_pass_client(held if held is not None else scope)
            if client is not None:
                scope['aurora_client'] = client
                client.prefetch((), self._DEFAULT_LISTED_STATUSES, _load_feed().CHAIN_CARDS)
            try:
                rows = self._aurora_session_rows(sessions, include_lineage=True)
            except Exception as exc:
                # One failed batch is one failure, not N immediate singleton
                # retries that consume the same absolute hydration deadline.
                failure = (exc, exc.__traceback__)
                scope['lineages'].update((s, failure) for s in sessions)
            else:
                for s in sessions:
                    scope['lineages'][s] = list(dict.fromkeys(
                        [s, *((rows.get(s) or {}).get('_lineage_ids') or [])]))[:50]
            # The feed's bounded sweep prefetches its selected chunk in parallel.
            # BoardLane batches instead serve chats sequentially: speculative
            # details for later chats must not occupy the visible chat's slots.
            if client is not None and held is not None:
                client.prefetch((v[:50] for v in scope['lineages'].values() if isinstance(v, list)),
                                self._DEFAULT_LISTED_STATUSES, _load_feed().CHAIN_CARDS)
            yield
        finally:
            self._local.batch = previous
            if held is None and scope.get('aurora_client') is not None:
                scope['aurora_client'].close()

    def batch_deadline_expired(self) -> bool:
        scope = getattr(self._local, 'batch', None)
        client = scope.get('aurora_client') if isinstance(scope, dict) else None
        return client is not None and time.monotonic() >= client.deadline

    def _aurora_pass_client(self, held) -> Optional[_AuroraPassReads]:
        if 'aurora_client' in held:
            return held['aurora_client']
        if not self._aurora_kanban_active():
            return None
        try:
            from hermes_cli import aurora_kanban as ak
        except ImportError:
            return None
        helpers = [getattr(ak, name, None) for name in
                   ('session_tasks_for_panel', 'session_card_detail_for_panel')]
        if not all(callable(fn) and 'client' in inspect.signature(fn).parameters for fn in helpers):
            return None
        bound = [(getattr(fn, 'keywords', {}) or {}).get('client') for fn in helpers]
        if any(bound):
            # Do not override an explicitly supplied translator client, nor
            # combine readers of different owners/endpoints in one pass.
            if bound[0] is not bound[1]:
                return None
            client = bound[0]
        else:
            client = ak.AuroraKanbanClient()
        # Keep I/O capacity across passes: timed-out calls still occupy their
        # slots until transport completion, instead of spawning replacement pools.
        io_pool = self._read_pool()
        held['aurora_client'] = _AuroraPassReads(
            client, implicit_client=bound[0] is None, io_pool=io_pool,
            deadline=held.get('deadline'))
        return held['aurora_client']

    @contextmanager
    def pass_scope(self):
        """One feed pass on this thread: chunks share card records and Aurora raw reads, including nested parent
        hydration and per-owner listings. Prefetch has eight workers with a shared eight-request HTTP budget;
        the foreground can consume any completed read without joining other sessions.
        Created by the pass and dropped when it ends: never a cross-pass memo.
        """
        if getattr(self._local, 'pass_reads', None) is not None:
            yield
            return
        started = time.monotonic()
        self._local.pass_reads = {'cards': {}, 'started': started, 'deadline': started + _AURORA_PASS_BUDGET_S}
        try:
            yield
        finally:
            try:
                client = self._local.pass_reads.get('aurora_client')
                if client is not None:
                    client.close()
            finally:
                self._local.pass_reads = None

    def extend_pass_budget(self, session_count: int) -> None:
        """Grow the current pass's deadline to fit `session_count` chats about to be hydrated.

        The budget is measured from pass entry (including admission reads), scales with the
        chat count and is capped at the board-batch budget; it never shrinks an existing deadline.
        """
        held = getattr(self._local, 'pass_reads', None)
        if held is None:
            return
        scale = max(1.0, int(session_count) / _AURORA_PASS_BASE_SESSIONS)
        budget = min(max(_AURORA_BOARD_BATCH_BUDGET_S, _AURORA_PASS_BUDGET_S), _AURORA_PASS_BUDGET_S * scale)
        deadline = max(held['deadline'], held['started'] + budget)
        held['deadline'] = deadline
        client = held.get('aurora_client')
        if client is not None:
            client.deadline = max(client.deadline, deadline)

    def pass_near_deadline(self) -> bool:
        held = getattr(self._local, 'pass_reads', None)
        return held is not None and held['deadline'] - time.monotonic() < min(0.5, _AURORA_PASS_BUDGET_S / 2)

    def prepare_pass(self, sessions):
        # Warm all watched membership/details, not just the first tiny UI chunk.
        # Reduction and publication remain serial on the Feed owner thread.
        with self.batch(sessions):
            pass

    def _batch_scope(self):
        return getattr(self._local, 'batch', None)

    def _aurora_cp_session_tasks(self, ids, statuses):
        """Fetch session-linked cards directly from Aurora Control Plane HTTP API."""
        cp = _aurora_cp()
        cfg = cp['config'](self._state_db.parent, enable_keys=('HERMES_AURORA_PRIMARY', *cp['DEFAULT_ENABLE_KEYS']))
        if cfg is None:
            raise RuntimeError('Aurora CP card membership is not configured')
        base_url, token = cfg
        status_set = set(statuses)
        include_terminal = bool(status_set & {'done', 'archived', 'cancelled'})
        unique_ids = [str(sid) for sid in ids if sid]
        if not unique_ids:
            return []
        cards_by_sid = None
        if not include_terminal:
            now_m = time.monotonic()
            cached = getattr(self, '_aurora_open_cards_cache', None)
            if (cached is not None and cached[0] == base_url and (now_m - cached[1]) < 3.0
                    and getattr(self, '_cards_invalidation', None) == _AURORA_INVALIDATION):
                open_cards = cached[2]
            else:
                generation = _AURORA_INVALIDATION
                open_cards = list(cp['list_cards'](base_url, token, include_terminal=False, limit=500, timeout=5.0))
                self._aurora_open_cards_cache = (base_url, now_m, open_cards)
                self._cards_invalidation = generation
            if len(open_cards) < 500:
                sid_set = set(unique_ids)
                cards_by_sid = {sid: [] for sid in unique_ids}
                for card in open_cards:
                    osid = str(card.get('owning_session_id') or '')
                    if osid in sid_set:
                        cards_by_sid[osid].append(card)
        out = []
        seen = set()
        for sid in unique_ids:
            card_iter = (
                cards_by_sid[sid]
                if cards_by_sid is not None
                else ([card for status in ('done', 'archived') if status in status_set
                       for card in cp['list_cards'](base_url, token, owning_session_id=sid,
                           status=status, include_terminal=True,
                           limit=_AURORA_TERMINAL_PER_STATUS, timeout=5.0)]
                      if include_terminal else cp['list_cards'](base_url, token, owning_session_id=sid,
                                      include_terminal=False, limit=200, timeout=5.0))
            )
            for card in card_iter:
                cid = str(card.get('id') or '')
                if not cid or cid in seen:
                    continue
                if status_set and card.get('status') not in status_set:
                    continue
                seen.add(cid)
                board = str(card.get('board') or 'default')
                row = dict(card)
                row.setdefault('board', board)
                row.setdefault('key', f'{board}/{cid}')
                row.setdefault('session_id', sid)
                row.setdefault('via', 'owner')
                out.append(row)
        return out

    def _session_tasks(self, ids, statuses):
        if not self._aurora_kanban_active():
            raise RuntimeError('Aurora CP card membership is required')
        try:
            from hermes_cli import aurora_kanban as ak
        except ImportError:
            return self._aurora_cp_session_tasks(list(ids), tuple(statuses))
        panel_fn = getattr(ak, 'session_tasks_for_panel', None)
        if not callable(panel_fn):
            return self._aurora_cp_session_tasks(list(ids), tuple(statuses))
        scope = self._batch_scope()
        if scope is None:
            with self.batch(ids):
                return self._session_tasks(ids, statuses)
        client = scope.get('aurora_client')
        if client is not None:
            terminal = bool(set(statuses) & {'done', 'archived'})
            if not terminal:
                client.prefetch([list(ids)[:50]], statuses, _load_feed().CHAIN_CARDS)
            if not terminal and client._io.open_board_full:
                # Core's multi-owner path first downloads 500 full global rows
                # only to discard them and query owners when that page is full.
                # Use its explicit singleton path once saturation is observed.
                selected = client.session_tasks_client(ids)
                return [row for sid in dict.fromkeys(ids)
                        for row in client.translate(panel_fn, [sid], tuple(statuses), client=selected)]
            selected = client.terminal_tasks_client() if terminal else client.session_tasks_client(ids)
            return client.translate(panel_fn, list(ids), tuple(statuses), client=selected)
        return panel_fn(list(ids), tuple(statuses))

    def _aurora_profile_gateway(self):
        home = self.state_db().parent
        profile = home.name if home.parent.name == 'profiles' else 'default'
        return profile, os.environ.get('HERMES_GATEWAY_NAME', '').strip() or 'aurora'

    def _aurora_requests_for_session(self, session, lineage):
        aa = _aurora_asks_module()
        if not aa.is_aurora_cp_configured(home=self.state_db().parent):
            return []
        profile, gateway = self._aurora_profile_gateway()
        return aa.panel_requests(session, lineage, profile=profile, gateway=gateway, home=self.state_db().parent)

    def _aurora_requests_many(self, lineages):
        if not lineages:
            return {}
        aa = _aurora_asks_module()
        if not aa.is_aurora_cp_configured(home=self.state_db().parent):
            return {s: [] for s in lineages}
        profile, gateway = self._aurora_profile_gateway()
        return aa.panel_requests_many(lineages, profile=profile, gateway=gateway, home=self.state_db().parent)

    def _aurora_asks_stamps(self, sessions):
        ids = list(dict.fromkeys(str(s) for s in sessions))
        if not ids:
            return {}
        try:
            by_sid = self._aurora_requests_many({s: [s] for s in ids})
        except Exception:
            return {s: None for s in ids}
        out = {}
        for s in ids:
            reqs = by_sid.get(s)
            if not isinstance(reqs, list):
                out[s] = None
            else:
                out[s] = tuple(
                    (r.get('requestId'), r.get('revision'), r.get('state'), r.get('card_id'))
                    for r in reqs
                )
        return out

    def panel_stamp(self, session):
        return self.panel_stamps([session])[session]

    def panel_stamps(self, sessions):
        ids = list(dict.fromkeys(sessions))
        if not ids:
            return {}
        rows = self._aurora_session_rows(ids)
        stamps = self._aurora_asks_stamps([s for s in ids if s in rows])
        result = {}
        for sid in ids:
            if sid not in rows:
                result[sid] = (None, (), None)
                continue
            try:
                outcome = self._remote_outcome(rows[sid])
                outcome_stamp = json.dumps(outcome, sort_keys=True, separators=(',', ':')) if outcome is not None else None
                parent = rows[sid].get('parent_session_id')
                result[sid] = (outcome_stamp, stamps.get(sid), parent or '')
            except (TypeError, ValueError):
                result[sid] = None  # malformed per-chat capture cannot certify freshness
        return result

    def board_stamps(self):
        return ()

    def watch_paths(self) -> list[Path]:
        """Retain native checkpoint notifications, without watching local databases."""
        home = self.state_db().parent
        return [home / 'processes.json'] + [p / 'processes.json' for p in
            sorted((home / 'profiles').glob('*')) if p.is_dir()]

    def external_paths(self):
        return []

    def watch_directories(self):
        home = self.state_db().parent
        profiles = home / 'profiles'
        roots = [home, profiles]
        if profiles.is_dir():
            roots.extend(p for p in profiles.iterdir() if p.is_dir())
        return roots

    def panel_files_stamp(self):
        return None

    @staticmethod
    def _stat(base):
        out = []
        for f in (base, Path(f'{base}-wal')):
            try:
                st = os.stat(f)
                out.append((st.st_ino, st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def decision_store_stamp(self):
        """No legacy local decision store; Aurora CP owns asks."""
        return None

    def user_step_requests(self, session, lineage):
        """Read canonical ask/decision requests for one session without reconciling."""
        scope = getattr(self._local, 'batch', None)
        if scope is not None and scope['lineages'].get(session) == lineage:
            if 'request_capture' not in scope:
                groups = {s: ids for s, ids in scope['lineages'].items() if isinstance(ids, list)}
                try:
                    scope['request_capture'] = self._aurora_requests_many(groups)
                except Exception as exc:
                    # Share failure as failure for this pass, never as empty rows;
                    # the next source-admitted pass gets a fresh capture attempt.
                    scope['request_capture'] = exc
            captured = scope['request_capture']
            value = captured if isinstance(captured, Exception) else captured.get(session, [])
            if isinstance(value, Exception):
                raise value
            return copy.deepcopy(value)
        return self._aurora_requests_for_session(session, lineage)

    # The feed admits the producer per chat (inputs that moved), not for every chat on any source write.
    reconcile_scoped = True
    reconcile_min_interval_s = 3.0
    reconcile_safety_s = 30.0

    def reconciliation_stamp(self):
        """Source admission only: action-store writes cannot trigger their producer."""
        return self.external_stamps()

    reconcile_budgeted = True  # reconcile_sources honours a deadline and names the chats it did not reach

    def reconcile_sources(self, sessions, deadline=None):
        """Zero-LLM no-op under Aurora asks."""
        del sessions, deadline
        self.reconcile_unreached = []
        self.reconcile_timings = []
        return set()



    @staticmethod
    def _session_credential(url):
        from hermes_cli import aurora_env
        # Keep the session producer's two-key credential scope and precedence;
        # do not widen it to the general control-plane token group.
        return (aurora_env.resolve_cp_token(
            os.environ, keys=aurora_env.PRIMARY_TOKEN_ENV_KEYS[:2], read_file=False)
            or aurora_env.resolve_local_cp_env_token(
                url, home_raw=os.environ.get('HERMES_HOME', '').strip()))

    @staticmethod
    def _remote_outcome(row):
        """Null means absent producer output, malformed non-null is a source failure."""
        value = row.get('outcome') if row is not None else None
        if isinstance(value, str):
            value = json.loads(value)
        if value is not None and not isinstance(value, dict):
            raise TypeError('Aurora session outcome must be an object or null')
        return copy.deepcopy(value)

    def _aurora_session_rows(self, session_ids, *, include_lineage: bool = False):
        session_ids = list(session_ids)
        while True:
            try:
                return self._aurora_session_rows_once(session_ids, include_lineage=include_lineage)
            except _AuroraSessionAdmissionExpired:
                # Another caller may own a shorter capacity-admission budget.
                # Retry reservation using this caller's unchanged absolute deadline.
                continue

    def _aurora_session_rows_once(self, session_ids, *, include_lineage: bool = False):
        """Read only watched sessions; a bounded 3s cache coalesces stamps and decisions.

        Failure propagates to the feed's retry fence rather than becoming deletion.
        Explicit-home readers never consult global Aurora configuration or caches.
        """
        try:
            from hermes_cli import aurora_sessions as _as
        except ImportError as exc:
            raise RuntimeError('Aurora CP session reader is unavailable') from exc
        if not _as.is_aurora_primary_enabled():
            raise RuntimeError('Aurora CP session reads are required')
        # Use exactly the identity used by core's HTTP pool, not the asks
        # adapter's different token precedence. Hash credentials, never retain
        # them as cache keys or expose them in a panel stamp.
        profile = self._aurora_profile_gateway()[0]
        identity = (profile, _as.aurora_cp_url(), _AURORA_INVALIDATION,
                    hashlib.sha256(self._session_credential(_as.aurora_cp_url()).encode()).digest())
        unique_ids = list(dict.fromkeys(session_ids))
        from concurrent.futures import Future
        rows, waiting, owned = {}, {}, {}
        held = (getattr(getattr(self, '_local', None), 'pass_reads', None)
                or getattr(getattr(self, '_local', None), 'batch', None))
        deadline = held['deadline'] if held is not None else None

        def check_deadline():
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError('Aurora panel pass deadline exceeded')

        check_deadline()
        with self._aurora_sessions_lock:
            if self._retired:
                raise RuntimeError('Aurora panel reader is retired')
            if getattr(self, '_aurora_sessions_identity', None) != identity:
                self._aurora_sessions_cache.clear()
                self._aurora_sessions_identity = identity
            now = time.monotonic()
            for sid in unique_ids:
                cached = self._aurora_sessions_cache.get(sid)
                if (cached is not None and now - cached[0] < 3.0
                        and not (include_lineage and isinstance(cached[1], dict)
                                 and '_lineage_ids' not in cached[1])):
                    self._aurora_sessions_cache.move_to_end(sid)
                    rows[sid] = cached[1]
                    continue
                key = (identity, sid, include_lineage)
                future = self._aurora_sessions_inflight.get(key)
                if future is None:
                    future = self._aurora_sessions_inflight[key] = Future()
                    owned[sid] = future
                waiting[sid] = future

        if owned:
            # Reserve per-key futures under the cache lock, but never acquire
            # transport capacity, submit, or wait while holding that lock.
            started = threading.Event()

            def fetch():
                started.set()
                fetched = _as.get_sessions_batch(
                    list(owned), profile_name=profile, include_lineage=include_lineage)
                if not isinstance(fetched, dict):
                    raise TypeError(f'get_sessions_batch returned {type(fetched).__name__}, expected dict')
                result = {}
                for sid in owned:
                    row = fetched.get(sid)
                    # Defense in depth: a batch response is not authority to
                    # expose a foreign session/profile, even from a stale CP.
                    if row is not None and (not isinstance(row, dict)
                            or row.get('id') != sid
                            or row.get('profile_name') != profile):
                        row = None
                    result[sid] = copy.deepcopy(row)
                return result

            def complete(transport):
                # Complete/evict even after every caller has timed out. Only a
                # still-admitted foreground caller may publish into the TTL cache.
                with self._aurora_sessions_lock:
                    for sid, future in owned.items():
                        key = (identity, sid, include_lineage)
                        if self._aurora_sessions_inflight.get(key) is future:
                            del self._aurora_sessions_inflight[key]
                try:
                    fetched = transport.result()
                except BaseException as exc:
                    if isinstance(exc, TimeoutError) and not started.is_set():
                        exc = _AuroraSessionAdmissionExpired(str(exc))
                    for future in owned.values():
                        future.set_exception(exc)
                else:
                    for sid, future in owned.items():
                        future.set_result(fetched[sid])

            try:
                if deadline is None:
                    transport = Future()
                    try:
                        transport.set_result(fetch())
                    except BaseException as exc:
                        transport.set_exception(exc)
                else:
                    io_pool = self._read_pool()
                    transport = io_pool.submit(fetch, deadline)
            except BaseException as exc:
                transport = Future()
                transport.set_exception(exc)
            transport.add_done_callback(complete)

        for sid, future in waiting.items():
            check_deadline()
            rows[sid] = future.result(timeout=None if deadline is None else
                                      max(0.0, deadline - time.monotonic()))
        check_deadline()
        fetched_at = time.monotonic()
        with self._aurora_sessions_lock:
            # Invalidation/identity rotation or retirement while I/O was in
            # flight must not seed a newer generation's cache with stale rows.
            check_deadline()
            if (not self._retired and identity[2] == _AURORA_INVALIDATION
                    and self._aurora_sessions_identity == identity):
                for sid in waiting:
                    row = rows[sid]
                    previous = self._aurora_sessions_cache.get(sid)
                    # A plain read must not downgrade a concurrent lineage read.
                    if (previous is not None and isinstance(previous[1], dict)
                            and '_lineage_ids' in previous[1] and isinstance(row, dict)
                            and '_lineage_ids' not in row):
                        continue
                    self._aurora_sessions_cache[sid] = (fetched_at, row)
                    self._aurora_sessions_cache.move_to_end(sid)
                while len(self._aurora_sessions_cache) > 512:
                    self._aurora_sessions_cache.popitem(last=False)
        return {sid: copy.deepcopy(row) for sid, row in rows.items() if row is not None}

    def _aurora_session_outcomes(self, session_ids):
        rows = self._aurora_session_rows(session_ids)
        return {sid: self._remote_outcome(row) for sid, row in rows.items()}

    def decision_inputs(self, session, lineage):
        rows = self._aurora_session_rows([session])
        outcome = self._remote_outcome(rows.get(session))
        return {'outcome_json': outcome,
                'requests': self.user_step_requests(session, lineage) if session in rows else []}

    def decision_inputs_many(self, lineages):
        if not lineages:
            return {}
        rows = self._aurora_session_rows(lineages)
        scopes = {s: ids for s, ids in lineages.items() if s in rows}
        requests = self._aurora_requests_many(scopes) if scopes else {}
        result = {}
        for session in lineages:
            try:
                outcome = self._remote_outcome(rows.get(session))
                value = requests.get(session, [])
                if isinstance(value, Exception):
                    raise value
                result[session] = {'outcome_json': outcome, 'requests': copy.deepcopy(value)}
            except Exception as exc:
                result[session] = exc
        return result

    @staticmethod
    def _panel_input_module():
        path = Path(__file__).resolve().parents[1] / 'inputs.py'
        spec = importlib.util.spec_from_file_location('_session_panel_inputs', path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        with _AURORA_ASKS_LOCK:
            prev = sys.modules.get(spec.name)
            sys.modules[spec.name] = mod
            try:
                exec(compile(path.read_bytes(), str(path), 'exec'), mod.__dict__)
            except BaseException:
                if prev is None:
                    sys.modules.pop(spec.name, None)
                else:
                    sys.modules[spec.name] = prev
                raise
        return mod

    def runtime_stamp(self):
        return None

    def runtime_fingerprints(self, lineages):
        return dict.fromkeys(lineages)

    def _core_lineages(self, lineages):
        rows = self._aurora_session_rows(lineages, include_lineage=True)
        return {s: list(dict.fromkeys([s, *((rows.get(s) or {}).get('_lineage_ids') or [])])) for s in lineages}

    def runtime_inputs(self, session, lineage):
        """Read the surviving remote producer; local refresh and process authority retired."""
        rows = self._aurora_session_rows([session])
        return {'outcome_json': self._remote_outcome(rows.get(session)),
                'processes': []}

    def panel_inputs(self, session, lineage):
        return self._panel_input_module().read(self, session, lineage)

    _DEFAULT_LISTED_STATUSES = ('todo', 'ready', 'running', 'scheduled', 'review', 'blocked', 'triage')

    def linked(self, ids):
        try:
            from hermes_cli import kanban_session_activity as ksa
            statuses = tuple(ksa.LISTED_STATUSES)
        except ImportError:
            statuses = self._DEFAULT_LISTED_STATUSES
        return _calm(self._session_tasks(list(ids)[:50], statuses))

    def done(self, ids):
        # Open membership is read by linked(); do not enrich it a second time.
        return _calm(self._session_tasks(list(ids)[:50], ('done', 'archived')))

    def card(self, card_id: str, board: str):
        scope = self._batch_scope()
        if scope is None:
            return self._card(card_id, board)
        held = getattr(self._local, 'pass_reads', None)
        cards = held['cards'] if held is not None else scope['cards']
        key = (card_id, board)
        if key not in cards:
            value = self._card(card_id, board)
            if value is None:
                return None  # unavailable/missing is not a pass-wide negative cache
            cards[key] = value
        return copy.deepcopy(cards[key])

    def cards_batch(self, items: list[tuple[str, str]]) -> list[Optional[dict]]:
        """Hydrate a BFS frontier of ``(card_id, board)`` pairs concurrently under Aurora HTTP mode."""
        if not items:
            return []
        if len(items) == 1 or not self._aurora_kanban_active():
            return [self.card(cid, board) for cid, board in items]
        import concurrent.futures
        scope = self._batch_scope()
        cards_cache = None
        if scope is not None:
            held = getattr(self._local, 'pass_reads', None)
            cards_cache = held['cards'] if held is not None else scope['cards']
        results: list[Optional[dict]] = [None] * len(items)
        misses: list[tuple[str, str]] = []
        miss_positions: dict[tuple[str, str], list[int]] = {}
        for idx, (cid, board) in enumerate(items):
            key = (cid, board)
            if cards_cache is not None and key in cards_cache:
                results[idx] = copy.deepcopy(cards_cache[key])
            else:
                if key not in miss_positions:
                    misses.append(key)
                    miss_positions[key] = []
                miss_positions[key].append(idx)
        if misses:
            # Translators can issue nested parent reads. Carry this pass's raw
            # client explicitly; thread locals are not inherited by the pool.
            shared_client = scope.get('aurora_client') if scope is not None else None
            def _fetch(key: tuple[str, str]):
                previous = getattr(self._local, 'batch', None)
                if shared_client is not None:
                    self._local.batch = {'aurora_client': shared_client}
                try:
                    return key, self._card(key[0], key[1])
                finally:
                    self._local.batch = previous
            # Keep allocation-heavy translators on stable threads. A fresh pool
            # per BFS frontier leaves glibc arenas fragmented after every sweep.
            # Separate from prefetch and raw I/O: these workers may wait on both.
            pool = self._card_read_pool()
            for key, value in pool.map(_fetch, misses):
                if value is None:
                    continue
                if cards_cache is not None:
                    cards_cache[key] = value
                for idx in miss_positions[key]:
                    results[idx] = copy.deepcopy(value)
        return results

