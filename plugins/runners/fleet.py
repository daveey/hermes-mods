"""Fleet view: machines with a fixed number of slots and what fills them.

Gateway workers come from the Board machine registry plus live Board leases in
the local sync-shadow replicas; CI workers come from the collector inventory,
grouped into machines by runner name. Pure functions; callers do the I/O.
"""
import os
import re
import sqlite3
import json
import time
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


def _ro_connect(path, timeout=5):
    """Read-only open of a live WAL db. mode=ro fails (Apple SQLite) once writers deleted -wal/-shm, so fall back
    to mode=rw + PRAGMA query_only: same data, never writes, and mode=rw never creates a missing db."""
    uri = Path(path).resolve().as_posix()
    con = None
    try:
        con = sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=timeout)
        con.execute("select 1 from sqlite_master limit 1")
        return con
    except sqlite3.OperationalError:
        if con is not None:
            con.close()
        con = sqlite3.connect(f"file:{uri}?mode=rw", uri=True, timeout=timeout)
        con.execute("PRAGMA query_only=ON")
        return con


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
        if limit <= 0 or not path.is_file():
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


def with_worker_events(section, ledger_path, now_s):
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
    return dict(section, machines=[*machines, *launching],
                events=events, events_since=since, launch_ready_s=typical)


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


def _payload(raw):
    try:
        value = json.loads(raw or '{}')
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


# Placement and slot-cap skips are not task holds. Everything else is conservative:
# an observed refusal must not be advertised as demand for an otherwise free slot.
_PLACEMENT_SKIPS = {('skipped_ineligible', 'labels_mismatch'), ('claim_deferred', 'capacity'),
                    ('claim_deferred', 'lease_held')}
_EPISODE_ENDS = {'claimed', 'continued', 'scheduled', 'reassigned', 'reopened',
                'hold_released', 'unblocked', 'condition_met', 'completed', 'model_override_set',
                # Core kanban_ready_events: also bound skip evidence on genuine ready re-entry.
                'created', 'promoted', 'promoted_manual', 'triage_swept', 'containment_released',
                'review_reopened', 'changes_requested', 'reclaimed', 'continuation_woken',
                'wake_probe_stale', 'wake_check_stale', 'wake_check_flapping', 'owner_restart_lost',
                'wake_check_broken', 'wake_check_lost', 'ci_run_unstartable',
                'wake_check_dead_ancestry', 'external_ref_broken', 'external_service_down',
                'supervisor_request_wake', 'spawned'}


def _queue_state(db, card, tables, now_ms):
    if card['status'] == 'scheduled':
        event = db.execute("SELECT payload FROM task_events WHERE task_id=? AND kind IN "
                           "('scheduled','continued') ORDER BY created_at DESC,id DESC LIMIT 1",
                           (card['id'],)).fetchone() if 'task_events' in tables else None
        payload = _payload(event[0]) if event else {}
        wait = payload.get('awaiting')
        reason = (wait.get('why') or wait.get('ref')) if isinstance(wait, dict) else None
        return 'parked', str(reason or payload.get('reason') or payload.get('checkpoint') or 'scheduled wait')[:500]
    if 'task_links' in tables and db.execute(
            "SELECT 1 FROM task_links l LEFT JOIN tasks p ON p.id=l.parent_id "
            "WHERE l.child_id=? AND (p.id IS NULL OR p.status NOT IN ('done','archived')) LIMIT 1",
            (card['id'],)).fetchone():
        return 'held', 'parents_incomplete'
    if 'task_events' in tables:
        # Guard continuity is independent of advisory skip expiry. Match core's
        # _current_guard_hold(include_replies=False): any non-advisory event clears it.
        guard = db.execute("SELECT kind,payload FROM task_events WHERE task_id=? AND kind NOT IN "
                           "('commented','dispatch_skipped','parent_held','hold_creator_notified') "
                           "ORDER BY created_at DESC,id DESC LIMIT 1", (card['id'],)).fetchone()
        if guard and guard[0] == 'respawn_guarded':
            payload = _payload(guard[1])
            return 'held', str(payload.get('reason') or 'respawn_guarded')
        # Read current episode only; later clears/claims retire old pacing/refusal evidence.
        events = db.execute("SELECT kind,payload FROM task_events WHERE task_id=? "
                            "ORDER BY created_at DESC,id DESC", (card['id'],))
        seen = set()
        for kind, raw in events:
            if kind in _EPISODE_ENDS or kind == 'respawn_guarded':
                break
            if kind != 'dispatch_skipped':
                continue
            payload = _payload(raw)
            reason = str(payload.get('reason') or kind)
            detail = payload.get('detail')
            if (reason, str(detail)) in _PLACEMENT_SKIPS:
                continue  # hub placement/capacity cannot retire a worker's admission hold
            if reason in seen:
                continue
            seen.add(reason)
            until = payload.get('until')
            if isinstance(until, (int, float)) and until <= now_ms / 1000:
                continue
            return 'held', reason + (f': {detail}' if detail else '')
    return 'waiting', None


def waiting_cards(shadow_dir, profile_dispatchable, boards=None, *, now_ms=None, require_fresh=False):
    """Board replica queue: waiting, parked and held, never the mutable origin copy.

    Eligibility here is observational, not a promise of admission. A single read
    transaction binds status/lease, parents and current-episode hold evidence.
    """
    out = []
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    if profile_dispatchable is None:
        return None
    paths = _replicas(shadow_dir, boards)
    if require_fresh and (boards is None or {p.stem for p in paths} != set(boards)):
        return None
    for path in paths:
        try:
            db = _ro_connect(path, timeout=1)
        except sqlite3.Error:
            return None
        try:
            db.execute('BEGIN')
            columns = {r[1] for r in db.execute('PRAGMA table_info(tasks)')}
            if 'assignee' not in columns:
                if require_fresh:
                    return None
                continue
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if require_fresh:
                if not {'task_links', 'task_events'}.issubset(tables):
                    return None  # absent dependency/hold evidence is not eligibility
                stamp = db.execute('SELECT pulled_at FROM kanban_sync_state LIMIT 1').fetchone()
                if not stamp or type(stamp[0]) not in (int, float) or not 0 <= now_ms / 1000 - stamp[0] <= REGISTRY_STALE_S:
                    return None  # no recent head observation: never promote stale ready rows to slot demand
            optional = ', '.join(k if k in columns else f'NULL AS {k}'
                                 for k in ('runs_on', 'created_on', 'workspace_kind', 'title'))
            db.row_factory = sqlite3.Row
            # A non-null holder without an expiry is unknown, never free demand.
            lease = '(lease_holder IS NULL OR lease_expires <= ?)' if 'lease_expires' in columns else 'lease_holder IS NULL'
            rows = db.execute(f"SELECT id, assignee, status, {optional} FROM tasks "
                              f"WHERE status IN ('ready','scheduled') AND {lease} ORDER BY id",
                              (now_ms,) if 'lease_expires' in columns else ()).fetchall()
            for row in rows:
                card = dict(row)
                if card['assignee'] and profile_dispatchable(card['assignee']):
                    state, reason = _queue_state(db, card, tables, now_ms)
                    out.append(dict(card, board=path.stem, task=card['id'], queue_state=state, reason=reason))
        except sqlite3.Error:
            return None  # incomplete scan is unknown, never zero
        finally:
            db.close()
    return out


def _labels(card):
    raw = card.get('runs_on')
    try:
        raw = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return raw if isinstance(raw, list) else []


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
                    eligible=None):
    """One row per registered machine (and per unregistered lease holder).

    registry: ``{me, machines: {name: entry}}`` or None when the Board is unreachable.
    Slots are the registry's ``max_card_runs``; this gateway falls back to its own
    dispatcher cap. None means no fixed slot count is set. A registry older than
    REGISTRY_STALE_S keeps its slots and labels but says nothing about who is up.
    waiting: profile-filtered ``waiting_cards()``; counted once in the header.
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
    for lease in leases:
        by_holder.setdefault(lease['holder'], []).append(lease)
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
        held = state in ('draining', 'stopped')
        fit, parked, holds, pool_worker, ineligible, details = None, None, None, None, None, []
        ready = [w for w in waiting or [] if w.get('queue_state', 'waiting') == 'waiting']
        if waiting is not None and eligible is not None and entry is not None:
            placement = dict(machines, **{name: dict(entry, hold=False)})
            matches = lambda w: eligible(w, name, placement) is None and _offered(w, name, entry)
            ineligible = sum(not matches(w) for w in ready)
            fitting = [w for w in waiting if matches(w)]
            fit = sum(w.get('queue_state', 'waiting') == 'waiting' for w in fitting)
            parked = sum(w.get('queue_state') == 'parked' for w in fitting)
            holds = sum(w.get('queue_state') == 'held' for w in fitting)
            details = [dict(board=w['board'], task=w['task'], state=w['queue_state'], reason=w['reason'])
                       for w in fitting if w.get('queue_state') in ('parked', 'held')]
            pool_worker = sum('pool:worker' in _labels(w) for w in ready if not matches(w))
            if state != 'active':
                details += [dict(board=w['board'], task=w['task'], state='held',
                                 reason=entry.get('hold_reason') or reason or f'machine_{state}')
                            for w in fitting if w.get('queue_state', 'waiting') == 'waiting'
                            and 'board' in w and 'task' in w]
                holds += fit
                fit = 0
        rows.append(dict(
            name=name, me=name == me, state=state, reason=reason, last_seen=seen,
            # Registry hold metadata (ms epoch like last_seen); only a current hold reports it.
            hold_reason=(entry.get('hold_reason') or None) if held else None,
            hold_by=(entry.get('hold_by') or None) if held else None,
            # The card/session the holder declared (Board hold_owner); hold_by is the authenticated principal.
            hold_owner=(entry.get('hold_owner') or None) if held else None,
            hold_at=entry.get('hold_at') if held and isinstance(entry.get('hold_at'), (int, float)) else None,
            labels=list(entry.get('labels') or []) if entry else [],
            pinned_only=bool(entry and entry.get('pinned_only')),
            slots=slots, slots_source=slots_source,
            waiting=fit, ineligible=ineligible,
            parked=parked, held=holds, queue_details=details, pool_worker=pool_worker,
            load=_load(entry.get('metrics'), now_ms) if entry else None,
            running=[dict(board=l['board'], task=l['task'], title=l['title'], started_at=l['started_at'])
                     for l in running]))
    demand = None
    if waiting is not None and eligible is not None and registry is not None and not stale:
        demand = sum(any(m['state'] == 'active' and eligible(w, m['name'], machines) is None
                         and _offered(w, m['name'], machines[m['name']])
                         for m in rows if m['name'] in machines)
                     for w in waiting if w.get('queue_state', 'waiting') == 'waiting')
    return dict(state='unknown' if registry is None else ('stale' if stale else 'ready'), machines=rows,
                waiting=demand,
                parked=None if waiting is None else sum(w.get('queue_state') == 'parked' for w in waiting),
                held=None if waiting is None else sum(w.get('queue_state') == 'held' for w in waiting))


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


def ci_workers(inventory, loads=None):
    """Group the collector inventory into machines; one GitHub runner = one slot.

    Deregistered (``missing``) runners are history, not slots: only their count is kept.
    """
    meta, data = inventory['meta'], inventory['data']
    fresh = meta.get('freshness') == 'fresh'
    # Service.inventory keeps per-runner source times in provenance. The top-level
    # observation time is a collector tick, not when every GitHub scope was read.
    observations = {p['source_id']: p.get('observed_at') for p in meta.get('provenance', [])}
    groups, hidden = {}, 0
    for row in data.get('runners') or []:
        if row.get('registration') == 'missing':
            hidden += 1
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
                hidden_deregistered=hidden)
