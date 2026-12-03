"""Receiver-clock admission, through the actual bounded worker and actual VM.

Date is receiver UTC, not the deliberately patched producer clock. No historical
fixture bypass is used in these tests.
"""
import importlib
import json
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


@pytest.mark.parametrize('date', ['', 'invalid', 'Thu, 03 Dec 2026 00:00:00', 'Thu, 03 Dec 2026 00:00:00 GMT, Thu, 03 Dec 2026 00:00:00 GMT'])
def test_receiver_clock_missing_naive_ambiguous_date_refused(date):
    class Response:
        status = 200
        headers = date_headers(date)
        def __enter__(self): return self
        def __exit__(self, *args): pass
    assert not exporter._receiver_clock_allows(SimpleNamespace(open=lambda *a, **k: Response()),
        'http://example.com/v1/metrics', {}, {'resourceMetrics': []})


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
