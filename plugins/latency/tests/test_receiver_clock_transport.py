"""Receiver-clock admission, through the actual bounded worker and actual VM.

Date is receiver UTC, not the deliberately patched producer clock. No historical
fixture bypass is used in these tests.
"""
import copy
import importlib
import json
import logging
import queue
import time
from pathlib import Path
from email.utils import formatdate
from http.client import HTTPMessage
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from test_canonical import canonical, UNTIL
from test_canonical_vm import BINARY, receiver, query
from test_histogram_state import histogram, exporter


def date_headers(value):
    headers = HTTPMessage()
    if value:
        headers['Date'] = value
    return headers


def submit(base, body):
    assert exporter._submit(base + '/opentelemetry/v1/metrics', body, '')
    exporter._queue.join()
    import urllib.request
    urllib.request.urlopen(base + '/internal/force_flush').close()


@pytest.mark.skipif(not BINARY or not Path(BINARY).is_file(), reason='real VM binary not configured')
def test_future_and_past_snapshots_never_enter_receiver_even_after_their_stamp():
    with receiver() as base:
        now = int(time.time())
        for offset in (86400, -86400, 3540):
            at = now + offset
            with patch.object(histogram.time, 'time_ns', return_value=at * 10**9):
                _, snap = histogram.update(None, [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.5)] * 700)
            for body in exporter._payloads(snap):
                submit(base, body)
            assert query(base, 'hermes_turn_stage_seconds_count', at + 1) == []
            end = at // 60 * 60
            _, canonical_snap = canonical.update(None, [('m', 'h', 1, 700)], 0, end, at)
            # Queue the same JSON envelope the canonical publisher uses.
            submit(base, json.dumps(canonical.payload(canonical_snap)).encode())
            assert query(base, 'hermes_ledger_window_count', at + 1) == []
        end = now // 60 * 60
        _, snap = canonical.update(None, [('m', 'h', 1, 3)], 0, end, now)
        submit(base, json.dumps(canonical.payload(snap)).encode())
        assert float(query(base, 'hermes_ledger_window_count', now + 1)[0]['value'][1]) == 3
        with patch.object(histogram.time, 'time_ns', return_value=now * 10**9):
            _, snap = histogram.update(None, [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.5)] * 5)
        for body in exporter._payloads(snap):
            submit(base, body)
        assert float(query(base, 'hermes_turn_stage_seconds_count', now + 1)[0]['value'][1]) == 5


@pytest.mark.skipif(not BINARY or not Path(BINARY).is_file(), reason='real VM binary not configured')
def test_stable_wrong_clock_then_empty_correction_keeps_same_origins_without_future_poison():
    with receiver() as base:
        now = int(time.time())
        arrival_raw, ledger_raw, origins = None, None, None
        future_stamps = []
        for minute in range(81):
            correct = now - 4800 + minute * 60
            wrong = 1 <= minute < 60
            observed = correct + 86400 if wrong else correct
            observations = [] if minute == 60 else [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.5)] * 5
            with patch.object(histogram.time, 'time_ns', return_value=observed * 10**9), patch.object(histogram.time, 'monotonic', return_value=minute * 60):
                arrival_raw, arrival = histogram.update(arrival_raw, observations)
                ledger_raw, ledger = canonical.update(ledger_raw, [('m', 'h', 1, 700 if wrong else 3)], 0, observed // 60 * 60, observed)
            origins = origins or (arrival[0], ledger[0])
            assert (arrival[0], ledger[0]) == origins
            if wrong and json.loads(arrival_raw).get('clock_reanchors'):
                future_stamps.append(json.loads(arrival_raw)['at'] / 1000)
            for body in exporter._payloads(arrival):
                submit(base, body)
            submit(base, json.dumps(canonical.payload(ledger)).encode())
        assert future_stamps, 'exercise actual accepted-wrong-clock source state'
        assert json.loads(arrival_raw)['clock_reanchors'] == 2
        for stamp in (future_stamps[0], future_stamps[len(future_stamps) // 2], future_stamps[-1]):
            for offset in (3, 30):
                assert query(base, 'hermes_turn_stage_seconds_count', stamp + offset) == []
                assert query(base, 'hermes_ledger_window_count', stamp + offset) == []
        assert float(query(base, 'hermes_ledger_window_count', now + 1)[0]['value'][1]) == 3


@pytest.mark.parametrize('age,allowed', [(-121, False), (-120, True), (5, True), (6, False), (3540, False)])
def test_receiver_clock_bounds_and_authenticated_no_retry_head(age, allowed):
    stamp = 1800000000
    calls = []
    class Response:
        status = 200
        headers = date_headers(formatdate(stamp, usegmt=True))
        def __enter__(self): return self
        def __exit__(self, *args): pass
    def open_(request, timeout):
        calls.append(request)
        assert timeout == 2
        assert request.get_method() == 'HEAD'
        assert request.get_header('Authorization') == 'Bearer test-token'
        assert request.get_header('Content-type') is None
        return Response()
    envelope = {'resourceMetrics': [{'scopeMetrics': [{'metrics': [{'gauge': {'dataPoints': [{'timeUnixNano': str((stamp + age) * 10**9)}]}}]}]}]}
    assert exporter._receiver_clock_allows(SimpleNamespace(open=open_), 'http://example.com/v1/metrics',
        {'Authorization': 'Bearer test-token', 'Content-Type': 'application/json'}, envelope) is allowed
    assert len(calls) == 1


# ---- refusal matrix: unit (_receiver_clock_allows) and actual worker (_run) ----

RECEIVER = 1800000000
URL = 'http://example.com/v1/metrics'
GOOD = RECEIVER - 10
BOUNDARY = (RECEIVER - 120, RECEIVER + 5)    # inclusive edges the receiver admits
BAD = (RECEIVER - 121, RECEIVER + 6)         # one second outside each edge


class Clock:
    def __init__(self):
        self.now = 1000.0
    def monotonic(self):
        return self.now


class Response:
    def __init__(self, status=200, dates=(), body=b''):
        self.status = status
        self.headers = HTTPMessage()
        for value in dates:
            self.headers['Date'] = value  # HTTPMessage keeps separate headers
        self.body = body
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, size=-1): return self.body[:size]


class FakeOpener:
    """Scripted receiver: HEAD answers with the given status/Date after `rtt` fake seconds."""
    def __init__(self, clock, *, status=200, dates=None, rtt=0.0):
        self.clock, self.status, self.rtt = clock, status, rtt
        self.dates = [formatdate(RECEIVER, usegmt=True)] if dates is None else dates
        self.requests = []
    def open(self, request, timeout=None):
        self.requests.append(request)
        if request.get_method() == 'HEAD':
            self.clock.now += self.rtt
            return Response(self.status, self.dates)
        return Response(200, [])
    @property
    def heads(self):
        return [r for r in self.requests if r.get_method() == 'HEAD']
    @property
    def posts(self):
        return [r for r in self.requests if r.get_method() == 'POST']


def at_nano(at):
    return {'timeUnixNano': str(int(at * 10**9))}


def gauge(*stamps):
    return {'name': 'g', 'gauge': {'dataPoints': [at_nano(a) for a in stamps]}}


def exponential(*stamps):
    return {'name': 'e', 'exponentialHistogram': {'dataPoints': [at_nano(a) for a in stamps]}}


def explicit(*stamps):
    return {'name': 'h', 'histogram': {'dataPoints': [at_nano(a) for a in stamps]}}


def envelope(*scopes, resources=None):
    """One resource with one scope per metric-list, unless whole resources are given."""
    if resources is None:
        resources = [[list(scope) for scope in scopes]]
    return {'resourceMetrics': [{'scopeMetrics': [{'metrics': metrics} for metrics in scopes_]}
                                for scopes_ in resources]}


def stamps_of(body):
    return [int(p['timeUnixNano']) / 1e9 for r in body['resourceMetrics'] for s in r['scopeMetrics']
            for m in s['metrics'] for kind in ('gauge', 'histogram', 'exponentialHistogram') if kind in m
            for p in m[kind]['dataPoints']]


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(exporter, 'time', SimpleNamespace(monotonic=fake.monotonic))
    return fake


def allows(clock, envelope_, **kwargs):
    opener = FakeOpener(clock, **kwargs)
    result = exporter._receiver_clock_allows(opener, URL, {'Authorization': 'Bearer t'}, envelope_)
    assert len(opener.heads) == 1 and len(opener.requests) == 1  # exactly one probe, never a POST
    return result


class Stop(BaseException):
    """Escapes _run's `except Exception`; raised by the test-local queue when drained."""


class OneShotQueue(queue.Queue):
    def get(self, block=True, timeout=None):
        try:
            return super().get(block=False)
        except queue.Empty:
            raise Stop from None


@pytest.fixture
def worker(monkeypatch, clock, caplog):
    """Run the actual synchronous _run against a private queue and scripted opener.

    The module's global queue/worker are replaced, so no thread starts, nothing
    can block, and nothing reaches the network.
    """
    local = OneShotQueue(maxsize=32)
    monkeypatch.setattr(exporter, '_queue', local)
    monkeypatch.setattr(exporter, '_worker', SimpleNamespace(is_alive=lambda: True))
    caplog.set_level(logging.WARNING, logger=exporter._LOG.name)

    def run(opener, body, url=URL):
        monkeypatch.setattr(exporter, 'build_opener', lambda *args, **kwargs: opener)
        local.put_nowait((url, body, ''))
        with pytest.raises(Stop):
            exporter._run()
        assert local.unfinished_tasks == 0  # task_done ran: join() could never hang
        return [r for r in caplog.records if r.levelno >= logging.WARNING and r.name == exporter._LOG.name]
    return run


def as_body(envelope_):
    return json.dumps(envelope_, separators=(',', ':')).encode()


GOOD_ENVELOPE = envelope([gauge(GOOD)])
DATE = formatdate(RECEIVER, usegmt=True)

DATE_REFUSALS = {
    'missing': [],
    'empty': [''],
    'invalid': ['invalid'],
    'naive-no-zone': [DATE.removesuffix(' GMT')],
    'naive-minus-zero': [formatdate(RECEIVER)],  # RFC 2822 "-0000": unknown zone, parses naive
    'no-comma': [DATE.split(', ', 1)[1]],
    'comma-joined': [DATE + ', ' + DATE],
    'comma-joined-conflicting': [DATE + ', ' + formatdate(RECEIVER - 86400, usegmt=True)],
    # Each still parses to an aware UTC datetime, so only the one-comma rule refuses it.
    'extra-comma-after-weekday': [DATE.replace(', ', ',, ', 1)],
    'extra-comma-before-zone': [DATE.replace(' GMT', ', GMT')],
    'trailing-comma': [DATE + ' ,'],
    'two-headers': [DATE, DATE],
    'two-headers-conflicting': [DATE, formatdate(RECEIVER - 86400, usegmt=True)],
}


def test_refusal_cases_have_in_range_point_so_only_the_defect_can_refuse(clock):
    # Guard against vacuity: the envelope is non-empty, in range, and a clean Date admits it.
    assert stamps_of(GOOD_ENVELOPE) and all(BOUNDARY[0] <= at <= BOUNDARY[1] for at in stamps_of(GOOD_ENVELOPE))
    assert allows(clock, GOOD_ENVELOPE, dates=[DATE]) is True


@pytest.mark.parametrize('dates', DATE_REFUSALS.values(), ids=DATE_REFUSALS)
def test_receiver_clock_missing_naive_ambiguous_date_refused(clock, dates):
    assert allows(clock, GOOD_ENVELOPE, dates=dates) is False


@pytest.mark.parametrize('status', [201, 202, 204, 206, 301, 404, 500, 503])
def test_receiver_clock_non_200_refused_despite_valid_date_and_point(clock, status):
    assert allows(clock, GOOD_ENVELOPE, status=status, dates=[DATE]) is False


@pytest.mark.parametrize('rtt,allowed', [(0.0, True), (2.4, True), (2.5, True), (2.51, False), (10.0, False)])
def test_receiver_clock_round_trip_over_two_and_a_half_seconds_refused(clock, rtt, allowed):
    assert allows(clock, GOOD_ENVELOPE, dates=[DATE], rtt=rtt) is allowed


@pytest.mark.parametrize('body', [
    {'resourceMetrics': []},
    {'resourceMetrics': [{'scopeMetrics': []}]},
    {'resourceMetrics': [{'scopeMetrics': [{'metrics': []}]}]},
    envelope([gauge()]),
    envelope([gauge(), exponential(), explicit()]),
], ids=['no-resources', 'no-scopes', 'no-metrics', 'no-points', 'no-points-every-kind'])
def test_receiver_clock_empty_envelope_refused(clock, body):
    assert stamps_of(body) == []
    assert allows(clock, body, dates=[DATE]) is False


def mixed_cases():
    cases = {}
    for label, bad in zip(('stale', 'future'), BAD):
        cases[f'{label}-only-point'] = envelope([gauge(bad)])
        cases[f'{label}-first-point'] = envelope([gauge(bad, GOOD, GOOD)])
        cases[f'{label}-second-point'] = envelope([gauge(GOOD, bad)])
        cases[f'{label}-last-of-many-points'] = envelope([gauge(GOOD, GOOD, GOOD, GOOD, bad)])
        cases[f'{label}-later-gauge-metric'] = envelope([gauge(GOOD), gauge(bad)])
        cases[f'{label}-exponential-after-gauge'] = envelope([gauge(GOOD), exponential(bad)])
        cases[f'{label}-explicit-after-gauge'] = envelope([gauge(GOOD), explicit(bad)])
        cases[f'{label}-explicit-after-exponential'] = envelope([exponential(GOOD), explicit(bad)])
        cases[f'{label}-second-point-of-second-family'] = envelope([gauge(GOOD), exponential(GOOD, bad)])
        cases[f'{label}-gauge-after-histograms'] = envelope([exponential(GOOD), explicit(GOOD), gauge(bad)])
        cases[f'{label}-first-metric'] = envelope([gauge(bad), gauge(GOOD)])
        cases[f'{label}-first-scope'] = envelope([exponential(bad)], [gauge(GOOD)])
        cases[f'{label}-first-resource'] = envelope(resources=[[[explicit(bad)]], [[gauge(GOOD)]]])
        cases[f'{label}-later-scope'] = envelope([gauge(GOOD)], [gauge(GOOD), exponential(bad)])
        cases[f'{label}-later-resource'] = envelope(resources=[[[gauge(GOOD)]], [[exponential(GOOD)], [explicit(GOOD, bad)]]])
    return cases


MIXED = mixed_cases()


def test_mixed_cases_are_otherwise_valid_and_each_has_one_bad_stamp(clock):
    for name, body in MIXED.items():
        bad = [at for at in stamps_of(body) if not BOUNDARY[0] <= at <= BOUNDARY[1]]
        assert len(bad) == 1 and len(stamps_of(body)) >= 1, name
        # Same shape with the bad stamp moved into range is admitted.
        repaired = copy.deepcopy(body)
        for resource in repaired['resourceMetrics']:
            for scope in resource['scopeMetrics']:
                for metric in scope['metrics']:
                    for kind in ('gauge', 'histogram', 'exponentialHistogram'):
                        for point in metric.get(kind, {}).get('dataPoints', []):
                            point['timeUnixNano'] = str(GOOD * 10**9)
        assert allows(clock, repaired, dates=[DATE]) is True, name


@pytest.mark.parametrize('body', MIXED.values(), ids=MIXED)
def test_receiver_clock_requires_every_point_in_every_family_in_range(clock, body):
    assert allows(clock, body, dates=[DATE]) is False


def test_receiver_clock_all_kinds_all_points_at_window_edges_admitted(clock):
    low, high = BOUNDARY
    body = envelope([gauge(low, GOOD, high), exponential(low, high), explicit(high, low)],
                    [gauge(high), exponential(low)])
    assert len(stamps_of(body)) == 9
    assert allows(clock, body, dates=[DATE]) is True


# Through the actual worker: refusals never POST, never reach VM, and warn once.

def test_production_opener_never_follows_clock_redirect(monkeypatch, caplog):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args): pass
        def do_HEAD(self):
            requests.append(('HEAD', self.path))
            self.send_response_only(301 if self.path == '/v1/metrics' else 200)
            if self.path == '/v1/metrics':
                self.send_header('Location', '/elsewhere')
            self.send_header('Date', DATE)
            self.send_header('Content-Length', '0')
            self.end_headers()
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            requests.append(('POST', self.path))
            self.send_response_only(200)
            self.send_header('Content-Length', '0')
            self.end_headers()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    local = OneShotQueue(maxsize=4)
    monkeypatch.setattr(exporter, '_queue', local)
    monkeypatch.setattr(exporter, '_worker', SimpleNamespace(is_alive=lambda: True))
    caplog.set_level(logging.WARNING, logger=exporter._LOG.name)
    try:
        local.put_nowait((f'http://127.0.0.1:{server.server_port}/v1/metrics',
                          as_body(real_payload(GOOD)), ''))
        with pytest.raises(Stop):
            exporter._run()  # Deliberately use the real production opener factory.
        assert requests == [('HEAD', '/v1/metrics')]
        assert [r.getMessage() for r in caplog.records if r.name == exporter._LOG.name] == [
            'OTLP delivery failed; snapshot discarded without retry']
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def refusal_cases():
    cases = {}
    for name, dates in DATE_REFUSALS.items():
        cases[f'date-{name}'] = dict(body=GOOD_ENVELOPE, dates=dates)
    for status in (204, 500):
        cases[f'status-{status}'] = dict(body=GOOD_ENVELOPE, status=status)
    cases['rtt-2.51'] = dict(body=GOOD_ENVELOPE, rtt=2.51)
    cases['empty-envelope'] = dict(body={'resourceMetrics': []})
    cases['empty-points'] = dict(body=envelope([gauge(), exponential(), explicit()]))
    for name, body in MIXED.items():
        cases[f'mixed-{name}'] = dict(body=body)
    return cases


REFUSALS = refusal_cases()


@pytest.mark.parametrize('case', REFUSALS.values(), ids=REFUSALS)
def test_worker_refusal_sends_no_post_and_logs_refusal_warning(clock, worker, case):
    opener = FakeOpener(clock, status=case.get('status', 200), dates=case.get('dates', [DATE]), rtt=case.get('rtt', 0.0))
    warnings = worker(opener, as_body(case['body']))
    assert len(opener.heads) == 1
    assert opener.posts == []
    assert [w.getMessage() for w in warnings] == [
        'metric delivery refused: receiver clock unavailable or timestamp outside freshness bounds']


@pytest.mark.parametrize('status,date,posts', [
    (200, DATE, True), (301, DATE, False), (401, DATE, False),
    (404, DATE, False), (500, DATE, False), (200, 'invalid, date', False),
])
def test_real_urllib_worker_http_errors_warn_once_without_post_or_retry(worker, status, date, posts):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from urllib.request import build_opener, ProxyHandler
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args): pass
        def do_HEAD(self):
            requests.append(('HEAD', b''))
            self.send_response_only(status)
            self.send_header('Date', date)
            if status == 301:
                self.send_header('Location', '/must-not-follow')
            self.send_header('Content-Length', '0')
            self.end_headers()
        def do_POST(self):
            requests.append(('POST', self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response_only(200)
            self.send_header('Content-Length', '0')
            self.end_headers()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        opener = build_opener(ProxyHandler({}), exporter.NoRedirect)
        payload = real_payload(GOOD)
        warnings = worker(opener, as_body(payload), url=f'http://127.0.0.1:{server.server_port}/v1/metrics')
        assert [method for method, _ in requests] == (['HEAD', 'POST'] if posts else ['HEAD'])
        if posts:
            assert requests[1][1] == protobuf_of(payload)
            assert warnings == []
        else:
            assert [r.getMessage() for r in warnings] == ['OTLP delivery failed; snapshot discarded without retry']
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


def protobuf_of(envelope_):
    return importlib.import_module(exporter.__package__ + '.otlp_metrics').encode(envelope_)


def real_payload(at):
    """First actual exporter JSON envelope for a histogram snapshot stamped at `at`."""
    with patch.object(histogram.time, 'time_ns', return_value=at * 10**9):
        _, snapshot = histogram.update(None, [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.5)] * 5)
    return json.loads(next(exporter._payloads(snapshot)))


@pytest.mark.parametrize('rtt', [0.0, 2.5])
def test_worker_admitted_snapshot_posts_exact_protobuf_without_warning(clock, worker, rtt):
    payload = real_payload(GOOD)
    assert stamps_of(payload) and all(BOUNDARY[0] <= at <= BOUNDARY[1] for at in stamps_of(payload))
    opener = FakeOpener(clock, dates=[DATE], rtt=rtt)
    assert worker(opener, as_body(payload)) == []
    assert len(opener.heads) == 1 and len(opener.posts) == 1
    post = opener.posts[0]
    assert post.get_header('Content-type') == 'application/x-protobuf'
    assert post.data == protobuf_of(payload)


PREENCODED = {
    'in-range-protobuf': lambda: protobuf_of(real_payload(GOOD)),
    'stale-protobuf': lambda: protobuf_of(real_payload(BAD[0])),
    'not-json': lambda: b'not json',
    'json-list': lambda: b'[]',
    'json-without-resource-metrics': lambda: b'{}',
    'empty-body': lambda: b'',
}


@pytest.mark.parametrize('make_body', PREENCODED.values(), ids=PREENCODED)
def test_worker_non_json_or_malformed_metrics_body_never_posts_and_warns(clock, worker, make_body):
    body = make_body()
    opener = FakeOpener(clock, dates=[DATE])
    warnings = worker(opener, body)
    assert opener.posts == []  # nothing pre-encoded or malformed bypasses admission
    if not body.lstrip().startswith((b'{', b'[')):
        assert opener.requests == []  # not even a clock probe: it is not a JSON envelope
    assert [w.levelno for w in warnings] == [logging.WARNING]
    assert warnings[0].getMessage() == 'OTLP delivery failed; snapshot discarded without retry'


def test_worker_trace_url_is_not_receiver_clock_gated(clock, worker):
    # Control: only /v1/metrics pays the HEAD probe; spans still POST directly.
    opener = FakeOpener(clock, dates=[])
    assert worker(opener, b'{"resourceSpans":[]}', url='http://example.com/v1/traces') == []
    assert [r.get_method() for r in opener.requests] == ['POST']


def test_separate_duplicate_http_date_headers_are_refused():
    from http.client import HTTPMessage
    headers = HTTPMessage()
    headers['Date'] = formatdate(1800000000, usegmt=True)
    headers['Date'] = formatdate(1800000000 - 86400, usegmt=True)
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
    response = Response()
    response.headers = headers
    envelope = {'resourceMetrics': [{'scopeMetrics': [{'metrics': [{'gauge': {'dataPoints': [{'timeUnixNano': str(1800000000 * 10**9)}]}}]}]}]}
    assert not exporter._receiver_clock_allows(SimpleNamespace(open=lambda *a, **k: response),
        'http://example.com/v1/metrics', {}, envelope)


def test_untrusted_backward_empty_tick_never_rewrites_history():
    with patch.object(histogram.time, 'time_ns', return_value=UNTIL * 10**9), patch.object(histogram.time, 'monotonic', return_value=10000):
        raw, _ = histogram.update(None, [('hermes_turn_stage_seconds', {'stage': 'work'}, 1)])
    with patch.object(histogram.time, 'time_ns', return_value=(UNTIL - 86400) * 10**9), patch.object(histogram.time, 'monotonic', return_value=10060):
        raw, _ = histogram.update(raw, [])
    assert json.loads(raw)['at'] >= UNTIL * 1000


def test_empty_reanchor_marks_clock_discontinuity():
    raw = None
    for minute in range(17):
        wall = UNTIL if minute == 0 else UNTIL + 7200 + minute * 60
        with patch.object(histogram.time, 'time_ns', return_value=wall * 10**9), patch.object(histogram.time, 'monotonic', return_value=minute * 60):
            raw, _ = histogram.update(raw, [])
    state = json.loads(raw)
    assert state['clock_reanchors'] == 1
    # Empty reanchor is one clock-failure event, explicitly not an observation.
    assert state['drops']['range'] == state['drops']['stage_range'] == 1


def test_candidate_agreement_negative_delta_reanchor_observations_and_counter():
    clock = importlib.import_module(canonical.__package__ + '.export_clock')
    state = {'clock_owner': 'h', 'clock_monotonic': 10000}
    with patch.object(clock.socket, 'gethostname', return_value='h'), patch.object(clock.time, 'monotonic', return_value=10060):
        assert not clock.assess(state, UNTIL + 86400, UNTIL)[0]
    with patch.object(clock.socket, 'gethostname', return_value='h'), patch.object(clock.time, 'monotonic', return_value=11020):
        assert not clock.assess(state, UNTIL + 86400 + 960 + 120, UNTIL)[0]
    # An older monotonic reading cannot agree, even within the 60s tolerance.
    with patch.object(clock.socket, 'gethostname', return_value='h'), patch.object(clock.time, 'monotonic', return_value=11019):
        clock.assess(state, UNTIL + 86400 + 960 + 120 - 1, UNTIL)
    assert state['clock_candidate']['mono'] == 11019
    raw = None
    for minute in range(17):
        wall = UNTIL if minute == 0 else UNTIL + 7200 + minute * 60
        with patch.object(histogram.time, 'time_ns', return_value=wall * 10**9), patch.object(histogram.time, 'monotonic', return_value=minute * 60):
            raw, _ = histogram.update(raw, [('hermes_turn_stage_seconds', {'stage': 'work'}, 1)])
    state = json.loads(raw)
    assert state['clock_reanchors'] == 1
    assert sum(row['count'] for row in state['rows'].values()) == 1
    assert state['drops']['stage_range'] == 16
