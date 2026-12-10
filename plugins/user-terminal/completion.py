"""Final terminal results enter the owning gateway's existing durable FIFO.

The job directory is a producer outbox; the authority's admission receipt is the
exactly-once boundary. Never synthesize viewer input or execute from a watchdog.

Routing is owned by the supported core ``hermes_cli.plugin_completions`` API,
not a plugin copy of gateway internals. The job records only the owning session
id, stable producer identity and immutable text; the core resolves its logical
owner to the route that conversation is on now:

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


def _routed_api():
    ensure = globals().get("_ensure_core")
    if ensure is not None:
        ensure()
    try:
        from hermes_cli.plugin_completions import read_routed_completion, admit_routed_completion
    except ImportError as exc:
        raise Unavailable('producer_ingress_unavailable') from exc
    if not callable(read_routed_completion) or not callable(admit_routed_completion):
        raise Unavailable('producer_ingress_unavailable')
    from types import SimpleNamespace
    return SimpleNamespace(read_routed_completion=read_routed_completion,
                           admit_routed_completion=admit_routed_completion)


def _receipt(receipt):
    return {'status': receipt.status, 'session_id': receipt.session_id,
            **({'admission_id': receipt.admission_id} if receipt.admission_id is not None else {})}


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
        from hermes_cli.plugin_completions import RoutedCompletionRefusal
    except ImportError:
        RoutedCompletionRefusal = ()
    if RoutedCompletionRefusal and isinstance(exc, RoutedCompletionRefusal):
        return (Unavailable if exc.kind == 'transient' else Blocked)(exc.reason)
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

    if isinstance(exc, RuntimeError):
        return Unavailable('store_unavailable', str(exc)[:200])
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


def _cp_scope(home):
    """Select the same backend as core before calling any completion API."""
    try:
        from persistence_assembly import profile_scope, store_location
        scope = profile_scope(home=Path(home).resolve())
        target = scope.profile_dir
        # Core's reader treats an explicit file (including state.db) as SQLite
        # regardless of the configured provider.
        if target.name != 'state.db' and not target.is_file() and store_location(scope) is None:
            # Use core's public scope-aware selector, including CP home policy.
            from persistence.aurora import AuroraBackend
            backend = AuroraBackend(read_only=True)
            try:
                if backend.physical_owner_enabled(scope):
                    return scope
            finally:
                backend.close()
    except ImportError as exc:
        raise Unavailable('producer_ingress_unavailable') from exc
    raise Blocked('producer_ingress_unavailable', 'physical-owner CP persistence is required')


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
    scope = _cp_scope(home)
    observed = _routed_api().read_routed_completion(home=scope.profile_dir,
        session_id=payload['session_id'], producer_id=payload['identity'], text=payload['text'])
    if observed is not None:
        return _receipt(observed)
    with open_persistence_reader(scope.profile_dir) as db:
        sid = payload['session_id']
        if db.sessions.get(sid) is None:
            return {'status': 'missing', 'session_id': sid}
        root = db.lineage.conversation_root(sid)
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
    with open_persistence(scope, physical=True) as writer:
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
                scope = _cp_scope(home)
                result = _receipt(_routed_api().admit_routed_completion(
                    home=scope.profile_dir, session_id=payload['session_id'],
                    producer_id=payload['identity'], text=payload['text'], timeout=20.0))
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
