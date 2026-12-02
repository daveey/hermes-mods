"""Authenticated dashboard routes; expensive reads stay off the event loop."""
import asyncio
from contextlib import asynccontextmanager
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import threading
import time
import weakref

from fastapi import APIRouter, HTTPException, Query, Request

_lock = threading.RLock()
_build_lock = threading.Lock()
_gateway_build_lock = threading.Lock()
_cache = {}
_gateway_cache = None
_cache_generation = 0
_loop_build_locks = weakref.WeakKeyDictionary()
_loop_gateway_locks = weakref.WeakKeyDictionary()
_pending_builds = set()


def invalidate_cache():
    global _cache_generation, _gateway_cache
    with _lock:
        _cache_generation += 1
        _cache.clear()
        _gateway_cache = None
RANGES = {'10m': 600, '1h': 3600, '24h': 86400, '7d': 7*86400, '30d': 30*86400, '90d': 90*86400}
MAX_BODY = 256*1024


def pkg():
    name = 'hermes_latency_plugin'
    with _lock:
        if name not in sys.modules:
            root = Path(__file__).resolve().parents[1]
            spec = importlib.util.spec_from_file_location(name, root/'__init__.py', submodule_search_locations=[str(root)])
            module = importlib.util.module_from_spec(spec)
            # Relative imports during __init__ require a package entry. Lock
            # excludes other callers until execution has completed.
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                sys.modules.pop(name, None)
                raise
        return sys.modules[name]


def services():
    package = pkg().__name__
    sampler = importlib.import_module(package+'.sampler')
    registry = importlib.import_module(package+'.registry')
    store = importlib.import_module(package+'.store')
    root = sampler.home()
    try:
        backend = store.open_store(root)
    except Exception:
        raise HTTPException(503, 'latency storage unavailable', headers={'Retry-After': '60'}) from None
    return sampler, registry, backend, root


@asynccontextmanager
async def lifespan(app):
    # Starting the retrying worker must not require a working database.
    sampler = importlib.import_module(pkg().__name__+'.sampler')
    sampler.start(sampler.home())
    try:
        yield
    finally:
        await asyncio.to_thread(sampler.stop)


from fastapi.routing import APIRoute


class StorageRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def guarded(request):
            try:
                return await handler(request)
            except RuntimeError as error:
                store = importlib.import_module(pkg().__name__+'.store')
                if not isinstance(error, store.StoreUnavailable):
                    raise
                raise HTTPException(503, 'latency storage unavailable', headers={'Retry-After': '60'}) from None
        return guarded


router = APIRouter(lifespan=lifespan, route_class=StorageRoute)


def build(range_key, metric=None, now=None):
    sampler, definitions, store, root = services()
    now = time.time() if now is None else now
    entries = definitions.registry(root)
    if metric and metric not in {d['id'] for d in entries}:
        raise ValueError('unknown metric')
    rows = []
    try:
        sources = json.loads((root/'latency/sources.json').read_text())
        if not isinstance(sources, dict) or not isinstance(sources.get('github', {}), dict):
            sources = {}
    except (OSError, ValueError):
        sources = {}
    links = importlib.import_module(pkg().__name__+'.ledger')
    for definition in entries:
        if metric and definition['id'] != metric:
            continue
        key = 'measured_since:'+definition['id']
        measured = definition.get('measured_since', store.meta_get(key))
        if measured is None:
            measured = now
            store.meta_set(key, measured)
        view = store.view(definition['id'], now-({'8d': 8*86400}.get(range_key) or RANGES[range_key]), now)
        row = {**definition, 'measured_since': measured, **view}
        watch = importlib.import_module(pkg().__name__+'.watch')
        row['collection_label'] = watch.collection_label(row, now)
        if row['collection_label'] and range_key != '90d' and store.view(definition['id'], now-90*86400, now)['n']:
            row['collection_label'] = None  # data outside the selected range is not uninstrumented
        if not view.get('minute_coverage', {}).get('complete', True):
            row['collection_label'] = 'Partial minute coverage after upgrade'
        row = links.enrich(row, sources)
        row['components'] = store.components(definition['id'], now-({'8d': 8*86400}.get(range_key) or RANGES[range_key]), now)
        if definition['id'] == 'turn_first':
            turns = importlib.import_module(pkg().__name__+'.turn_stages')
            trace = turns.latest(store, now-RANGES.get(range_key, 8*86400), now)
            row.update(turn_trace=trace, stages=trace['stages'])
        rows.append(row)
    return dict(api=1, range=range_key, at=now, timezone='America/Los_Angeles',
                quantile_relative_error=0.005,
                bucket_seconds=60 if RANGES.get(range_key, 86400) <= 3600 else 3600, metrics=rows,
                collection=store.meta_get('last_cycle'))


def cached(range_key, metric=None):
    # Warm readers and span ingestion never wait for a cold SQL/registry build.
    # Retain single-flight builds, but not under package/cache bookkeeping lock.
    key = (range_key, metric)
    with _lock:
        previous = _cache.get(key)
        if previous and time.monotonic()-previous[0] < 15:
            return previous[1]
    with _build_lock:
        with _lock:
            previous = _cache.get(key)
            if previous and time.monotonic()-previous[0] < 15:
                return previous[1]
            generation = _cache_generation
        result = build(range_key, metric)
        with _lock:
            # A successful concurrent write invalidated this pre-write view.
            # Its original readers may finish, but later readers must rebuild.
            if generation == _cache_generation:
                _cache[key] = (time.monotonic(), result)
        return result


async def async_cached(range_key, metric=None):
    # Wait for report admission without consuming the default executor's slots.
    # Span ingestion uses that executor too; queued report readers must not fill it.
    with _lock:
        previous = _cache.get((range_key, metric))
        if previous and time.monotonic()-previous[0] < 15:
            return previous[1]
        loop = asyncio.get_running_loop()
        reference = _loop_build_locks.get(loop)
        gate = reference() if reference is not None else None
        if gate is None:
            gate = asyncio.Lock()
            # A contended asyncio lock refers back to its loop. Keep the value
            # weak too, otherwise a weak-key dictionary would retain that loop.
            _loop_build_locks[loop] = weakref.ref(gate)

    async def admitted():
        async with gate:
            return await asyncio.to_thread(cached, range_key, metric)

    # Cancellation of an HTTP caller cannot release admission while its already
    # submitted thread is still building. Keep custody until that work finishes.
    task = asyncio.create_task(admitted())
    with _lock:
        _pending_builds.add(task)
    def finished(done):
        with _lock:
            _pending_builds.discard(done)
        if not done.cancelled():
            done.exception()  # retrieve failures even when the caller disconnected
    task.add_done_callback(finished)
    return await asyncio.shield(task)


def ledger_payload(current, week, day):
    module = importlib.import_module(pkg().__name__+'.ledger')
    return module.build(current, week, day)


def ledger(range_key):
    return ledger_payload(cached(range_key), cached('8d'), cached('24h'))


async def async_ledger(range_key):
    current = await async_cached(range_key)
    week = await async_cached('8d')
    day = await async_cached('24h')
    return await asyncio.to_thread(ledger_payload, current, week, day)


@router.get('/v1/ledger')
async def get_ledger(range: str = Query('1h')):
    if range not in RANGES:
        raise HTTPException(400, 'invalid range')
    return await async_ledger(range)


def build_gateway(now=None):
    sampler = importlib.import_module(pkg().__name__+'.sampler')
    module = importlib.import_module(pkg().__name__+'.gateway_exec')
    return module.snapshot(sampler.home(), now=now)


def gateway_cached():
    global _gateway_cache
    with _lock:
        previous = _gateway_cache
        if previous and time.monotonic()-previous[0] < 10:
            return previous[1]
    with _gateway_build_lock:
        with _lock:
            previous = _gateway_cache
            if previous and time.monotonic()-previous[0] < 10:
                return previous[1]
            generation = _cache_generation
        result = build_gateway()
        with _lock:
            if generation == _cache_generation:
                _gateway_cache = (time.monotonic(), result)
        return result


async def async_gateway():
    with _lock:
        previous = _gateway_cache
        if previous and time.monotonic()-previous[0] < 10:
            return previous[1]
        loop = asyncio.get_running_loop()
        reference = _loop_gateway_locks.get(loop)
        gate = reference() if reference is not None else None
        if gate is None:
            gate = asyncio.Lock()
            _loop_gateway_locks[loop] = weakref.ref(gate)

    async def admitted():
        async with gate:
            return await asyncio.to_thread(gateway_cached)

    task = asyncio.create_task(admitted())
    with _lock:
        _pending_builds.add(task)
    def finished(done):
        with _lock:
            _pending_builds.discard(done)
        if not done.cancelled():
            done.exception()
    task.add_done_callback(finished)
    return await asyncio.shield(task)


@router.get('/v1/gateway')
async def get_gateway():
    return await async_gateway()


from fastapi import WebSocket, WebSocketDisconnect


@router.websocket('/v1/events')
async def ledger_events(ws: WebSocket):
    # Reuse canonical dashboard authentication; absence/failure is closed.
    try:
        from hermes_cli.web_server_chat import _ws_auth_ok
        authorized = _ws_auth_ok(ws)
    except Exception:
        authorized = False
    range_key = ws.query_params.get('range', '1h')
    if not authorized or range_key not in RANGES:
        await ws.close(code=1008)
        return
    await ws.accept()
    import json
    previous = None
    try:
        while True:
            payload = await async_ledger(range_key)
            # Observation clock changes every cache cycle; don't send unchanged data.
            content = json.dumps({key: value for key, value in payload.items() if key != 'at'}, sort_keys=True)
            if content != previous:
                await ws.send_json(payload)
                previous = content
            try:
                await asyncio.wait_for(ws.receive_text(), timeout=15)
            except asyncio.TimeoutError:
                pass
    except HTTPException:
        await ws.close(code=1013)
    except (WebSocketDisconnect, RuntimeError):
        return


@router.get('/ping')
async def ping():
    return {'ok': True, 'api': 1}


@router.get('/v1/series')
async def series(range: str = Query('1h'), metric: str | None = Query(None)):
    if range not in RANGES:
        raise HTTPException(400, 'range must be 10m, 1h, 24h, 7d, 30d or 90d')
    try:
        return await async_cached(range, metric)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


def ingest(body):
    if not isinstance(body, dict) or set(body) != {'spans'} or not isinstance(body['spans'], list) or not 1 <= len(body['spans']) <= 200:
        raise ValueError('expected {spans: [1..200 span objects]}')
    _, definitions, store, root = services()
    turns = importlib.import_module(pkg().__name__+'.turn_stages')
    allowed = {d['id'] for d in definitions.registry(root) if d['kind'] == 'span'} | turns.METRICS
    spans = importlib.import_module(pkg().__name__+'.spans')
    validated = [spans.validate_span(sample) for sample in body['spans']]
    if any(s['metric'] not in allowed for s in validated):
        raise ValueError('unknown or non-span metric')
    if any(s['metric'] in turns.METRICS and not turns.valid(s) for s in validated):
        raise ValueError('invalid turn stage')
    normalized = spans.append_batch(validated, root=root)
    exporter = importlib.import_module(pkg().__name__+'.exporter')
    # Metric observations come only from rows this call newly stored, so
    # replays through /v1/spans, OTLP or the journal never double count.
    accepted, accepted_turns = [], []
    inserted = store.ingest([s for s in normalized if s['metric'] not in turns.METRICS], accepted=accepted)
    inserted += turns.ingest(store, normalized, time.time(), accepted_turns)
    invalidate_cache()
    exporter.enqueue(normalized)
    exporter.export_accepted(store, accepted, accepted_turns)
    return {'ok': True, 'accepted': len(normalized), 'inserted': inserted}


@router.post('/v1/watch')
async def add_watch(request: Request):
    # Same dashboard authentication boundary as spans. Reject oversized or
    # malformed requests before opening files or publishing instrumentation.
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 4096:
            raise HTTPException(400, 'definition too large')
    try:
        body = json.loads(raw)
        if not isinstance(body, dict) or set(body) != {'definition'}:
            raise ValueError('expected {definition: {...}}')
        def apply():
            sampler, _, _, root = services()
            watch = importlib.import_module(pkg().__name__+'.watch')
            result = watch.add(root, body['definition'])
            invalidate_cache()
            return result
        return await asyncio.to_thread(apply)
    except (ValueError, TypeError, RecursionError) as error:
        raise HTTPException(400, str(error)) from error
    except Exception as error:
        # No internal error text or credentials in a public response. A retry
        # uses the same instrumentation idempotency key if publication was uncertain.
        raise HTTPException(503, 'Add could not finish; retry the same definition') from error


@router.post('/v1/spans')
async def post_spans(request: Request):
    return await read_spans(request)


@router.post('/v1/otlp/traces')
async def post_otlp(request: Request):
    return await read_spans(request, otlp=True)


@router.get('/v1/metrics')
async def metrics():
    def read():
        _, definitions, store, root = services()
        module = importlib.import_module(pkg().__name__+'.prometheus')
        return module.render(store, definitions.registry(root))
    from fastapi.responses import Response
    return Response(await asyncio.to_thread(read), media_type='text/plain; version=0.0.4')


async def read_spans(request, otlp=False):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            raise HTTPException(400, 'span batch too large')
    try:
        import json
        body = json.loads(raw)
        if otlp:
            bridge = importlib.import_module(pkg().__name__+'.otel')
            body = {'spans': bridge.from_otlp(body)}
        return await asyncio.to_thread(ingest, body)
    except (ValueError, TypeError, RecursionError) as error:
        raise HTTPException(400, str(error)) from error
