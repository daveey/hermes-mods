"""Final terminal results enter the owning gateway's existing durable FIFO.

The job directory is a producer outbox; the authority's admission receipt is the
exactly-once boundary. Never synthesize viewer input or execute from a watchdog.

Routing (``resolve``): the job records only the owning session id. Its logical
owner (compression root) is resolved to the route that conversation is on now:

* LOCAL gateway chats (Desktop/CLI/GUI over the gateway) and messaging
  conversations a chat moved past (detached) ride ``local_automation_v1`` on the
  live session's own source, restoring a cold local receipt first.
* Native messaging routes borrow the connector provenance of the route's last
  committed human turn (as core's route wakes and process completions do),
  re-checked against today's adapter, profile and authorization.
* Previously adopted legacy CLI/TUI history uses the same local receipt, even
  with no connected viewer. Unrouted inline history requires the CP-only public
  completion capability and an already-registered real inline consumer. This
  plugin never registers a viewer, adopts a session, mints an epoch or executes
  its turn. Unsupported backends and missing owners explicitly refuse.
  Routed sessions retain gateway authority; moved routes stay pending.

Retries are classified. ``Unavailable`` (process-local or transient) and
``Blocked`` (route/support) both leave the outbox pending; a job-specific failure
records a per-job backoff in ``completion-pending.json`` and each distinct reason
is logged once per job.
"""
import asyncio
import concurrent.futures
import fcntl
import json
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace

log = logging.getLogger('user_terminal.completion')

PENDING = 'completion-pending.json'
BACKOFF_BASE_S = 15.0
BACKOFF_CAP_S = {'transient': 120.0, 'blocked': 600.0}
# Store refusals that clear by themselves (drain, restart, writer contention).
TRANSIENT_REASONS = frozenset({'runtime_draining', 'stale_epoch', 'stale_generation', 'storage_unavailable',
                               'queue_full', 'revision_conflict', 'admission_started', 'unknown_execution'})


class Unavailable(RuntimeError):
    """Not admitted now; the reconciler retries. ``kind``: transient | blocked."""
    kind = 'transient'

    def __init__(self, reason, detail=''):
        super().__init__(f'{reason}: {detail}' if detail else reason)
        self.reason, self.detail = reason, detail


class Blocked(Unavailable):
    """The route cannot take the notice as things stand (unsupported surface, moved route,
    unauthorized sender, disconnected adapter). Pending, logged once, slower retry."""
    kind = 'blocked'


def runtime(home):
    from hermes_cli import plugins
    from gateway.session_authorities import authority_for_home
    published = plugins._published_gateway_message_injector
    if published is None:
        raise Unavailable('gateway owner unavailable')
    runner = published[0]
    authority = authority_for_home(runner, home)
    if authority is None:
        raise Unavailable('profile owner unavailable')
    if Path(authority.persistence.scope.profile_dir).resolve() != Path(home).resolve():
        raise Blocked('foreign_profile', 'gateway authority serves another profile store')
    return runner, authority


def save(path, value):
    tmp = path.with_suffix('.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _read_json(path):
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def classify(exc):
    """The retry class of a failed attempt, as an ``Unavailable``."""
    if isinstance(exc, Unavailable):
        return exc
    try:
        from persistence import AuthorityRefusal as RuntimeStoreError
    except ImportError:
        RuntimeStoreError = ()  # type: ignore[assignment]
    if RuntimeStoreError and isinstance(exc, RuntimeStoreError):
        detail = ' '.join(x for x in (exc.field, exc.detail) if x)
        return (Unavailable if exc.reason in TRANSIENT_REASONS else Blocked)('store_' + exc.reason, detail)
    try:
        from persistence import CapabilityUnsupported, TransientStoreError
    except ImportError:
        CapabilityUnsupported = TransientStoreError = ()
    if TransientStoreError and isinstance(exc, TransientStoreError):
        return Unavailable('storage_unavailable', str(exc)[:200])
    if CapabilityUnsupported and isinstance(exc, CapabilityUnsupported):
        return Blocked('capability_unsupported', str(exc)[:200])
    if isinstance(exc, (TimeoutError, concurrent.futures.TimeoutError)):
        return Unavailable('admission_timeout', 'the gateway loop did not answer in time')
    if isinstance(exc, (concurrent.futures.CancelledError, asyncio.CancelledError)):
        return Unavailable('admission_cancelled', 'the gateway loop cancelled the attempt')
    import sqlite3
    if isinstance(exc, sqlite3.OperationalError):
        return Unavailable('sqlite_busy', str(exc)[:200])
    return Blocked('unexpected_' + type(exc).__name__, str(exc)[:200])


def _defer(job, err, cause=None):
    """Record a failed attempt and its backoff; log each distinct reason once per job."""
    path = job / PENDING
    prior = _read_json(path) or {}
    now = time.time()
    attempts = int(prior.get('attempts') or 0) + 1
    delay = min(BACKOFF_CAP_S[err.kind], BACKOFF_BASE_S * 2 ** min(attempts - 1, 10))
    logged = list(prior.get('logged') or [])
    key = f'{err.kind}:{err.reason}'
    if key not in logged:
        logged.append(key)
        if cause is not None and cause is not err and err.reason.startswith('unexpected_'):
            log.warning('user_terminal: completion %s pending (%s)', job.name, err, exc_info=cause)
        elif err.kind == 'blocked':
            log.warning('user_terminal: completion %s pending (%s); retrying with backoff', job.name, err)
        else:
            log.info('user_terminal: completion %s pending (%s); retrying', job.name, err)
    save(path, {'kind': err.kind, 'reason': err.reason, 'detail': err.detail, 'attempts': attempts,
                'first_at': prior.get('first_at') or now, 'last_at': now, 'next_at': now + delay,
                'logged': logged})


def _admitted_row(db, owner, identity):
    """This producer's admission on *owner*, whichever route principal admitted it (a route
    that moved after admission must not hide it and cause a second one)."""
    for row in db.admissions.list(session_id=owner, pending_only=False):
        if row.request_id == identity and row.principal_id.startswith('automation:'):
            return row
    return None


def _has_local_receipt(db, sid):
    try:
        from persistence import AuthorityRefusal as RuntimeStoreError
    except ImportError:
        return False
    try:
        db.bindings.receipt(sid)
    except RuntimeStoreError:
        return False
    return True


def _recorded_route(db, sid):
    """The gateway route recorded on the conversation's transcript tip (or its root)."""
    tip = db.lineage.tip(sid) or sid
    for candidate in dict.fromkeys((tip, sid)):
        row = db.sessions.get(candidate)
        if row is not None and row.session_key:
            return row.session_key
    return None


def _live_local(authority, sid):
    from gateway.session_local_recovery import restore_local_session
    live = authority.sessions.get(sid)
    if live is None:
        restore_local_session(authority, sid)
        live = authority.sessions[sid]
    return live


def resolve(runner, authority, sid):
    """Where the logical conversation *sid* takes a producer turn now. Runs on the gateway loop
    (a cold local restore publishes into the authority's live map)."""
    from gateway.config import Platform
    from gateway.session_detached import detached_route_of, route_entry
    db = authority.persistence
    live = authority.sessions.get(sid)
    if live is None and _has_local_receipt(db, sid):
        live = _live_local(authority, sid)
    route = live.route if live is not None and live.route else _recorded_route(db, sid)
    if not route:
        raise Blocked('producer_ingress_unavailable', 'current core has no atomic unadopted inline producer ingress')
    entry = route_entry(authority, route)
    if entry is None or entry.origin is None:
        raise Blocked('route_not_found', route)
    if entry.suspended:
        raise Blocked('route_suspended', route)
    if authority.logical_owner(entry.session_id) != sid:
        # /new, /resume or a handoff moved the route on; the closed conversation fails closed,
        # as core's own pinned completions do.
        raise Blocked('route_moved', 'the route now names another conversation')
    if live is not None and detached_route_of(live.source):
        return SimpleNamespace(kind='local', owner=sid, route=route, entry=entry, live=live)
    if entry.origin.platform == Platform.LOCAL:
        owner = entry.origin.chat_id  # the local receipt the FIFO is keyed by (kept across /new)
        live = _live_local(authority, owner)
        if live.route != route:
            raise Blocked('route_moved', 'the local session is on another route')
        return SimpleNamespace(kind='local', owner=owner, route=route, entry=entry, live=live)
    if entry.origin.platform == Platform.API_SERVER:
        raise Blocked('unsupported_surface', 'api_server sessions take no producer admissions')
    return SimpleNamespace(kind='native', owner=sid, route=route, entry=entry, live=live)


def _owned_profile(runner, route, home):
    """Under multiplexing a messaging route belongs to the profile its key names; it must be
    the job's own (the plugin-injection boundary)."""
    if getattr(getattr(runner, 'config', None), 'multiplex_profiles', False) is not True:
        return True
    try:
        from hermes_state_keys import profile_from_session_key
    except ImportError:
        from session_keys import profile_from_session_key
    served = runner._served_profile_for_home(home)
    return served is not None and profile_from_session_key(route) == served


async def _admit_local(runner, authority, target, payload, home):
    from gateway.platforms.event import MessageEvent, MessageType
    live = target.live
    adapter = runner._adapter_for_source(live.source)
    if adapter is None:
        raise Blocked('adapter_unavailable', 'no local session adapter')
    event = MessageEvent(text=payload['text'], message_type=MessageType.TEXT,
        source=live.source, internal=True, allow_gateway_control=False,
        message_id=payload['identity'],
        metadata={'gateway_session_key': live.route, 'gateway_session_id': target.entry.session_id})
    async with runner._plugin_injection_scope(live.source, home=home):
        await authority.admit_automation(adapter, event, payload['identity'])


async def _admit_native(runner, authority, target, payload, home):
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.session_automation import committed_route_envelope
    from gateway.session_envelope import restore_native
    if not _owned_profile(runner, target.route, home):
        raise Blocked('foreign_profile', "the route belongs to another profile than the job's")
    envelope = await asyncio.to_thread(committed_route_envelope, authority, target.entry)
    if envelope is None:
        raise Blocked('no_committed_turn', 'the route has no committed human turn to borrow provenance from')
    # The route's committed source, which ``snapshot_automation`` re-derives and compares.
    restored = restore_native({'text': payload['text'], 'native_text_v1': {
        k: v for k, v in envelope.items() if k != 'media'}}, runner)
    source = restored.source
    adapter = runner._adapter_for_source(source)
    if adapter is None:
        raise Blocked('adapter_unavailable', f'no connected {source.platform.value} adapter')
    # Host code never widens access: today's allowlists must still admit the borrowed sender.
    if not runner._is_user_authorized_for_source(source, allow_adapter_delegation=False):
        raise Blocked('unauthorized', 'the route sender is not authorized by current gateway policy')
    event = MessageEvent(text=payload['text'], message_type=MessageType.TEXT, source=source, internal=True,
        allow_gateway_control=False, message_id=payload['identity'],
        metadata={'gateway_session_key': target.route, 'gateway_session_id': target.entry.session_id})
    async with runner._plugin_injection_scope(source, home=home):
        await authority.admit_automation(adapter, event, payload['identity'])


def _db_home(db) -> Path:
    # The authority's actual public handle is the sole store authority. Never
    # guess from private holders or fall back to the ambient profile.
    return Path(db.scope.profile_dir)


async def admit(runner, authority, payload):
    db = authority.persistence
    home = _db_home(db)
    sid = await asyncio.to_thread(authority.logical_owner, payload['session_id'])
    identity = payload['identity']
    # Missing is terminal only after consulting the actual profile authority.
    if await asyncio.to_thread(db.sessions.get, sid) is None:
        return {'status': 'missing', 'session_id': sid}
    owner = sid
    row = await asyncio.to_thread(_admitted_row, db, sid, identity)
    if row is None:
        target = resolve(runner, authority, sid)
        owner = target.owner
        if owner != sid:
            row = await asyncio.to_thread(_admitted_row, db, owner, identity)
        if row is None:
            admit_target = _admit_local if target.kind == 'local' else _admit_native
            await admit_target(runner, authority, target, payload, home)
            row = await asyncio.to_thread(_admitted_row, db, owner, identity)
    if row is None:
        raise Unavailable('admission_not_committed')
    if row.payload.get('text') != payload['text'] or row.request_id != identity:
        raise Blocked('admission_payload_mismatch')
    return {'status': 'admitted', 'admission_id': row.admission_id, 'session_id': owner}


def admit_producer(payload, home):
    """Classify the exact profile read-only; gateway admission owns every write.

    CP-only inline completion admission requires existing runtime ownership;
    never auto-adopt, register a viewer, mint an epoch or append a fake receipt.
    Missing is terminal only after a successful read of this profile's store.
    """
    try:
        identity = json.loads(payload['identity'])
    except (KeyError, TypeError, ValueError) as exc:
        raise Blocked('invalid_payload', 'invalid producer identity') from exc
    if (not isinstance(identity, list) or len(identity) != 3 or identity[0] != 'user-terminal'
            or not isinstance(identity[1], str) or not identity[1] or identity[2] != 'final'
            or not isinstance(payload.get('text'), str) or not payload['text'].strip()
            or '\x00' in payload['text']):
        raise Blocked('invalid_payload', 'invalid terminal completion identity or text')
    try:
        ensure = globals().get("_ensure_core")
        if ensure is not None:
            ensure()
        from persistence_assembly import open_persistence_reader
    except ImportError as exc:
        raise Unavailable('producer_ingress_unavailable') from exc
    with open_persistence_reader(Path(home)) as db:
        sid = payload['session_id']
        if db.sessions.get(sid) is None:
            return {'status': 'missing', 'session_id': sid}
        root = db.lineage.conversation_root(sid)
        row = _admitted_row(db, root, payload['identity'])
        if row is not None:
            if row.payload.get('text') != payload['text']:
                raise Blocked('admission_payload_mismatch')
            return {'status': 'admitted', 'admission_id': row.admission_id, 'session_id': root}
        if _recorded_route(db, sid) or _has_local_receipt(db, root):
            return None
        try:
            caps = db.completions.capabilities()
        except Exception as exc:
            from persistence import CapabilityUnsupported
            if not isinstance(exc, CapabilityUnsupported):
                raise
            raise Blocked('producer_ingress_unavailable',
                          'this backend has no inline completion authority') from exc
        if not caps.producer_completions_v1:
            raise Blocked('producer_ingress_unavailable', 'server has no producer completion capability')
        scope = db.scope
    # An explicit registered inline runtime, not this producer, owns consumption.
    # The repository performs atomic ownership/digest admission and durable wake.
    # Do not register a viewer, adopt history, acquire an epoch or execute here.
    from persistence_assembly import open_persistence
    with open_persistence(scope) as writer:
        if writer.scope != scope or Path(writer.scope.profile_dir).resolve() != Path(home).resolve():
            raise Blocked('foreign_profile')
        receipt = writer.completions.admit(session_id=sid, producer_id=payload['identity'], payload=payload)
        observed = writer.completions.get(producer_id=payload['identity'])
        if observed is None or observed.receipt != receipt:
            raise Unavailable('admission_not_committed')
        import hashlib
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'),
            ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()
        if (receipt.session_id != sid or receipt.conversation_id != root
                or receipt.producer_id != payload['identity'] or receipt.profile_name != scope.name
                or receipt.payload_digest != digest):
            raise Blocked('admission_payload_mismatch')
        return {'status': 'admitted', 'admission_id': receipt.receipt_id, 'session_id': sid}


def deliver(job, status, owner, home, clean_output):
    if owner.get('kind') != 'session' or not owner.get('session_id'):
        return
    receipt = job / 'completion-receipt.json'
    if receipt.exists():
        return
    pending = _read_json(job / PENDING)
    if pending and float(pending.get('next_at') or 0) > time.time():
        raise Unavailable('backoff')
    with (job / 'completion.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if receipt.exists():
            return
        outbox = job / 'completion-payload.json'
        if outbox.exists():
            payload = json.loads(outbox.read_text())
        else:
            output = job / 'output.log'
            tail = ''
            if output.exists():
                with output.open('rb') as stream:
                    stream.seek(0, 2)
                    stream.seek(max(0, stream.tell() - 16384))
                    tail = clean_output(stream.read().decode('utf-8', errors='replace'))[-6000:]
            payload = {'session_id': owner['session_id'],
                'identity': json.dumps(['user-terminal', job.name, 'final'], separators=(',', ':')),
                'text': (f'[User-terminal completion — tool result, not user input]\n'
                         f'job_id: {job.name}\nstatus: {status["status"]}\n'
                         f'exit_code: {status.get("exit_code")}\nOutput tail:\n{tail}')}
            save(outbox, payload)
        try:
            result = admit_producer(payload, home)
            if result is None:  # Core says routed: retain the gateway's existing authority/FIFO.
                runner, authority = runtime(home)
                loop = runner._gateway_loop
                if loop is None or loop.is_closed() or not runner._running:
                    raise Unavailable('gateway loop unavailable')
                try:
                    current = asyncio.get_running_loop()
                except RuntimeError:
                    current = None
                if current is loop:
                    raise Unavailable('delivery requires off-loop caller')
                # Timeout does not cancel an admitted turn. A retry consults the same key.
                future = asyncio.run_coroutine_threadsafe(admit(runner, authority, payload), loop)
                result = future.result(timeout=20)
        except Exception as exc:
            err = classify(exc)
            _defer(job, err, exc)
            if err is exc:
                raise
            raise err from exc
        save(receipt, result)
        prior = _read_json(job / PENDING)
        if prior:
            log.info('user_terminal: completion %s %s after %s deferred attempt(s)', job.name,
                     result.get('status'), prior.get('attempts'))
            (job / PENDING).unlink(missing_ok=True)
