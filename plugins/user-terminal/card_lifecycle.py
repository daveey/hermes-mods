"""Exact-scope CP card observations; snapshots never confer execution authority.

No SQLite fallback, fabricated run ordering, retrospective enrollment or lease
renewal. Immutable origin is separate from exact-CAS transferable current lease.
"""
from dataclasses import asdict
from datetime import datetime
import os
from pathlib import Path


def _scope(owner, home):
    from persistence_assembly import profile_scope, store_location
    scope = profile_scope(home=Path(home).resolve())
    target = scope.profile_dir
    if target.name == 'state.db' or target.is_file() or store_location(scope) is not None:
        raise PermissionError('CP card lifecycle unavailable: profile is not CP-backed')
    if owner.get('profile_home') != str(scope.profile_dir) or owner.get('profile_name') != scope.name:
        raise PermissionError('CP card lifecycle unavailable: exact profile home/name missing or changed')
    for key in ('store_id', 'session_id', 'task_id', 'run_id'):
        if not isinstance(owner.get(key), str) or not owner[key]:
            raise PermissionError('CP card lifecycle unavailable: missing exact ' + key)
    return scope


def _snapshot(store, scope, owner):
    caps = store.completions.capabilities()
    if not caps.coherent_card_snapshot_v1 or not caps.store_id or caps.store_id != owner['store_id']:
        raise PermissionError('CP card lifecycle unavailable: coherent snapshot capability/store mismatch')
    snap = store.completions.card_snapshot(store_id=owner['store_id'],
        session_id=owner['session_id'], card_id=owner['task_id'])
    if (snap.store_id != owner['store_id'] or snap.session_id != owner['session_id']
            or snap.profile_name != scope.name or snap.card_id != owner['task_id']
            or snap.runs_complete is not True or snap.events_complete is not True):
        raise PermissionError('CP card lifecycle unavailable: foreign or incomplete snapshot')
    origins = [r for r in snap.runs if r.get('id') == owner['run_id']]
    if len(origins) != 1 or origins[0].get('session_id') != owner['session_id']:
        raise PermissionError('CP card lifecycle unavailable: exact originating run/session missing')
    return snap


def capture(owner, home):
    from persistence_assembly import open_persistence_reader
    scope = _scope(owner, home)
    with open_persistence_reader(scope.profile_dir) as store:
        return _snapshot(store, scope, owner)


def prepare(owner, home):
    """Bind a new file job to current capability identity and one initial cut."""
    from persistence_assembly import open_persistence_reader, profile_scope, store_location
    scope = profile_scope(home=Path(home).resolve())
    target = scope.profile_dir
    if target.name == 'state.db' or target.is_file() or store_location(scope) is not None:
        raise PermissionError('CP card lifecycle unavailable: profile is not CP-backed')
    with open_persistence_reader(scope.profile_dir) as store:
        caps = store.completions.capabilities()
        if not caps.coherent_card_snapshot_v1 or not caps.current_run_attachment_v1 or not caps.store_id:
            raise PermissionError('CP card lifecycle unavailable: deployed capabilities unavailable')
        if owner.get('store_id') and owner['store_id'] != caps.store_id:
            raise PermissionError('CP card lifecycle unavailable: original store identity changed')
        if (owner.get('profile_home') not in (None, str(scope.profile_dir))
                or owner.get('profile_name') not in (None, scope.name)):
            raise PermissionError('CP card lifecycle unavailable: original profile identity changed')
        bound = {**owner, 'board_backend': 'cp', 'store_id': caps.store_id,
                 'profile_home': str(scope.profile_dir), 'profile_name': scope.name}
        _scope(bound, home)
        snap = _snapshot(store, scope, bound)
    return {**bound, 'event_cursor': max((e['id'] for e in snap.events), default=0)}


def _stamp(value):
    if not isinstance(value, str):
        raise ValueError('CP lifecycle timestamp missing or malformed')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('CP lifecycle timestamp has no timezone')
    return parsed.timestamp()


def reason(snap, owner, created, attachment, grace_minutes, now):
    """Pure lifetime policy on one complete observation, never a run credential."""
    task = owner['task_id']
    if snap.card['status'] in ('done', 'completed', 'archived', 'cancelled'):
        return f"card {task} is {snap.card['status']}"
    att = attachment or {}
    mine = att.get('run_id') or owner['run_id']
    ordered = sorted(snap.runs, key=lambda r: (_stamp(r['started_at']), r['id']))
    indices = [i for i, r in enumerate(ordered) if r['id'] == mine]
    if len(indices) != 1:
        raise PermissionError('CP card lifecycle unavailable: acknowledged run absent from complete history')
    pending = []
    cursor = att.get('event_cursor', owner.get('event_cursor'))
    if type(cursor) is not int:
        raise PermissionError('CP card lifecycle unavailable: exact event cursor missing')
    for e in snap.events:
        if e['id'] > cursor and e['kind'] in ('card.human_unblock', 'card.unblocked_dependency'):
            pending.append((_stamp(e['created_at']), f'card {task} was unblocked'))
    for run in ordered[indices[0] + 1:]:
        outcome = run.get('outcome')
        if run.get('ended_at') is not None and outcome in ('completed', 'blocked', 'scheduled', 'review_requested'):
            return f"card {task}'s later run {run['id']} ended ({outcome}) without re-attaching to this request"
        pending.append((_stamp(run['started_at']), f"card {task} moved on to a newer run ({run['id']})"))
    if pending:
        start, why = min(pending)
        if now - start >= grace_minutes * 60:
            return f'{why} {max(0.0, (now-start)/60):.0f} min ago and no run re-attached to this request within the {grace_minutes:g} min grace'
    return None


def attach(owner, home, job_id, caller, *, created, previous, grace_minutes, now,
           pending_intent=None, save_intent=None):
    """Authenticate actual current lease; never persist/repr its secret token."""
    from hermes_cli.plugin_session import in_delegated_child
    from persistence.authority.completions import CurrentRunCredential
    from persistence_assembly import open_persistence
    if in_delegated_child(include_subprocesses=True):
        raise PermissionError('delegated child cannot attach terminal authority')
    scope = _scope(owner, home)
    if caller.get('task_id') != owner['task_id'] or caller.get('session_id') != owner['session_id']:
        raise PermissionError('caller is not the exact owning card/session')
    run = os.environ.get('HERMES_CONTROL_PLANE_RUN_ID', '')
    token = os.environ.get('HERMES_CONTROL_PLANE_LEASE_TOKEN', '')
    if not run or not token or caller.get('run_id') != run:
        raise PermissionError('authenticated current-run credentials missing')
    with open_persistence(scope) as store:
        snap = _snapshot(store, scope, owner)
        caps = store.completions.capabilities()
        if not caps.current_run_attachment_v1 or not caps.current_run_transfer_v1:
            raise PermissionError('CP card lifecycle unavailable: current-run attachment/transfer unsupported')
        identity = dict(store_id=owner['store_id'], session_id=owner['session_id'],
                        card_id=owner['task_id'], job_id=job_id)
        prior = store.completions.current_run_attachment(**identity)
        # The intent is observation custody, not a credential. It may recover a
        # committed transfer's original event cut only after authoritative lease
        # readback matches its exact target public witness and immutable origin.
        policy_previous = previous
        if prior is not None and pending_intent:
            target = pending_intent.get('target')
            if (target == asdict(prior.current)
                    and pending_intent.get('origin') == asdict(prior.origin)
                    and type(pending_intent.get('event_cursor')) is int):
                policy_previous = {**target, 'event_cursor': pending_intent['event_cursor']}
        why = reason(snap, owner, created, policy_previous, grace_minutes, now)
        if why:
            raise PermissionError(why)
        rows = [r for r in snap.runs if r['id'] == run]
        if len(rows) != 1 or not rows[0].get('worker_id'):
            raise PermissionError('current run absent from complete history')
        # Worker ID is not authority; authenticated server checks it against both
        # live card and run. No need to invent another environment spelling.
        credential = CurrentRunCredential(run, rows[0]['worker_id'], token)
        target = dict(**identity, profile_name=scope.name, run_id=run,
                      worker_id=rows[0]['worker_id'], card_version=snap.revision)
        if save_intent is None:
            raise PermissionError('durable attachment observation intent unavailable')
        # Persist only public observations; no token/hash is ever sent to disk.
        origin = asdict(prior.origin) if prior is not None else target
        save_intent({'target': target, 'origin': origin,
                     'event_cursor': max((e['id'] for e in snap.events), default=0)})
        if prior is None:
            # Only qualified explicit null permits first admission. A missing
            # route or failed observation propagates; never retry with a new ID.
            if run != owner['run_id']:
                raise PermissionError('initial originating-run attachment missing')
            admitted = store.completions.attach_current_run(**identity,
                credential=credential, expected_card_version=snap.revision)
            result = store.completions.current_run_attachment(**identity)
            if result is None or result.origin != admitted or result.current != admitted:
                raise PermissionError('initial attachment readback mismatch')
        else:
            if (prior.origin.run_id != owner['run_id']
                    or any(getattr(prior.origin, k) != v for k, v in identity.items())
                    or prior.origin.profile_name != scope.name):
                raise PermissionError('immutable originating attachment mismatch')
            result = store.completions.transfer_current_run(**identity,
                credential=credential, expected_card_version=snap.revision,
                expected_attachment=prior)
            if result.origin != prior.origin:
                raise PermissionError('immutable originating attachment changed')
            if store.completions.current_run_attachment(**identity) != result:
                raise PermissionError('current-run lease readback mismatch')
        current = result.current
        expected = dict(**identity, profile_name=scope.name,
                        run_id=run, worker_id=rows[0]['worker_id'])
        if any(getattr(current, k) != v for k, v in expected.items()):
            raise PermissionError('current-run attachment readback mismatch')
        # Same-lease replay intentionally retains its original admission revision;
        # actual fresh card revision is only the independent mutation CAS fence.
        expected = asdict(current)
    return {**expected, 'task_id': owner['task_id'],
            'lease': asdict(result),
            'event_cursor': max((e['id'] for e in snap.events), default=0), 'attached_at': now}
