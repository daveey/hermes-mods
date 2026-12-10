# Bounded card detail translation for CoreReaders.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
class _CardDetailReaders:
    _MAX_CARD_COMMENTS = 10
    _MAX_CARD_EVENTS = 30
    _MAX_CARD_RUNS = 10
    _MAX_TEXT_CHARS = 500

    @classmethod
    def _cp_card_events(cls, events):
        """Bound wire history and adapt ISO event times to the reducer's epoch contract."""
        from datetime import datetime, timezone
        result = copy.deepcopy(events[-cls._MAX_CARD_EVENTS:])
        for event in result:
            if isinstance(event, dict) and isinstance(event.get('created_at'), str):
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?', event['created_at']):
                    event['created_at'] = None
                    continue
                try:
                    stamp = datetime.fromisoformat(event['created_at'].replace('Z', '+00:00'))
                    event['created_at'] = stamp.replace(tzinfo=timezone.utc).timestamp() if stamp.tzinfo is None else stamp.timestamp()
                except (ValueError, OverflowError, OSError):
                    event['created_at'] = None  # unreadable time cannot establish an overdue decision
        return result

    @classmethod
    def _trim_card_detail(cls, rec):
        """Bound unused/large history and text fields on hydrated card details so high-churn cards do not bloat feed bundles."""
        if not isinstance(rec, dict):
            return rec
        detail = rec.get('detail')
        if not isinstance(detail, dict):
            return rec
        cap = cls._MAX_CARD_COMMENTS
        max_chars = cls._MAX_TEXT_CHARS
        changed = False
        new_detail = None

        def _ensure_detail():
            nonlocal changed, new_detail
            if new_detail is None:
                new_detail = dict(detail)
                changed = True
            return new_detail

        comments = detail.get('comments')
        if isinstance(comments, list):
            trimmed_comments = comments[-cap:] if len(comments) > cap else comments
            slim_comments = []
            comments_changed = len(trimmed_comments) != len(comments)
            for c in trimmed_comments:
                if isinstance(c, dict) and isinstance(c.get('body'), str) and len(c['body']) > max_chars:
                    slim_comments.append({**c, 'body': c['body'][:max_chars] + '…'})
                    comments_changed = True
                else:
                    slim_comments.append(c)
            if comments_changed:
                _ensure_detail()['comments'] = slim_comments

        events = detail.get('events')
        if isinstance(events, list) and len(events) > cls._MAX_CARD_EVENTS:
            _ensure_detail()['events'] = events[-cls._MAX_CARD_EVENTS:]

        runs = detail.get('runs')
        if isinstance(runs, list):
            trimmed_runs = runs[-cls._MAX_CARD_RUNS:] if len(runs) > cls._MAX_CARD_RUNS else runs
            slim_runs = []
            runs_changed = len(trimmed_runs) != len(runs)
            for run in trimmed_runs:
                if isinstance(run, dict):
                    r_mod = None
                    for field in ('result', 'output', 'stdout', 'stderr', 'error', 'body'):
                        val = run.get(field)
                        if isinstance(val, str) and len(val) > max_chars:
                            if r_mod is None:
                                r_mod = dict(run)
                            r_mod[field] = val[:max_chars] + '…'
                            runs_changed = True
                    if 'metadata' in run and isinstance(run['metadata'], dict) and run['metadata']:
                        if r_mod is None:
                            r_mod = dict(run)
                        r_mod.pop('metadata', None)
                        runs_changed = True
                    slim_runs.append(r_mod if r_mod is not None else run)
                else:
                    slim_runs.append(run)
            if runs_changed:
                _ensure_detail()['runs'] = slim_runs

        if isinstance(detail.get('attachments'), list) and detail['attachments']:
            _ensure_detail()['attachments'] = []

        task_d = detail.get('task')
        if isinstance(task_d, dict):
            slim_task = _slim_task_row(task_d, keep_result_max=max_chars, drop_nested=True)
            if slim_task is not task_d:
                _ensure_detail()['task'] = slim_task

        if changed:
            return {**rec, 'detail': new_detail}
        return rec

    def _aurora_cp_card_detail(self, card_id: str, board: str):
        """Fetch slim `{detail, board}` directly from Aurora Control Plane HTTP API when aurora_kanban lacks panel helpers."""
        import urllib.error
        cp = _aurora_cp()
        cfg = cp['config'](self._state_db.parent, enable_keys=('HERMES_AURORA_PRIMARY', *cp['DEFAULT_ENABLE_KEYS']))
        if cfg is None:
            raise RuntimeError('Aurora CP card detail is not configured')
        base_url, token = cfg
        try:
            resp = cp['get_card'](base_url, token, str(card_id), timeout=5.0)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        card = (
            resp.get('card')
            if isinstance(resp, dict) and isinstance(resp.get('card'), dict)
            else (resp if isinstance(resp, dict) and resp.get('id') else None)
        )
        if not isinstance(card, dict) or not card.get('id'):
            return None
        task_d = dict(card)
        resolved_board = str(task_d.get('board') or task_d.get('lane') or board or 'default')
        task_d.setdefault('board', resolved_board)
        raw_deps = (
            task_d.get('dependencies')
            if isinstance(task_d.get('dependencies'), list)
            else (resp.get('dependencies') if isinstance(resp, dict) and isinstance(resp.get('dependencies'), list) else [])
        )
        deps = [
            str(d.get('id') if isinstance(d, dict) else d)
            for d in raw_deps
            if (d.get('id') if isinstance(d, dict) else d)
        ]
        runs = list(resp.get('runs') or task_d.get('runs') or []) if isinstance(resp, dict) else list(task_d.get('runs') or [])
        comments = list(resp.get('comments') or task_d.get('comments') or []) if isinstance(resp, dict) else list(task_d.get('comments') or [])
        if len(comments) > self._MAX_CARD_COMMENTS:
            comments = comments[-self._MAX_CARD_COMMENTS:]
        if isinstance(task_d.get('comments'), list) and len(task_d['comments']) > self._MAX_CARD_COMMENTS:
            task_d['comments'] = task_d['comments'][-self._MAX_CARD_COMMENTS:]
        events = list(resp.get('events') or task_d.get('events') or []) if isinstance(resp, dict) else list(task_d.get('events') or [])
        detail = {
            'task': task_d,
            'runs': runs,
            'comments': comments,
            'events': self._cp_card_events(events),
            'parents': [{'id': d} for d in deps],
            'children': [],
            'attachments': [],
            'links': {'parents': deps, 'children': []},
            'source': 'aurora',
        }
        return self._trim_card_detail({'detail': detail, 'board': resolved_board})

    def _card(self, card_id: str, board: str):
        """Slim canonical card detail, or None for a CP-confirmed miss."""
        if not self._aurora_kanban_active():
            raise RuntimeError('Aurora CP card detail is required')
        try:
            from hermes_cli import aurora_kanban as _ak
        except ImportError:
            return self._aurora_cp_card_detail(card_id, board or 'default')
        detail_fn = getattr(_ak, 'session_card_detail_for_panel', None)
        if callable(detail_fn):
            # Preserve additive CP fields through older core translators without
            # another per-card read or process-global monkeypatching.
            scope = getattr(self._local, 'batch', None)
            shared = scope.get('aurora_client') if scope is not None else None
            client = shared or (getattr(detail_fn, 'keywords', {}) or {}).get('client') or _ak.AuroraKanbanClient()
            captured = {}
            captured_detail = {}
            normalize_events = self._cp_card_events

            class CaptureClient:
                def __getattr__(self, name):
                    return getattr(client, name)

                def get_card(self, cid):
                    raw = client.get_card(cid)
                    if cid == card_id and isinstance(raw, dict):
                        captured.update(raw.get('card') or {})
                        if isinstance(raw.get('events'), list):
                            captured_detail['events'] = normalize_events(raw['events'])
                    return raw

            translate = shared.translate if shared is not None else lambda fn, *a, **kw: fn(*a, **kw)
            rec = translate(detail_fn, card_id, board=board or 'default', client=CaptureClient())
            if isinstance(rec, dict):
                detail = rec.get('detail') or {}
                task = detail.get('task')
                if isinstance(task, dict) and 'unacked_directive_count' in captured:
                    task['unacked_directive_count'] = captured['unacked_directive_count']
                if 'events' in captured_detail:
                    detail['events'] = captured_detail['events']
            return self._trim_card_detail(rec)
        return self._aurora_cp_card_detail(card_id, board or 'default')

