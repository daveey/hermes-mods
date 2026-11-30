"""Bounded queue snapshots; refreshes reuse the existing card-pass workers.

No SQL, presentation or mutable preparation is permitted in read(). A process
registry survives API/module reload so a held predecessor cannot spawn a second
refresh for the same authenticated storage/profile/session scope.
"""
import asyncio
import contextvars
import json
import logging
import sys
import threading
import time
import uuid
import weakref
from types import ModuleType, SimpleNamespace

from fastapi import HTTPException
from starlette.responses import Response

MAX_OWNERS = 512
MAX_BYTES = 2 * 1024 * 1024
TTL_S = 60.0
SERVICE_S = 0.15
ADMISSION_S = 0.75
_candidate = ModuleType(__name__ + '_registry')
_candidate.__dict__.update(lock=threading.Lock(), entries={})
_state = sys.modules.setdefault(_candidate.__name__, _candidate)
_LOCK, _ENTRIES = _state.lock, _state.entries
_log = logging.getLogger('user-steps')


def uncached_scope():
    """Custom principal resolvers must supply a pure immutable scope to reuse bytes.

    Without one, a result belongs only to its capturing HTTP request; callback
    identity is never an authenticated principal or permission generation.
    """
    return uuid.uuid4().hex


class Queue:
    def __init__(self, scope, prepare, scheduler, dispatch):
        self.scope, self.prepare, self.scheduler = scope, prepare, scheduler
        self.dispatch, self.pending = dispatch, set()
        self.gates = weakref.WeakKeyDictionary()  # event-loop-owned; never a thread pool

    def kick(self, entry):
        # Even Thread.start() and scheduler locks belong off the event loop.
        # Dispatch uses the existing bounded decision lane, not another pool.
        task = entry.get('dispatch_task')
        if task is not None and not task.done():
            return
        kick = entry['kick']
        async def invoke():
            try:
                await self.dispatch(kick)
            except Exception as exc:
                # Refused admission must not pin an unscheduled registry entry.
                # Invalidate this ticket so any delayed callback becomes inert.
                with _LOCK:
                    if entry.get('kick') is kick and not entry.get('submitted'):
                        entry['running'] = False
                        entry['kick'] = None
                _log.warning('Queue scheduling deferred error=%s', type(exc).__name__)
        task = entry['dispatch_task'] = asyncio.create_task(invoke())
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    def gate(self):
        loop = asyncio.get_running_loop()
        return self.gates.setdefault(loop, asyncio.BoundedSemaphore(2))

    def lookup(self, session):
        # Never wait behind a producer, even an unexpectedly paused one.
        if not _LOCK.acquire(blocking=False):
            raise HTTPException(503, {'error': 'queue_unavailable', 'reason': 'snapshot_busy'},
                                headers={'Retry-After': '2'})
        try:
            key = (self.scope(), session)
            entry = _ENTRIES.get(key)
            if entry is None:
                if len(_ENTRIES) >= MAX_OWNERS:
                    victim = next((k for k, v in _ENTRIES.items() if not v['running']), None)
                    if victim is None:
                        raise HTTPException(503, {'error': 'queue_unavailable', 'reason': 'capacity'},
                                            headers={'Retry-After': '2'})
                    del _ENTRIES[victim]
                entry = _ENTRIES[key] = dict(data=None, started=0, completed=0,
                    running=False, phase='queued', phase_at=time.monotonic(), error=None)
            return key, entry
        finally:
            _LOCK.release()

    def hint(self, key, entry):
        if entry['running']:
            # Retry the same hint even after thread-start failure. Scheduler
            # coalescing forbids a second in-flight invocation of this ticket.
            if entry.get('kick'):
                self.kick(entry)
            return
        # Request-side transitions are short and never held during work.
        if not _LOCK.acquire(blocking=False):
            return
        try:
            if entry['running']:
                return
            entry['running'] = True
            entry['submitted'] = False
            entry['phase'], entry['phase_at'] = 'queued', time.monotonic()
        finally:
            _LOCK.release()
        context = contextvars.copy_context()
        ticket = {'queue_ticket': uuid.uuid4().hex}
        entry['ticket'] = ticket
        claimed = False
        def refresh(_owner, _strict):
            nonlocal claimed
            with _LOCK:
                if claimed or entry.get('ticket') is not ticket or not entry['running']:
                    return
                claimed = True
            started = time.monotonic()
            durations = {}
            def phase(name):
                now = time.monotonic()
                durations[entry['phase']] = round((now-entry['phase_at'])*1000, 1)
                entry['phase'], entry['phase_at'] = name, now
            try:
                data = context.run(self.prepare, key[1], phase)
                phase('serialize')
                values = {include: json.dumps(value, separators=(',', ':'), allow_nan=False).encode()
                          for include, value in data.items()}
                if sum(map(len, values.values())) > MAX_BYTES:
                    raise ValueError('Queue snapshot exceeds bounded size')
                # Atomic publication: readers never observe half of a capture.
                entry.update(data=values, started=started, completed=time.monotonic(), error=None)
            except Exception as exc:
                status = getattr(exc, 'status_code', getattr(exc, 'status', 503))
                entry['error'] = status if status in (403, 404, 422) else 503
                entry['detail'] = (getattr(exc, 'detail', str(exc))
                                   if entry['error'] != 503 else None)
                _log.warning('Queue refresh unavailable phase=%s phase_ms=%.1f total_ms=%.1f error=%s',
                    entry['phase'], (time.monotonic()-entry['phase_at'])*1000,
                    (time.monotonic()-started)*1000, type(exc).__name__)
            finally:
                phase('complete')
                _log.info('Queue refresh phase_ms=%s total_ms=%.1f available=%s',
                          durations, (time.monotonic()-started)*1000, entry['error'] is None)
                entry['running'] = False
        adapter = SimpleNamespace(_reconcile_local=refresh)
        def kick():
            # A hint captured before publication can reach dispatch afterwards.
            # Ticket identity and one-shot claim fence both stale schedules and
            # duplicate callbacks without holding the lock during work.
            with _LOCK:
                if claimed or entry.get('ticket') is not ticket or not entry['running']:
                    return
            admitted = self.scheduler._schedule(adapter, ticket, ('local',), wait=False)
            with _LOCK:
                if entry.get('ticket') is ticket:
                    if admitted is None:
                        entry['running'] = False
                        entry['kick'] = None
                    else:
                        entry['submitted'] = True
        entry['kick'] = kick
        try:
            self.kick(entry)
        except BaseException:
            entry['running'] = False
            raise

    async def read(self, session, include):
        started = time.monotonic()
        gate = self.gate()
        try:
            async with asyncio.timeout(ADMISSION_S):
                await gate.acquire()
        except TimeoutError:
            raise HTTPException(503, {'error': 'lane_busy', 'lane': 'action_queue',
                'reason': 'deadline', 'waited_s': round(time.monotonic()-started, 2)},
                headers={'Retry-After': '2'})
        admitted = time.monotonic()
        entry = None
        try:
            key, entry = self.lookup(session)
            completed = entry['completed']
            self.hint(key, entry)
            # A short bounded opportunity for cold/fast refresh, never wait for
            # mutable work to finish. Existing good bytes survive a held refresh.
            until = admitted + SERVICE_S
            while entry['running'] and entry['completed'] == completed and time.monotonic() < until:
                await asyncio.sleep(min(0.005, max(0, until-time.monotonic())))
            age = time.monotonic() - entry['started']
            if entry['error'] is not None:
                raise HTTPException(entry['error'], entry.get('detail') or
                                    {'error': 'queue_unavailable', 'reason': 'refresh_failed'},
                                    headers={'Retry-After': '2'} if entry['error'] == 503 else None)
            if entry['data'] is None or not 0 <= age <= TTL_S:
                raise HTTPException(503, {'error': 'queue_unavailable',
                    'reason': 'cold' if entry['data'] is None else 'stale'}, headers={'Retry-After': '2'})
            return Response(entry['data'][include == 'withdrawn'], media_type='application/json',
                headers={'Cache-Control': 'no-store', 'X-Queue-Snapshot-Age': f'{age:.3f}'})
        finally:
            gate.release()
            now = time.monotonic()
            _log.info('Queue GET admission_ms=%.1f service_ms=%.1f phase=%s holder_age_ms=%.1f snapshot_age_s=%s',
                (admitted-started)*1000, (now-admitted)*1000,
                entry['phase'] if entry else 'lookup',
                (now-entry['phase_at'])*1000 if entry and entry['running'] else 0,
                round(now-entry['started'], 3) if entry and entry['data'] is not None else 'unavailable')

    def idle(self, timeout=5):
        deadline = time.monotonic() + timeout
        while any(not task.done() for task in self.pending):
            if time.monotonic() >= deadline:
                return False
            time.sleep(.005)
        return self.scheduler._background_idle(max(0, deadline-time.monotonic()))
