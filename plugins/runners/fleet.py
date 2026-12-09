"""Fleet view: machines with a fixed number of slots and what fills them.

Gateway workers come from the Board machine registry plus live Board leases in
the local sync-shadow replicas; CI workers come from the collector inventory,
grouped into machines by runner name. Pure functions; callers do the I/O.
"""
import json
import os
import re
import sqlite3
import time as _time
from pathlib import Path

UNSEEN_MS = 10 * 60 * 1000
# The core refreshes the registry every 60 s; three missed refreshes means the Board is not answering.
REGISTRY_STALE_S = 180
# Gateways report load every 30 s; older than this, the meters say how old.
METRICS_STALE_MS = 2 * 60 * 1000
_METRIC_KEYS = ('cpu_load1', 'cpus', 'mem_used_pct', 'disk_free_gb', 'disk_total_gb')


def _load(raw, now_ms):
    """Registry ``metrics`` -> ``{values..., at, stale}``, or None when never reported."""
    if not isinstance(raw, dict) or not isinstance(raw.get('at'), (int, float)):
        return None
    out = {k: raw[k] for k in _METRIC_KEYS if isinstance(raw.get(k), (int, float))}
    return dict(out, at=raw['at'], stale=now_ms - raw['at'] > METRICS_STALE_MS)
# Labels every runner on a platform carries; they say nothing about the machine.
_PLATFORM = {'self-hosted', 'linux', 'x64', 'macos', 'arm64', 'windows'}
_SLOT_LABEL = re.compile(r'^ci-capacity-slot-\d+$')
_EPHEMERAL = re.compile(r'^(.+?)[-_]i-[0-9a-f]{8,}(?:-.*)?$')
_NUMBERED = re.compile(r'^(.+?)-(\d{1,3})$')


def _load_sqlite_ro():
    import importlib.util
    import sys
    import uuid
    path = Path(__file__).resolve().parents[1] / "sqlite_ro.py"
    name = f"_hermes_helper_sqlite_ro_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod.ro_connect


_sqlite_ro_connect = _load_sqlite_ro()


def _ro_connect(path, timeout=5):
    """Read-only open via shared ``plugins/sqlite_ro.py``."""
    return _sqlite_ro_connect(path, timeout=timeout, connect_fn=sqlite3.connect)


# Worker lifecycle events (the autoscaler's ledger): what the panel's timeline draws.
EVENT_KINDS = ('launched', 'ready', 'draining', 'removed')
EVENTS_WINDOW_S = 24 * 3600
EVENTS_LIMIT = 500
# Per sqlite wait. A locked ledger costs two waits at most (mode=ro, then the mode=rw fallback).
_EVENTS_TIMEOUT_S = 0.4


def scaler_ledger_path(env=None):
    """The autoscaler's ledger: ``HERMES_WORKER_SCALER_LEDGER``, else ``~/.hermes/state/worker-scaler.db``."""
    override = (os.environ if env is None else env).get('HERMES_WORKER_SCALER_LEDGER')
    return Path(override) if override else Path.home() / '.hermes' / 'state' / 'worker-scaler.db'


def _scaler_pg(path):
    # The dashboard loads fleet.py standalone, so package-relative imports fail.
    import importlib.util
    import sys
    import uuid
    helper = Path(__file__).resolve().parents[1] / 'compute-rentals/pg_bridge.py'
    name = '_fleet_ledger_pg_' + uuid.uuid4().hex
    spec = importlib.util.spec_from_file_location(name, helper)
    if spec is None or spec.loader is None:
        raise ImportError('cannot load CP ledger adapter')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module.open_ledger_pg(path, 'worker_scaler', read_only=True, timeout=1)


def worker_events(ledger_path, since_s, now_s, limit=EVENTS_LIMIT):
    """Lifecycle events with ``since_s <= at <= now_s``, oldest first: ``[{at, worker, kind, reason, instance}]``.

    Read-only: never creates or writes the ledger. Only EVENT_KINDS are returned; of more than
    ``limit`` the newest are kept. A row that is not a well-formed event is left out. A host
    without the ledger or its ``events`` table (every host but the autoscaler's), a locked or
    unreadable database, or any other failure reads as no events: ``[]``, never an exception.
    """
    try:
        limit = int(limit)
        path = Path(ledger_path)
        if limit <= 0:
            return []
        db = _scaler_pg(path)
        if db is None:
            if not path.is_file():
                return []
            db = _ro_connect(path, timeout=_EVENTS_TIMEOUT_S)
        try:
            rows = db.execute(
                'SELECT at, slot, iid, kind, reason FROM events WHERE at >= ? AND at <= ? '
                f"AND kind IN ({', '.join('?' * len(EVENT_KINDS))}) ORDER BY at DESC, id DESC LIMIT ?",
                (float(since_s), float(now_s), *EVENT_KINDS, limit)).fetchall()
        finally:
            db.close()
    except Exception:  # sqlite3.Error, OSError, a bad argument: the view goes on without a timeline
        return []
    out = []
    for at, slot, iid, kind, reason in reversed(rows):
        # sqlite columns are untyped: a text ``at`` sorts above every number and is dropped by the range.
        if (isinstance(at, bool) or not isinstance(at, (int, float)) or not isinstance(slot, str)
                or not slot.strip() or not isinstance(reason, str)):
            continue
        out.append(dict(at=float(at), worker=slot, kind=kind, reason=reason,
                        instance=iid if isinstance(iid, str) and iid else None))
    return out


STOPPED_TTL_MS = 24 * 3600 * 1000


def is_probe(name, entry=None):
    entry = entry or {}
    name = str(name or '').lower()
    return (entry.get('host_type') == 'probe' or name.startswith(('probe-', 'canary-', 'diagnostic-'))
            or '-probe' in name or any(str(label).lower().startswith(('probe:', 'canary:'))
                                         for label in entry.get('labels') or ()))


def visible_gateways(section, now_ms):
    """Display hygiene only: retain registry/lease data; count omitted probes and old stopped rows.

    ASG rows have no authoritative desired-set evidence here, so use the same TTL.
    Never age out a running, local, unknown-age or stale-registry machine.
    """
    rows, probes, stopped = [], 0, 0
    for row in section.get('machines', []):
        if is_probe(row.get('name'), row):
            probes += 1
        elif (section.get('state') == 'ready' and row.get('state') == 'stopped'
              and not row.get('running') and not row.get('me')
              and isinstance(row.get('last_seen'), (int, float))
              and now_ms - row['last_seen'] > STOPPED_TTL_MS):
            stopped += 1
        else:
            rows.append(row)
    return dict(section, machines=rows,
                hidden_probes=section.get('hidden_probes', 0) + probes,
                hidden_stopped=section.get('hidden_stopped', 0) + stopped)


def with_worker_events(section, ledger_path, now_s, *, include_launching=True):
    """The gateway section plus ``events`` (last EVENTS_WINDOW_S) and ``events_since`` (epoch seconds)."""
    since = now_s - EVENTS_WINDOW_S
    events = worker_events(ledger_path, since, now_s)
    launching, typical = launching_workers(section.get('machines', []), events)
    # Registration precedes readiness: retain the registry hold/popover state,
    # but carry the boot clock through NODE/VERIFY until the enrolling hold lifts.
    latest = {e['worker']: e for e in sorted(events, key=lambda e: e['at'])}
    machines = []
    for m in section.get('machines', []):
        event = latest.get(m['name'], {})
        enrolling = m.get('state') == 'draining' and str(m.get('hold_reason', '')).startswith('worker-scaler: enrolling ')
        machines.append(dict(m, launched_at=event['at'])
                        if enrolling and event.get('kind') == 'launched' else m)
    return visible_gateways(dict(section, machines=[*machines, *(launching if include_launching else [])],
                events=[e for e in events if not is_probe(e['worker'])],
                events_since=since, launch_ready_s=typical), now_s * 1000)


def launching_workers(machines, events):
    """Pure ledger projection: booting workers and median completed boot seconds.

    Events are epoch seconds. Pair within one launch lifecycle; a removal or a
    new launch closes the previous attempt. Registry rows always take precedence.
    """
    from collections import Counter
    from statistics import median
    latest, pending, durations = {}, {}, []
    for e in sorted(events, key=lambda e: e['at']):
        name, kind = e['worker'], e['kind']
        latest[name] = e
        if kind == 'launched':
            pending[name] = e
        elif kind in ('ready', 'removed'):
            launch = pending.pop(name, None)
            if (kind == 'ready' and launch and e['at'] > launch['at']
                    and (not launch.get('instance') or not e.get('instance')
                         or launch['instance'] == e['instance'])):
                durations.append(e['at'] - launch['at'])
    counts = Counter(m['slots'] for m in machines
                     if m.get('name') != 'hub' and 'machine:hub' not in m.get('labels', [])
                     and isinstance(m.get('slots'), int) and m['slots'] > 0)
    # No worker registry evidence yet: the pool's standard six-card worker.
    slots = sorted(counts, key=lambda n: (-counts[n], n))[0] if counts else 6
    registered = {m['name'] for m in machines}
    rows = [dict(name=name, state='launching', launched_at=e['at'], slots=slots, running=[])
            for name, e in sorted(latest.items())
            if e['kind'] == 'launched' and name not in registered]
    return rows, median(durations) if durations else None


def _replicas(shadow_dir, boards):
    """Board replica files, limited to ``boards`` (the slugs this gateway syncs) when known.

    A board dropped from ``kanban.sync.boards`` keeps its last replica in the shadow dir forever; its
    frozen ready rows showed as waiting cards on an idle machine (hub, 2026-11-21: an archived askeve
    card still "ready" in a replica last written 2026-11-12). None scans every replica.
    """
    paths = sorted(Path(shadow_dir).glob('*.db'))
    return paths if boards is None else [p for p in paths if p.stem in boards]


def live_leases(shadow_dir, now_ms, boards=None):
    """Live leases from each synced board replica: [{board, task, title, holder, started_at}]."""
    out = []
    for path in _replicas(shadow_dir, boards):
        try:
            db = _ro_connect(path, timeout=1)
        except sqlite3.Error:
            continue
        try:
            rows = db.execute(
                'SELECT id, title, lease_holder, started_at FROM tasks '
                'WHERE lease_holder IS NOT NULL AND lease_expires > ? ORDER BY started_at, id',
                (now_ms,)).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            db.close()
        out += [dict(board=path.stem, task=t, title=title, holder=holder, started_at=started)
                for t, title, holder, started in rows]
    return out


_TERMINAL_STATUSES = frozenset({'done', 'archived', 'cancelled'})
_NON_WAITING_STATUSES = frozenset({'running', 'done', 'archived', 'cancelled', 'blocked', 'triage', 'todo'})
_HOLD_REASON_ALIASES = {
    'llm_pool': 'llm_paced',
    'refusal_fallback': 'refusal_exhausted',
}
_HOLD_GOVERNORS = frozenset({
    'llm_pool', 'llm_paced', 'refusal_fallback', 'refusal_exhausted',
    'provider_walls', 'review_provider_wall',
    'spend_budget', 'no_progress', 'capsule', 'start_gate',
    'update_fence', 'disk_floor', 'worker_resources',
    'gateway_drain', 'core_update_drain',
})
_PARKED_GOVERNORS = frozenset({'scheduled_wait', 'dependency_wait'})


def _parse_runs_on(raw):
    """Parse a card's ``runs_on`` JSON string or list into a list of label strings (or None)."""
    if raw is None or raw == '':
        return None
    if isinstance(raw, (list, tuple, set)):
        return [str(x) for x in raw if x]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except ValueError:
            return [p.strip() for p in text.split(',') if p.strip()]
        if isinstance(parsed, list):
            return [str(x) for x in parsed if x]
    return None


def _normalize_hold(raw_hold):
    """Normalize a governor/hold record into ``('parked' | 'held' | None, reason)``.

    Slot/placement governors (``host_slots``, ``max_spawn``, ``board_share``, ``placement``)
    do NOT hold the card out of the waiting count (they mean the card is waiting for a slot
    or belongs on another machine).
    """
    if not raw_hold:
        return None, None
    if isinstance(raw_hold, str):
        code = raw_hold.strip()
        if not code:
            return None, None
        mapped = _HOLD_REASON_ALIASES.get(code, code)
        if code in _PARKED_GOVERNORS:
            return 'parked', mapped
        if code in _HOLD_GOVERNORS or mapped in _HOLD_GOVERNORS:
            return 'held', mapped
        return 'held', mapped
    if isinstance(raw_hold, dict):
        gov = str(raw_hold.get('governor') or raw_hold.get('hold_reason') or raw_hold.get('reason') or '').strip()
        if not gov:
            return None, None
        mapped = _HOLD_REASON_ALIASES.get(gov, gov)
        if gov in _PARKED_GOVERNORS:
            return 'parked', mapped
        if gov in _HOLD_GOVERNORS or mapped in _HOLD_GOVERNORS:
            return 'held', mapped
        return None, None
    return None, None


def _lease_is_live(holder, expires, now_ms):
    if not isinstance(holder, str) or not holder.strip():
        return False
    if now_ms is None or expires is None:
        return True
    try:
        return float(expires) > float(now_ms)
    except (TypeError, ValueError):
        return True


def _board_status_lookup(board_statuses, board, task_id):
    """Return ``(status, lease_holder, lease_expires)`` from an optional authoritative Board map."""
    if not board_statuses:
        return None, None, None
    raw = board_statuses.get((board, task_id))
    if raw is None:
        raw = board_statuses.get(task_id)
    if raw is None:
        return None, None, None
    if isinstance(raw, str):
        return raw, None, None
    if isinstance(raw, dict):
        return raw.get('status'), raw.get('lease_holder'), raw.get('lease_expires')
    return None, None, None


def _format_wake_wait(wake_row, now_ms):
    if not wake_row:
        return 'scheduled'
    kind = str(wake_row.get('kind') or '').strip()
    next_at = wake_row.get('next_check_at')
    suffix = ''
    if isinstance(next_at, (int, float)) and now_ms is not None:
        delta_s = int(round(next_at - (now_ms / 1000.0)))
        if delta_s > 0:
            mins = max(1, (delta_s + 30) // 60)
            suffix = f' in {mins}m' if delta_s >= 60 else f' in {delta_s}s'
    if kind:
        return f'{kind}{suffix}'
    return f'scheduled{suffix}'


def classify_queue(shadow_dir, profile_dispatchable, boards=None, *, now_ms=None, leases=None,
                   board_statuses=None, holds=None):
    """Classify synced replica cards into ``{waiting, parked, held}`` (or None when unknown).

    Only cards a worker could claim *now* go into ``waiting``:
    - authoritative Board status is ``ready`` (not ``running``/``done``/``scheduled``/etc.)
    - no live lease across synced replicas or passed ``leases`` (and no active local ``claim_lock``)
    - parents in ``task_links`` are satisfied
    - no governor hold (``llm_paced``, ``refusal_exhausted``, quota wall, etc.)

    Scheduled cards and dependency-blocked cards go into ``parked`` with ``label='parked'`` and
    their ``wait`` description. Paced/quota/refusal cards go into ``held`` with
    ``hold_reason``.
    """
    if profile_dispatchable is None:
        return None  # unknown is not zero (nor every ready card)
    paths = _replicas(shadow_dir, boards)
    leased_keys = set()
    leased_ids = set()
    for l in (leases or ()):
        tid = l.get('task') or l.get('id')
        if tid:
            leased_ids.add(tid)
            if l.get('board'):
                leased_keys.add((l['board'], tid))

    holds_map = holds or {}
    # Cross-replica reconciliation: collect any non-ready status or active lease seen in any synced replica
    # so a stale replica claiming 'ready' cannot override a fresher replica where the card is running/done.
    replica_non_ready = {}
    per_board_rows = []
    for path in paths:
        board = path.stem
        try:
            db = _ro_connect(path, timeout=1)
        except sqlite3.Error:
            return None  # an incomplete replica scan cannot establish a total
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'tasks' not in tables:
                continue
            columns = {r[1] for r in db.execute('PRAGMA table_info(tasks)')}
            if 'assignee' not in columns:
                continue  # legacy replica: no evidence of a dispatchable assignment
            opt_cols = ('title', 'runs_on', 'created_on', 'workspace_kind', 'tenant',
                        'lease_holder', 'lease_expires', 'claim_lock', 'claim_expires',
                        'block_kind', 'ready_since', 'admission_class', 'idempotency_key')
            optional = ', '.join(k if k in columns else f'NULL AS {k}' for k in opt_cols)
            db.row_factory = sqlite3.Row
            rows = db.execute(
                f"SELECT id, assignee, status, {optional} FROM tasks "
                "WHERE status IN ('ready', 'scheduled') ORDER BY id"
            ).fetchall()
            # Record active leases and non-ready terminal/running statuses seen in this replica.
            for r in db.execute(
                "SELECT id, status, "
                + ("lease_holder" if "lease_holder" in columns else "NULL AS lease_holder") + ", "
                + ("lease_expires" if "lease_expires" in columns else "NULL AS lease_expires")
                + " FROM tasks WHERE status != 'ready'"
                + (" OR (lease_holder IS NOT NULL AND TRIM(lease_holder) != '')" if "lease_holder" in columns else "")
            ).fetchall():
                tid = r['id']
                if _lease_is_live(r['lease_holder'], r['lease_expires'], now_ms):
                    leased_keys.add((board, tid))
                    leased_ids.add(tid)
                st = r['status']
                if st in _NON_WAITING_STATUSES:
                    replica_non_ready[tid] = st
            unmet_parents = {}
            if 'task_links' in tables:
                for lr in db.execute(
                    "SELECT l.child_id, l.parent_id FROM task_links l "
                    "JOIN tasks p ON p.id = l.parent_id "
                    "WHERE p.status NOT IN ('done', 'archived', 'cancelled')"
                ).fetchall():
                    unmet_parents.setdefault(lr['child_id'], []).append(lr['parent_id'])
            wake_by_task = {}
            if 'task_wake_checks' in tables:
                wcols = {r[1] for r in db.execute('PRAGMA table_info(task_wake_checks)')}
                if 'task_id' in wcols:
                    kcol = 'kind' if 'kind' in wcols else 'NULL AS kind'
                    ncol = 'next_check_at' if 'next_check_at' in wcols else 'NULL AS next_check_at'
                    for wr in db.execute(f"SELECT task_id, {kcol}, {ncol} FROM task_wake_checks").fetchall():
                        wake_by_task[wr['task_id']] = dict(wr)
        except sqlite3.Error:
            return None
        finally:
            db.close()
        per_board_rows.append((board, [dict(r) for r in rows], unmet_parents, wake_by_task))

    waiting, parked, held = [], [], []
    for board, rows, unmet_parents, wake_by_task in per_board_rows:
        for card in rows:
            if not (card['assignee'] and profile_dispatchable(card['assignee'])):
                continue
            tid = card['id']
            auth_status, auth_holder, auth_expires = _board_status_lookup(board_statuses, board, tid)
            effective_status = auth_status or card['status']

            # Reconcile authoritative Board status / cross-replica status.
            if effective_status in _NON_WAITING_STATUSES:
                continue
            if auth_status is None and card['status'] == 'ready' and tid in replica_non_ready:
                continue

            # Reconcile live leases and active claim locks.
            if (board, tid) in leased_keys or tid in leased_ids:
                continue
            if _lease_is_live(auth_holder, auth_expires, now_ms):
                continue
            if _lease_is_live(card.get('lease_holder'), card.get('lease_expires'), now_ms):
                continue
            if _lease_is_live(card.get('claim_lock'), card.get('claim_expires'), now_ms):
                continue

            base = dict(card, board=board, task=tid)

            # Scheduled cards are parked, never waiting for a worker slot.
            if effective_status == 'scheduled':
                parked.append(dict(base, status='scheduled', label='parked',
                                   wait=_format_wake_wait(wake_by_task.get(tid), now_ms)))
                continue

            # Ready cards with non-empty block_kind are not claimable.
            if card.get('block_kind'):
                held.append(dict(base, hold_reason=str(card['block_kind'])))
                continue

            # Ready cards whose parents are not yet satisfied are parked on dependencies.
            open_parents = unmet_parents.get(tid)
            if open_parents:
                parked.append(dict(base, label='parked', wait='dependency_wait', unmet_parents=open_parents))
                continue

            # Governor holds (llm_paced, refusal_exhausted, provider_walls, spend_budget, etc.).
            raw_hold = holds_map.get((board, tid))
            if raw_hold is None:
                raw_hold = holds_map.get(tid)
            # Recorded snapshots only describe the status observed at their tick.
            # A changed/unknown status is not evidence of a current hold.
            if isinstance(raw_hold, dict) and raw_hold.get('status') != effective_status:
                raw_hold = None
            bucket, reason = _normalize_hold(raw_hold)
            if bucket == 'parked':
                parked.append(dict(base, label='parked', wait=reason))
                continue
            if bucket == 'held':
                held.append(dict(base, hold_reason=reason))
                continue

            waiting.append(base)
    return dict(waiting=waiting, parked=parked, held=held)


def waiting_cards(shadow_dir, profile_dispatchable, boards=None, *, now_ms=None, leases=None,
                  board_statuses=None, holds=None):
    """Unleased, claimable ready cards assigned to profiles the gateway dispatcher can spawn.

    Retain placement fields for the core's eligibility predicate. Old replicas
    without an assignee cannot establish slot demand and are excluded. ``boards``
    limits the scan to synced boards (``_replicas``).
    """
    classified = classify_queue(
        shadow_dir, profile_dispatchable, boards=boards,
        now_ms=now_ms, leases=leases, board_statuses=board_statuses,
        holds=holds,
    )
    return None if classified is None else classified['waiting']


def _offered(card, name, entry):
    """Whether ``name`` would ever copy this unleased card (core ``kanban_worker_node`` pickup).

    Under ``explicit`` pickup another gateway's card is copied only when placement set ``runs_on``.
    Without this an idle worker shows the creator's whole default-placement queue as waiting for a
    slot there. Any other or unreported mode is left to ``eligible``: the registry field alone does
    not establish what such a machine takes.
    """
    if card.get('created_on') in (None, name):
        return True
    return entry.get('pickup') != 'explicit' or card.get('runs_on') is not None


def gateway_workers(registry, leases, now_ms, *, local_cap=None, registry_age_s=None, waiting=None,
                    parked=None, held=None, eligible=None):
    """One row per registered machine (and per unregistered lease holder).

    registry: ``{me, machines: {name: entry}}`` or None when the Board is unreachable.
    Slots are the registry's ``max_card_runs``; this gateway falls back to its own
    dispatcher cap. None means no fixed slot count is set. A registry older than
    REGISTRY_STALE_S keeps its slots and labels but says nothing about who is up.
    waiting: profile-filtered claimable ``waiting_cards()``; counted once in the header.
    parked: optional list of scheduled / dependency-parked cards (not waiting for a slot).
    held: optional list of governor held cards with ``hold_reason``.
    eligible: core ``kanban_worker_node.eligible`` (None means a card fits).
    A held machine is ``draining`` while the Board still sees it or it still holds a card, and
    ``stopped`` once it holds none and has been unseen for UNSEEN_MS.
    Per-row counts overlap for portable cards; a card the machine's pickup mode never copies
    (``_offered``) is ineligible there. Holds and liveness do not change
    placement fit: they are reported separately, as are slot/admission limits.
    """
    stale = registry is not None and registry_age_s is not None and registry_age_s > REGISTRY_STALE_S
    machines = dict((registry or {}).get('machines') or {})
    me = (registry or {}).get('me')
    by_holder = {}
    leased_keys, leased_ids = set(), set()
    for lease in leases:
        by_holder.setdefault(lease['holder'], []).append(lease)
        tid = lease.get('task') or lease.get('id')
        if tid:
            leased_ids.add(tid)
            if lease.get('board'):
                leased_keys.add((lease['board'], tid))

    # Defensive reconciliation: never count a live-leased, non-ready, scheduled, or held card as WAITING.
    parked_list = list(parked) if parked is not None else []
    held_list = list(held) if held is not None else []
    claimable = None
    if waiting is not None:
        claimable = []
        for card in waiting:
            tid = card.get('task') or card.get('id')
            board = card.get('board')
            if tid and ((board, tid) in leased_keys or tid in leased_ids):
                continue
            if _lease_is_live(card.get('lease_holder'), card.get('lease_expires'), now_ms):
                continue
            status = card.get('status')
            if status == 'scheduled':
                parked_list.append(dict(card, label='parked', wait=card.get('wait') or 'scheduled'))
                continue
            if status is not None and status != 'ready':
                continue
            if card.get('hold_reason'):
                held_list.append(dict(card))
                continue
            claimable.append(card)

    rows = []
    for name in sorted(set(machines) | set(by_holder)):
        entry = machines.get(name)
        running = by_holder.get(name, [])
        if entry is not None and entry.get('state') not in (None, 'active'):
            if not running:
                continue
        slots, slots_source = None, None
        if entry is not None and isinstance(entry.get('max_card_runs'), int):
            slots, slots_source = entry['max_card_runs'], 'registry'
        elif name == me and isinstance(local_cap, int):
            slots, slots_source = local_cap, 'local'
        seen = entry.get('last_seen') if entry else None
        if registry is None:
            state, reason = 'unknown', 'machine registry unreachable'
        elif stale:
            state, reason = 'unknown', f'Board not answering; registry read {int(registry_age_s / 60)} min ago'
        elif entry is None:
            state, reason = 'unknown', 'not in the machine registry'
        elif entry.get('hold'):
            # A held machine the Board no longer sees, holding no card, has finished draining: it is off
            # (shut down on purpose). "draining" for hours hid that the shutdown had completed.
            if isinstance(seen, (int, float)) and now_ms - seen > UNSEEN_MS and not running:
                state, reason = 'stopped', f'stopped: held, not seen for {int((now_ms - seen) / 60000)} min'
            else:
                state, reason = 'draining', 'draining'
        elif not isinstance(seen, (int, float)):
            state, reason = 'unknown', 'never seen by the Board'
        elif now_ms - seen > UNSEEN_MS:
            # Asleep or off is normal for a laptop; it is a problem only while it holds cards.
            state = 'lost' if running else 'asleep'
            reason = f'not seen for {int((now_ms - seen) / 60000)} min'
        else:
            state, reason = 'active', None
        held_machine = state in ('draining', 'stopped')
        labels = list(entry.get('labels') or []) if entry else []
        fit = None
        ineligible_pool_worker = 0
        ineligible_note = None
        if claimable is not None and eligible is not None and entry is not None:
            placement = dict(machines, **{name: dict(entry, hold=False)})
            fit = 0
            for w in claimable:
                if eligible(w, name, placement) is None and _offered(w, name, entry):
                    fit += 1
                else:
                    req = _parse_runs_on(w.get('runs_on')) or []
                    if 'pool:worker' in req and 'pool:worker' not in labels:
                        ineligible_pool_worker += 1
            if ineligible_pool_worker > 0:
                if name == 'hub' or 'machine:hub' in labels:
                    ineligible_note = 'pool:worker cards run on workers, not the hub'
                else:
                    ineligible_note = 'pool:worker cards run on workers'
        row = dict(
            name=name, me=name == me, state=state, reason=reason, last_seen=seen,
            host_type=entry.get('host_type') if entry else None,
            # Registry hold metadata (ms epoch like last_seen); only a current hold reports it.
            hold_reason=(entry.get('hold_reason') or None) if held_machine else None,
            hold_by=(entry.get('hold_by') or None) if held_machine else None,
            # The card/session the holder declared (Board hold_owner); hold_by is the authenticated principal.
            hold_owner=(entry.get('hold_owner') or None) if held_machine else None,
            hold_at=entry.get('hold_at') if held_machine and isinstance(entry.get('hold_at'), (int, float)) else None,
            labels=labels,
            pinned_only=bool(entry and entry.get('pinned_only')),
            slots=slots, slots_source=slots_source,
            waiting=fit, ineligible=None if fit is None else len(claimable) - fit,
            ineligible_pool_worker=ineligible_pool_worker if fit is not None else None,
            ineligible_note=ineligible_note,
            load=_load(entry.get('metrics'), now_ms) if entry else None,
            running=[dict(board=l['board'], task=l['task'], title=l['title'], started_at=l['started_at'])
                     for l in running])
        if entry:
            entry_meta = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
            for k in ('health_guard', 'claim_blocked_reason', 'claim_errors', 'ambiguous_claim_hold', 'claim_hold_reason'):
                v = entry.get(k) if entry.get(k) is not None else entry_meta.get(k)
                if v is not None:
                    row[k] = v
        rows.append(row)
    section = dict(state='unknown' if registry is None else ('stale' if stale else 'ready'), machines=rows,
                   waiting=None if claimable is None else len(claimable))
    if parked is not None or parked_list:
        section['parked'] = len(parked_list)
        section['parked_cards'] = parked_list
    if held is not None or held_list:
        section['held'] = len(held_list)
        section['held_cards'] = held_list
    return section


def machine_of(display_name):
    """Group key for a GitHub runner: its machine, with the per-slot suffix removed."""
    name = display_name or '?'
    m = _EPHEMERAL.match(name)
    if m:
        return m.group(1), True
    m = _NUMBERED.match(name)
    return (m.group(1) if m else name), False


def _slot(row, fresh):
    if not fresh or row.get('freshness') != 'fresh':
        return 'unknown'
    if row.get('registration') == 'online':
        return 'busy' if row.get('activity') == 'busy' else 'idle'
    return 'offline' if row.get('registration') == 'offline' else 'unknown'


def _last_observed(row, observed_at=None):
    """Display-only history; never a source of repair eligibility or fresh capacity."""
    if row.get('freshness') not in ('fresh', 'stale'):
        return None
    registration, activity = row.get('registration'), row.get('activity')
    state = ('offline' if registration == 'offline' else activity
             if registration == 'online' and activity in ('busy', 'idle') else None)
    return dict(state=state, observed_at=observed_at or row.get('observed_at')) if state else None


def host_load(snapshot, now_s):
    """Collector host probes -> ``{host_id: load}`` (CPU load and free disk; the probe has no RAM)."""
    out = {}
    for host_id, result in ((snapshot or {}).get('host_results') or {}).items():
        facts, at = result.get('facts') or {}, result.get('at')
        if not isinstance(at, (int, float)):
            continue
        load = {}
        if isinstance(facts.get('load'), list) and facts['load']:
            load['cpu_load1'] = round(float(facts['load'][0]), 2)
        if isinstance(facts.get('disk_free_bytes'), (int, float)):
            load['disk_free_gb'] = round(facts['disk_free_bytes'] / 1024 ** 3, 1)
        if load:
            out[host_id] = dict(load, at=int(at * 1000), stale=(now_s - at) * 1000 > METRICS_STALE_MS)
    return out


CATEGORIES = ('Macs', 'EC2 Linux', 'Metta', 'Ephemeral', 'Other')


def category(name, ephemeral, labels):
    """Panel group for a CI machine: Macs, EC2 Linux, Metta, Ephemeral (per-instance runners) or Other."""
    low = {l.lower() for l in labels}
    name = (name or '').lower()
    if ephemeral:
        return 'Ephemeral'
    if name.startswith('metta'):
        return 'Metta'
    if 'macos' in low or 'mac' in name.replace('-', ' ').split() or 'mac-' in name or name.endswith('-mac'):
        return 'Macs'
    if name.startswith(('ec2-', 'hermes-hub')) or 'linux' in low:
        return 'EC2 Linux'
    return 'Other'


def ci_identity(name, ephemeral, labels, group=None):
    """Stable CI dimensions; elastic registrations never represent fixed capacity."""
    low = (name or '').lower()
    os_name = 'mac' if group == 'Macs' or any(
        'macos' in label.lower() or 'mac' in label.lower().split('-') for label in labels
    ) else 'linux'
    provider = ('blacksmith' if low.startswith('blacksmith') else
                'namespace' if low.startswith('nsc-') else 'hub-ci' if ephemeral else None)
    size = None
    if provider == 'blacksmith':
        match = re.search(r'(\d+)\s*vcpu', low)
        size = f'{match.group(1)} vCPU' if match else None
    elif provider == 'namespace':
        size = labels[0] if labels else None
    return dict(os=os_name, provider=provider, size=size)


# An elastic (Blacksmith/Namespace/per-instance) runner is one-shot: if no enumeration has confirmed it for
# this long it is gone. Its scope may simply never complete (shared GitHub request cap), so absence is never
# recorded as ``missing``; without this the last 'online' snapshot would count as a live runner forever.
ELASTIC_AGE_OUT_S = 6 * 3600


def _epoch(iso_s):
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(iso_s).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return None


def _aged_out(row, observed_at, now):
    """A non-fresh elastic runner last confirmed longer ago than ELASTIC_AGE_OUT_S (never-dated rows stay as unobserved)."""
    if row.get('freshness') == 'fresh':
        return False
    name = row.get('display_name')
    ephemeral = machine_of(name)[1]
    if not ephemeral and ci_identity(name, False, list(row.get('labels') or []))['provider'] is None:
        return False  # a fixed machine stays visible, as unobserved
    at = _epoch(observed_at)
    return at is not None and now - at > ELASTIC_AGE_OUT_S


def ci_workers(inventory, loads=None, now=None):
    """Group the collector inventory into machines; one GitHub runner = one slot.

    Deregistered (``missing``) runners are history, not slots: only their count is kept. Elastic runners
    not confirmed for ELASTIC_AGE_OUT_S are likewise dropped (counted in ``aged_out``).
    """
    now = _time.time() if now is None else now
    meta, data = inventory['meta'], inventory['data']
    fresh = meta.get('freshness') == 'fresh'
    # Service.inventory keeps per-runner source times in provenance. The top-level
    # observation time is a collector tick, not when every GitHub scope was read.
    observations = {p['source_id']: p.get('observed_at') for p in meta.get('provenance', [])}
    groups, hidden, aged_out = {}, 0, 0
    for row in data.get('runners') or []:
        if row.get('registration') == 'missing':
            hidden += 1
            continue
        if _aged_out(row, observations.get(row.get('id')) or row.get('observed_at'), now):
            aged_out += 1
            continue
        key, ephemeral = machine_of(row.get('display_name'))
        g = groups.setdefault(key, dict(name=key, ephemeral=ephemeral, slots=[], warnings=[], load=None))
        if g['load'] is None and row.get('host_id') in (loads or {}):
            g['load'] = loads[row['host_id']]
        g['slots'].append(dict(id=row.get('id'), runner=row.get('display_name'),
                               state=_slot(row, fresh), labels=list(row.get('labels') or []),
                               last_observed=_last_observed(row, observations.get(row.get('id'))),
                               warning=row.get('readiness') == 'fail' and row.get('registration') == 'online'))
        if row.get('readiness') == 'fail' and row.get('registration') == 'online':
            failed = (row.get('readiness_evidence') or {}).get('failed') or []
            g['warnings'].append(f"{row.get('display_name')}: "
                                 + (', '.join(f'{c} failed' for c in failed) if failed else 'a check failed'))
    for g in groups.values():
        labels = list(dict.fromkeys(l for s in g['slots'] for l in s['labels']))
        g['category'] = category(g['name'], g['ephemeral'], labels)
        g.update(ci_identity(g['name'], g['ephemeral'], labels, g['category']))
        g['slots'].sort(key=lambda s: s['runner'] or '')
        common = set.intersection(*(set(s['labels']) for s in g['slots']))
        g['labels'] = sorted(l for l in common if l.lower() not in _PLATFORM and not _SLOT_LABEL.match(l))
    return dict(state='ready' if fresh else 'stale', observed_at=meta.get('observed_at'),
                machines=sorted(groups.values(), key=lambda g: (g['ephemeral'], g['name'])),
                hidden_deregistered=hidden, aged_out=aged_out)
