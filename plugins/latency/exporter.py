"""Opt-in OTLP/HTTP exporter: bounded, lossy, no retry, never on the request path.

Spans go to ``latency.otlp_export_url``; histogram metrics go to the sibling
``.../v1/metrics`` endpoint when that URL ends in ``/v1/traces``. An optional
``latency.otlp_export_token_file`` is read by the worker for every request and
sent as ``Authorization: Bearer``; the token is never logged or cached.
"""
import bisect
from typing import Any
import json
import math
import os
import queue
import re
import stat
import threading
import time
import uuid
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from .otel import to_otlp

MAX_PAYLOAD = 256 * 1024
CHUNK_TARGET = 200 * 1024
MAX_SERIES = 512
MAX_TOKEN_BYTES = 4096
_TOKEN = re.compile(r'[\x21-\x7e]{1,2048}\Z')

_queue = queue.Queue(maxsize=32)
_lock = threading.Lock()
_worker = None


def _bounds():
    # Geometric edges, ratio 1.04, 0.1 ms .. ~11.6 days (seconds). Linear
    # interpolation inside one bucket errs by less than 4%; the Ledger's own
    # log buckets add at most 0.5%, so p50/p90 agree within 5%.
    edges, value = [], 1e-4
    while value < 1e6:
        edge = float('%.5g' % value)
        if not edges or edge > edges[-1]:
            edges.append(edge)
        value *= 1.04
    return edges


BOUNDS = _bounds()
_state: dict[Any, Any] = {}
_instance = uuid.uuid4().hex
_started = time.time_ns()


def configured_url():
    try:
        from hermes_cli.config import load_config
        value = (load_config().get('latency') or {}).get('otlp_export_url', '')
    except Exception:
        return ''
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 for c in value):
        return ''
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            return ''
        # Accessing port also rejects malformed/out-of-range authorities.
        parsed.port
    except ValueError:
        return ''
    return value


def configured_token_file():
    """'' when unset; None when set but unusable (export is then refused)."""
    try:
        from hermes_cli.config import load_config
        value = (load_config().get('latency') or {}).get('otlp_export_token_file', '')
    except Exception:
        return None
    if value in ('', None):
        return ''
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return None
    path = os.path.expanduser(value)
    return path if os.path.isabs(path) else None


def read_token(path):
    """Bounded, fail-closed read of one bearer token; None when unusable."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            raw = os.read(fd, MAX_TOKEN_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_TOKEN_BYTES:
            return None
        token = raw.decode('ascii').strip()
        return token if _TOKEN.fullmatch(token) else None
    except (OSError, UnicodeError, ValueError):
        return None


def metrics_url(url):
    """Sibling OTLP metrics endpoint, or '' when the traces URL has no known shape."""
    parsed = urlsplit(url)
    if not parsed.path.endswith('/v1/traces'):
        return ''
    path = parsed.path[:-len('traces')] + 'metrics'
    # VictoriaTraces has /insert; single-node VictoriaMetrics does not.
    if path == '/insert/opentelemetry/v1/metrics':
        path = '/opentelemetry/v1/metrics'
        if parsed.hostname in ('127.0.0.1', 'localhost') and parsed.port == 10428:
            # The hub's pre-existing local traces exporter bypasses vmauth.
            parsed = parsed._replace(netloc=parsed.hostname + ':8428')
    return urlunsplit(parsed._replace(path=path))


class NoRedirect(HTTPRedirectHandler):
    # Do not let a configured collector redirect private identifiers elsewhere.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _run():
    opener = build_opener(ProxyHandler({}), NoRedirect)
    while True:
        url, body, token_file = _queue.get()
        try:
            headers = {'Content-Type': 'application/json'}
            if urlsplit(url).path.endswith('/v1/metrics'):
                from .otlp_metrics import encode
                body = encode(json.loads(body))
                headers['Content-Type'] = 'application/x-protobuf'
            if token_file:
                token = read_token(token_file)
                if token is None:
                    continue  # never fall back to unauthenticated export
                headers['Authorization'] = 'Bearer ' + token
            request = Request(url, data=body, headers=headers, method='POST')
            with opener.open(request, timeout=2) as response:
                response.read(1024)
        except Exception as error:
            close = getattr(error, 'close', None)  # HTTPError owns the socket
            if callable(close):
                close()
            # no payload, URL, error string or credentials in logs
        finally:
            _queue.task_done()


def enqueue(samples):
    # Export is optional and lossy, including serialization/thread startup faults.
    # No exporter exception may escape after the caller commits ingestion.
    try:
        return _enqueue(samples)
    except Exception:
        return False


def _target():
    url = configured_url()
    if not url:
        return None
    token_file = configured_token_file()
    if token_file is None:
        return None
    return url, token_file


def _submit(url, payload, token_file):
    global _worker
    if len(payload) > MAX_PAYLOAD:
        return False
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run, name='latency-otlp', daemon=True)
            _worker.start()
    try:
        _queue.put_nowait((url, payload, token_file))
        return True
    except queue.Full:
        return False


def _enqueue(samples):
    target = _target()
    if not target:
        return False
    url, token_file = target
    payload = json.dumps(to_otlp(samples), separators=(',', ':'), allow_nan=False).encode()
    return _submit(url, payload, token_file)


# ---- histogram metrics -----------------------------------------------------

def _observe(name, labels, seconds):
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not math.isfinite(seconds) or seconds < 0:
        return None
    key = (name, tuple(sorted(labels.items())))
    with _lock:
        series = _state.get(key)
        if series is None:
            if len(_state) >= MAX_SERIES:
                return None  # cardinality is bounded; excess series are lossy
            series = _state[key] = dict(counts=[0] * (len(BOUNDS) + 1), count=0, sum=0.0)
        # OTLP buckets are (lower, upper]: a value on an edge belongs below it.
        series['counts'][bisect.bisect_left(BOUNDS, seconds)] += 1
        series['count'] += 1
        series['sum'] += seconds
    return key


def _point(key, at):
    with _lock:
        series = _state[key]
        counts, count, total = list(series['counts']), series['count'], series['sum']
    return dict(attributes=[{'key': k, 'value': {'stringValue': v}} for k, v in key[1]],
                startTimeUnixNano=str(_started), timeUnixNano=str(at), count=str(count), sum=total,
                bucketCounts=[str(n) for n in counts], explicitBounds=BOUNDS)


def _payloads(keys):
    # Cumulative series: a dropped batch is repaired by the next one touching
    # the series, so the no-retry exporter needs no replay buffer.
    at = time.time_ns()
    chunks, current, size = [], [], 0
    for key in sorted(keys):
        point = _point(key, at)
        length = len(json.dumps(point, separators=(',', ':'), allow_nan=False))
        if current and size + length > CHUNK_TARGET:
            chunks.append(current)
            current, size = [], 0
        current.append((key[0], point))
        size += length + 1
    if current:
        chunks.append(current)
    resource = {'attributes': [{'key': 'service.name', 'value': {'stringValue': 'hermes-latency'}},
                               {'key': 'service.instance.id', 'value': {'stringValue': _instance}}]}
    for chunk in chunks:
        metrics = []
        for name in ('hermes_latency_seconds', 'hermes_turn_stage_seconds'):
            rows = [point for metric, point in chunk if metric == name]
            if rows:
                metrics.append({'name': name, 'unit': 's',
                                'histogram': {'aggregationTemporality': 2, 'dataPoints': rows}})
        yield json.dumps({'resourceMetrics': [{'resource': resource, 'scopeMetrics': [
            {'scope': {'name': 'hermes-latency'}, 'metrics': metrics}]}]},
            separators=(',', ':'), allow_nan=False).encode()


def export_metrics(latency_samples=(), stage_observations=()):
    """Best-effort OTLP histogram export of *newly accepted* observations only."""
    try:
        target = _target()
        endpoint = metrics_url(target[0]) if target else ''
        if not target or not endpoint:
            return False
        touched = set()
        for sample in latency_samples:
            key = _observe('hermes_latency_seconds', {'metric': str(sample['metric']), 'host': str(sample['host'])},
                           sample['dur_ms'] / 1000)
            if key:
                touched.add(key)
        for stage, host, seconds in stage_observations:
            key = _observe('hermes_turn_stage_seconds', {'stage': stage, 'host': host}, seconds)
            if key:
                touched.add(key)
        sent = False
        for payload in _payloads(touched):
            sent = _submit(endpoint, payload, target[1]) or sent
        return sent
    except Exception:
        return False


def export_accepted(store, samples=(), turns=()):
    """Export histogram observations for rows a store call newly accepted.

    Replayed identities are ignored by the store, so retries, journal rescans
    and the HTTP/journal double door can never add an observation twice.
    """
    try:
        observed = []
        if turns:
            from . import turn_stages
            observed = turn_stages.new_stage_observations(store, turns)
        if samples or observed:
            return export_metrics(latency_samples=samples, stage_observations=observed)
    except Exception:
        pass
    return False


def ingest(store, samples, *args):
    """store.ingest() plus metric export of exactly the newly inserted samples."""
    accepted = []
    inserted = store.ingest(samples, *args, accepted=accepted)
    export_accepted(store, accepted)
    return inserted


def ingest_turns(store, samples, now):
    """turn_stages.ingest() plus stage-histogram export of newly measurable stages."""
    from . import turn_stages
    accepted = []
    inserted = turn_stages.ingest(store, samples, now, accepted)
    export_accepted(store, turns=accepted)
    return inserted
