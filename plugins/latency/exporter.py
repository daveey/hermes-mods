"""Opt-in OTLP/HTTP exporter: bounded, lossy, no retry, never on the request path.

Spans go to ``latency.otlp_export_url``; histogram metrics go to the sibling
``.../v1/metrics`` endpoint when that URL ends in ``/v1/traces``. An optional
``latency.otlp_export_token_file`` is read by the worker for every request and
sent as ``Authorization: Bearer``; the token is never logged or cached.
"""
import json
import logging
import os
import queue
import re
import stat
import threading
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

from .otel import to_otlp

MAX_PAYLOAD = 256 * 1024
CHUNK_TARGET = 200 * 1024
MAX_TOKEN_BYTES = 4096
# Shared state is best effort: opening it may not wait for another writer.
STATE_TIMEOUT = 0.25
_LOG = logging.getLogger(__name__)
_TOKEN = re.compile(r'[\x21-\x7e]{1,2048}\Z')

_queue = queue.Queue(maxsize=32)
_lock = threading.Lock()
_worker = None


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


def configured_state_file():
    """Optional stable host-wide histogram DB; invalid settings refuse export."""
    try:
        from hermes_cli.config import load_config
        value = (load_config().get('latency') or {}).get('otlp_export_state_file', '')
    except ImportError:
        return ''  # no-core callers already supply their explicit ledger store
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


def _receiver_clock_allows(opener, url, headers, envelope):
    """One authenticated HEAD, no retry/cache; refuse unsafe delivery stamps.

    A stable producer clock is not necessarily UTC. Check against the receiver
    BEFORE ingestion, so a future sample cannot resurrect a day later. Permit
    at most 120s queue age and 5s forward skew (HTTP Date has second precision).
    The configured receiver/proxy must supply its trustworthy UTC Date.
    """
    before = time.monotonic()
    clock_headers = {k: v for k, v in headers.items() if k == 'Authorization'}
    with opener.open(Request(url, headers=clock_headers, method='HEAD'), timeout=2) as response:
        dates = response.headers.get_all('Date', [])
        if response.status != 200 or len(dates) != 1:
            return False
        date = dates[0]
        if ',' not in date or date.count(',') != 1:
            return False
        stamp = parsedate_to_datetime(date)
        if stamp.tzinfo is None:
            return False
        receiver_now = stamp.timestamp()
    if time.monotonic() - before > 2.5:
        return False
    stamps = []
    for resource in envelope['resourceMetrics']:
        for scope in resource['scopeMetrics']:
            for metric in scope['metrics']:
                kind = next(k for k in ('gauge', 'histogram', 'exponentialHistogram') if k in metric)
                stamps.extend(int(p['timeUnixNano']) / 1e9 for p in metric[kind]['dataPoints'])
    return bool(stamps) and all(receiver_now - 120 <= at <= receiver_now + 5 for at in stamps)


def _run():
    opener = build_opener(ProxyHandler({}), NoRedirect)
    while True:
        url, body, token_file = _queue.get()
        try:
            headers = {'Content-Type': 'application/json'}
            if token_file:
                token = read_token(token_file)
                if token is None:
                    continue  # never fall back to unauthenticated export
                headers['Authorization'] = 'Bearer ' + token
            if urlsplit(url).path.endswith('/v1/metrics'):
                from .otlp_metrics import encode
                envelope = json.loads(body)  # no unchecked pre-encoded bypass
                if not _receiver_clock_allows(opener, url, headers, envelope):
                    _LOG.warning('metric delivery refused: receiver clock unavailable or timestamp outside freshness bounds')
                    continue
                body = encode(envelope)
                headers['Content-Type'] = 'application/x-protobuf'
            request = Request(url, data=body, headers=headers, method='POST')
            with opener.open(request, timeout=2) as response:
                response.read(1024)
        except Exception as error:
            _LOG.warning('OTLP delivery failed; snapshot discarded without retry')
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

def _payloads(snapshot):
    origin, points = snapshot
    from .histogram import DROP_GAUGES
    gauge_names = {name for _, name in DROP_GAUGES}
    gauges = [(n, p) for n, p in points if n in gauge_names]
    chunks, current, size = [], [], 0
    for name, point in points:
        if name in gauge_names:
            continue
        length = len(json.dumps(point, separators=(',', ':'), allow_nan=False))
        if current and size + length > CHUNK_TARGET:
            chunks.append(current)
            current, size = [], 0
        current.append((name, point))
        size += length + 1
    if current or not chunks:
        chunks.append(current)  # drop gauges are sent even for an empty snapshot
    resource = {'attributes': [{'key': 'service.name', 'value': {'stringValue': 'hermes-latency'}},
                               {'key': 'service.instance.id', 'value': {'stringValue': origin}}]}
    for chunk in chunks:
        metrics = []
        for name in ('hermes_latency_seconds', 'hermes_turn_stage_seconds'):
            rows = [point for metric, point in chunk if metric == name]
            if rows:
                metrics.append({'name': name, 'unit': 's',
                                'exponentialHistogram': {'aggregationTemporality': 2, 'dataPoints': rows}})
        # Every independently lossy request carries its own censoring status.
        # Losing the first chunk must not leave later buckets gated by old zeros.
        for _, name in DROP_GAUGES:
            metrics.append({'name': name, 'gauge': {'dataPoints': [p for n, p in gauges if n == name]}})
        yield json.dumps({'resourceMetrics': [{'resource': resource, 'scopeMetrics': [
            {'scope': {'name': 'hermes-latency'}, 'metrics': metrics}]}]},
            separators=(',', ':'), allow_nan=False).encode()


def export_metrics(latency_samples=(), stage_observations=(), *, store=None, aggregation_store=None):
    """Accumulate newly accepted observations; export all persistent counters."""
    try:
        target = _target()
        endpoint = metrics_url(target[0]) if target else ''
        if not target or not endpoint:
            return False
        if store is None:
            return False  # no in-memory fallback: independent counters would collide
        observations = []
        for sample in latency_samples:
            observations.append(('hermes_latency_seconds',
                                 {'metric': str(sample['metric']), 'host': str(sample['host'])},
                                 sample['dur_ms'] / 1000))
        for stage, host, seconds in stage_observations:
            observations.append(('hermes_turn_stage_seconds', {'stage': stage, 'host': host}, seconds))
        # Run homes can be ephemeral. A configured host-wide state file keeps
        # cumulative identities/admission stable across runs and profiles, without
        # giving agents credentials to a central database.
        path = configured_state_file()
        if path is None:
            return False
        if aggregation_store is not None:
            store = aggregation_store
        elif path:
            from .store import Store
            store = Store(path, timeout=STATE_TIMEOUT)
        snapshot = store.observe_export_histograms(observations)
        sent = False
        for payload in _payloads(snapshot):
            sent = _submit(endpoint, payload, target[1]) or sent
        return sent
    except Exception:
        return False


def export_canonical(store, now):
    """Explicit authoritative-Ledger publisher; never redirected to counter state."""
    try:
        from hermes_cli.config import load_config
        if (load_config().get('latency') or {}).get('otlp_export_ledger_window') is not True:
            return False
        target = _target()
        endpoint = metrics_url(target[0]) if target else ''
        if not endpoint:
            return False
        from . import canonical
        until = int(now // 60) * 60
        body = json.dumps(canonical.payload(canonical.snapshot(store, until, now)), ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
        # One bounded queue item per complete snapshot; no partial chunk success.
        return _submit(endpoint, body, target[1])
    except Exception:
        return False


def export_accepted(store, samples=(), turns=()):
    """Export histogram observations for rows a store call newly accepted.

    Replayed identities are ignored by the store, so retries, journal rescans
    and the HTTP/journal double door can never add an observation twice.
    """
    try:
        # No claims when export is disabled. The aggregation domain owns replay
        # identities as well as counters, including copied cross-home journals.
        if not _target():
            return False
        path = configured_state_file()
        if path is None:
            return False
        aggregation = store
        if path:
            from .store import Store
            aggregation = Store(path, timeout=STATE_TIMEOUT)
        from . import histogram
        persisted = aggregation.meta_get(histogram.METADATA_NAME)
        if persisted is not None and persisted.get('version') != histogram.VERSION:
            _LOG.warning('legacy histogram export refused before replay claims; state preserved')
            return False
        samples = aggregation.claim_export_samples(samples)
        observed = []
        if turns:
            from . import turn_stages
            observed = turn_stages.new_stage_observations(store, turns, claim_store=aggregation)
        if samples or observed:
            return export_metrics(latency_samples=samples, stage_observations=observed,
                                  store=store, aggregation_store=aggregation)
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
