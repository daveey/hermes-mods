"""GET /api/plugins/merge-queues/v1/status?range=6h|24h|7d and POST /v1/refresh (authenticated, same-origin).

Mounted by the dashboard at /api/plugins/merge-queues; the core owns Host validation and token verification, the
``authorize`` dependency mirrors plugins/runners (cookie sessions need a same-origin Origin for POST; native loopback
session and registered service tokens may omit Origin but never send a foreign one).

GET /v1/status answers ``{contract_version: 1, feed, range, generated_at, stale, stale_reason, rate_limit, summary,
bottlenecks, repos, time_breakdown, ...}`` from the plugin's SQLite store (single-flight, cached CACHE_S per range):
reading it never calls GitHub. It also starts the collector loop in this process when the plugin is configured
(``merge-queues.yaml``) and no other process on this Hermes root runs it (file lock). Unconfigured: no loop, no polls.

POST /v1/refresh asks the collecting process for an immediate poll (one per 15 s per root, else 429).

Push: ``plugin.merge_queues.snapshot`` ``{feed, epoch, seq, at, hash, statuses: {range: status}}`` while a client read
GET /v1/status in the last INTEREST_S: checked every CHECK_S, sent when a read range's status changed (ignoring
ever-growing wait times and rate-limit counters), else every HEARTBEAT_S as the full status again if anything moved or
``{..., heartbeat: true}``. Over PUSH_MAX_BYTES the statuses go by name only (``changed: [range]``); clients read them.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import itertools
import json
import logging
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Request

PKG = 'hermes_merge_queues_plugin'
CACHE_S = 5
INTEREST_S = 300
CHECK_S = 15
HEARTBEAT_S = 60
PUSH_MAX_BYTES = 256 * 1024
MAX_PUSH_RANGES = 3
PLUGIN_ID = 'merge_queues'  # wire name plugin.merge_queues.snapshot (ids allow _; the Desktop listens for it)
PUSH_EVENT = 'snapshot'  # the Desktop sees plugin.merge_queues.snapshot
_VOLATILE = frozenset({'wait_s', 'oldest_wait_s', 'rate_limit', 'generated_at', 'peak_wait_s', 'poll_interval_s',
                       'collecting_here'})

_lock = threading.Lock()
_log = logging.getLogger('hermes.plugins.merge_queues.api')


def pkg():
    """The plugin package under a private name (the dashboard loads this file by path, outside its package)."""
    with _lock:
        mod = sys.modules.get(PKG)
        if mod is None:
            root = Path(__file__).resolve().parents[1]
            spec = importlib.util.spec_from_file_location(PKG, root / '__init__.py', submodule_search_locations=[str(root)])
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            sys.modules[PKG] = mod
            spec.loader.exec_module(mod)
        return mod


_services = {}


def service():
    """One Service per Hermes home (profiles never share a collector)."""
    pkg()
    import importlib
    svc_mod = importlib.import_module(PKG + '.service')
    cfg_mod = importlib.import_module(PKG + '.config')
    home = Path(cfg_mod.hermes_home()).resolve()
    with _lock:
        s = _services.get(home)
        if s is None:
            s = _services[home] = svc_mod.Service(home)
        return s


# -- auth (same contract as plugins/runners/dashboard/plugin_api.py) -----------------------------------------------
def _origin(value):
    if not value or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError('invalid origin')
    parsed = urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment or '?' in value or '#' in value):
        raise ValueError('invalid origin')
    return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == 'https' else 80)


def authorize(request: Request):
    tok_ok = getattr(request.state, 'token_authenticated', False) is True
    try:
        if getattr(request.app.state, 'ui_session_token', None):
            from hermes_cli.ui_api.auth import has_session_token
            if not tok_ok and not has_session_token(request):
                raise HTTPException(401, 'Unauthorized')
            native = True
        else:
            from hermes_cli.web_server import _require_token, _has_valid_session_token
            if not tok_ok:
                _require_token(request)
            native = tok_ok or (not getattr(request.app.state, 'auth_required', False) and _has_valid_session_token(request))
    except ImportError:
        raise HTTPException(503, 'auth_unavailable') from None
    origins = request.headers.getlist('origin')
    if origins:
        try:
            if len(origins) != 1 or _origin(origins[0]) != _origin(str(request.url.replace(path='', query='', fragment=''))):
                raise ValueError('cross origin')
        except ValueError:
            raise HTTPException(403, 'cross_origin') from None
    if request.headers.get('sec-fetch-site') in ('cross-site', 'same-site'):
        raise HTTPException(403, 'cross_origin')
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and not origins and not native:
        raise HTTPException(403, 'origin_required')


@asynccontextmanager
async def _lifespan(app):
    try:
        try:
            service().ensure()  # configured: collect from server start so the 7-day history has no holes
        except Exception:  # noqa: BLE001 -- never block server startup
            _log.debug('merge-queues collector did not start', exc_info=True)
        yield
    finally:
        stop_pusher()
        for s in list(_services.values()):
            s.stop()


router = APIRouter(prefix='/v1', dependencies=[Depends(authorize)], lifespan=_lifespan)

# -- single-flight status cache ------------------------------------------------------------------------------------
_cache = {}
_range_locks = {}


def _range_lock(key):
    with _lock:
        return _range_locks.setdefault(key, threading.Lock())


def cached_status(range_key: str):
    svc = service()
    key = (str(svc.home), range_key)
    with _range_lock(key):
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_S:
            return hit[1]
        body = svc.status(range_key)
        _cache[key] = (time.monotonic(), body)
        return body


def invalidate():
    with _lock:
        _cache.clear()


def _status_read(range_key):
    # ensure/config share the Service lock with Store initialization, which can
    # make a CP request. Never acquire that lock on the ASGI event loop.
    service().ensure()
    return cached_status(range_key)


@router.get('/status')
async def status(range: str = Query('24h', pattern='^(6h|24h|7d)$')):  # noqa: A002 -- public query name
    try:
        body = await asyncio.to_thread(_status_read, range)
    except ValueError:
        raise HTTPException(400, 'invalid_range') from None
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        _log.debug('merge-queues status failed', exc_info=True)
        raise HTTPException(503, 'unavailable') from None
    pusher().note(range)
    return body


@router.post('/refresh')
async def refresh():
    try:
        svc = service()
        if not svc.config().configured:
            raise HTTPException(409, 'not_configured')
        svc.ensure()
        got = await asyncio.to_thread(svc.request_refresh)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        raise HTTPException(503, 'unavailable') from None
    if not got['accepted']:
        raise HTTPException(429, f'retry_after_{got["retry_after_s"]}')
    invalidate()
    return dict(contract_version=1, accepted=True, retry_after_s=got['retry_after_s'])


# -- push ------------------------------------------------------------------------------------------------------------
def _without(v, keys):
    if isinstance(v, dict):
        return {k: _without(x, keys) for k, x in v.items() if k not in keys}
    if isinstance(v, list):
        return [_without(x, keys) for x in v]
    return v


def digest(v, ignore=frozenset()):
    return hashlib.sha1(json.dumps(_without(v, ignore), sort_keys=True, default=str).encode()).hexdigest()


class Pusher:
    """``build(range) -> status``; ``emit(payload)`` delivers one push. Tests drive ``step()``."""

    def __init__(self, emit, build, clock=time.monotonic, wall=time.time):
        self.emit, self.build, self.clock, self.wall = emit, build, clock, wall
        self.epoch = uuid.uuid4().hex[:12]
        self.seq = itertools.count(1)
        self.lock = threading.Lock()
        self.ranges = {}  # range -> last interest time
        self.last_hash = None
        self.last_change = None
        self.last_push = float('-inf')
        self.stopped = threading.Event()
        self.thread = None

    @staticmethod
    def can_push():
        return 'tui_gateway.server' in sys.modules  # only the serving process has windows to push to

    def note(self, range_key='24h'):
        with self.lock:
            self.ranges[range_key] = self.clock()
            if len(self.ranges) > MAX_PUSH_RANGES:
                oldest = min(self.ranges, key=lambda k: self.ranges[k])
                self.ranges.pop(oldest, None)
            if (not self.stopped.is_set() and self.can_push()
                    and (self.thread is None or not self.thread.is_alive())):
                self.thread = threading.Thread(target=self.run, name='merge-queues-push', daemon=True)
                self.thread.start()

    def interested(self):
        now = self.clock()
        with self.lock:
            return sorted(k for k, t in self.ranges.items() if now - t < INTEREST_S)

    def step(self):
        ranges = self.interested()
        if not ranges:
            return None
        statuses = {k: self.build(k) for k in ranges}
        if not any(s.get('configured') for s in statuses.values()):
            return None
        full, change = digest(statuses), digest(statuses, _VOLATILE)
        now = self.clock()
        due = now - self.last_push >= HEARTBEAT_S
        base = dict(feed=next(iter(statuses.values())).get('feed'), epoch=self.epoch, at=self.wall(), hash=full)
        if change != self.last_change or (due and full != self.last_hash):
            body = dict(base, seq=next(self.seq), statuses=statuses)
            if len(json.dumps(body, default=str)) > PUSH_MAX_BYTES:
                body = dict(base, seq=body['seq'], statuses=None, changed=ranges)
        elif due:
            body = dict(base, seq=next(self.seq), heartbeat=True)
        else:
            return None
        self.emit(body)
        self.last_hash, self.last_change, self.last_push = full, change, now
        return body

    def run(self):
        while not self.stopped.is_set():
            if not self.interested():
                with self.lock:
                    self.thread = None
                return
            started = self.clock()
            try:
                self.step()
            except Exception:  # noqa: BLE001 -- no transport or a broken build: try again next check
                _log.debug('merge-queues push failed', exc_info=True)
            self.stopped.wait(max(1.0, CHECK_S - (self.clock() - started)))

    def stop(self):
        self.stopped.set()


_pusher = {}


def _emit(body):
    from hermes_cli.plugin_events import broadcast_plugin_event
    broadcast_plugin_event(PLUGIN_ID, PUSH_EVENT, body)


def pusher():
    with _lock:
        p = _pusher.get('p')
        if p is None or p.stopped.is_set():
            p = _pusher['p'] = Pusher(_emit, cached_status)
        return p


def stop_pusher():
    with _lock:
        p = _pusher.pop('p', None)
    if p is not None:
        p.stop()
