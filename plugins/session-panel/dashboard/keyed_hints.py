"""Panel adapter for the native keyed hints shipped by loaded notifications.

Hints are discovery only. Canonical panel readers/writers still own hydration.
Unsupported cores/sources retain legacy admission. One watcher owns the 30s
recovery clock; hints never postpone that deadline.
"""
from __future__ import annotations

import time


class KeyedHints:
    def __init__(self, *, clock=time.monotonic):
        try:
            from tui_gateway.notification_loaded_f import Scheduler
            from tui_gateway.kanban_remote_notices import hub_db_path
        except ImportError:
            raise
        self.reader = Scheduler()  # passive hint cursor; no notification actions/thread
        self.reader.source_dirty = False
        self.path = hub_db_path()
        self.clock = clock
        self.next_reconcile = clock() + 30.0
        self.known = {}

    def due(self):
        now = self.clock()
        if now < self.next_reconcile:
            return False
        self.next_reconcile = now + 30.0
        return True

    def sessions(self, held, profile):
        import os
        try:
            from hermes_cli import aurora_kanban as _ak

            is_primary_fn = getattr(_ak, 'is_primary', None)
            is_enabled_fn = getattr(_ak, 'is_enabled', None)
            if (callable(is_primary_fn) and is_primary_fn()) or (callable(is_enabled_fn) and is_enabled_fn()):
                return set()
        except Exception:
            pass
        if os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in ('1', 'true', 'yes', 'on'):
            return set()
        import json
        from contextlib import closing
        try:
            from tui_gateway.kanban_remote_notices import _ro
            from tui_gateway.kanban_remote_notices import _linked_chats
            from tui_gateway.kanban_remote_notices_keyed import KEY_BATCH, read_rows
        except ImportError as exc:
            raise RuntimeError('native keyed source unavailable; retain legacy source') from exc
        with closing(_ro(self.path)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='replica_poll_metadata'").fetchone() is None:
                raise RuntimeError('native keyed index unavailable; retain legacy source')
        prior = self.reader.last_seq, self.reader.source_identity
        self.reader.source_dirty = False
        keys = self.reader._changed_keys()
        if not keys:
            return set()
        # Separate legacy 2-segment keys (e.g. 'default/t_xxx', count('/') < 2) from
        # canonical 3-segment keys before calling read_rows(). read_rows() marks
        # _ready=False whenever a legacy key is in its input; rewinding last_seq on
        # historical legacy rows traps the cursor at seq=0 in an infinite 5x/sec loop.
        canonical = [(gw, k) for gw, k in keys if str(k).count('/') >= 2]
        legacy = [(gw, k) for gw, k in keys if str(k).count('/') < 2]
        try:
            me, _ready, rows = read_rows(self.path, canonical)
            if not _ready:
                raise RuntimeError('native keyed source incomplete; retain legacy source')
        except Exception:
            self.reader.last_seq, self.reader.source_identity = prior
            raise
        # Still extract linked chats for any non-local legacy rows so hints never drop
        # freshness; the fixed 30s reconcile clock retains alias-supersession coverage.
        if legacy:
            by_owner: dict[str, list[str]] = {}
            for gw, k in legacy:
                if gw != me:
                    by_owner.setdefault(gw, []).append(k)
            if by_owner:
                with closing(_ro(self.path)) as conn:
                    for owner, owned in by_owner.items():
                        for at in range(0, len(owned), KEY_BATCH):
                            batch = owned[at:at + KEY_BATCH]
                            marks = ','.join('?' * len(batch))
                            for gw, k, data in conn.execute(
                                f"SELECT gw, key, data FROM replica WHERE coll = 'tasks' AND gw = ? AND key IN ({marks})",
                                (owner, *batch),
                            ).fetchall():
                                try:
                                    task = json.loads(data)
                                except (TypeError, ValueError):
                                    continue
                                if isinstance(task, dict):
                                    rows.append((str(gw), str(k), task))
        links = { (gw, key): {sid for p, sid in _linked_chats(task, me) if p == profile}
                  for gw, key, task in rows }
        affected = set()
        for gw, key in keys:
            chats = self.known.get((gw, key), set()) | links.get((gw, key), set())
            # The canonical key is gateway/profile/board/task; a held dependency
            # may not itself be linked to this chat. Conservative legacy refs
            # lacking owner coordinates retain invalidation, never false freshness.
            card_id = key.rsplit('/', 1)[-1]
            for session, value in held.items():
                if chats.intersection(value['lineage']) or card_id in value['refs']:
                    affected.add(session)
            self.known[(gw, key)] = links.get((gw, key), set())
        # Membership cache only covers watched chats; no unbounded source history.
        lineages = set().union(*(v['lineage'] for v in held.values())) if held else set()
        self.known = {k: v for k, v in self.known.items() if v & lineages}
        return affected
