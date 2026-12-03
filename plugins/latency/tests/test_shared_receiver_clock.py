"""Pin the lack of clock independence on colocated publishers, not a safety proof.

A loopback HTTP front supplies a Date following the producer, forwarding actual
worker POSTs into disposable VM. VM's own system clock is never changed. This
models shared-clock trust failure; it does not observe any deployed receiver.
"""
import contextlib
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
import urllib.request
from unittest.mock import patch

import pytest

from test_canonical import canonical
from test_canonical_vm import BINARY, receiver, query
from test_histogram_state import histogram, exporter


@contextlib.contextmanager
def shared_clock_front(base, clock):
    class Front(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            self.send_response_only(200)
            self.send_header('Date', formatdate(clock[0], usegmt=True))
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_POST(self):
            body = self.rfile.read(int(self.headers['Content-Length']))
            request = urllib.request.Request(base + self.path, data=body,
                headers={'Content-Type': self.headers['Content-Type']})
            with urllib.request.urlopen(request, timeout=2) as response:
                status = response.status
                response.read()
            self.send_response_only(status)
            self.send_header('Content-Length', '0')
            self.end_headers()

    server = ThreadingHTTPServer(('127.0.0.1', 0), Front)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


@pytest.mark.skipif(not BINARY or not Path(BINARY).is_file(), reason='real VM binary not configured')
def test_shared_producer_receiver_clock_admits_poison_that_resurrects():
    """Documented limitation: future-end gates do not repair ingested poison."""
    with receiver() as base:
        now = int(time.time())
        clock = [now]
        arrival_raw, ledger_raw, origins = None, None, None
        future_stamps = []
        with shared_clock_front(base, clock) as front:
            for minute in range(81):
                correct = now - 4800 + minute * 60
                wrong = 1 <= minute < 60
                observed = correct + 86400 if wrong else correct
                clock[0] = observed  # same wrong clock, not an independent UTC witness
                observations = [] if minute == 60 else [
                    ('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.5)] * 5
                with patch.object(histogram.time, 'time_ns', return_value=observed * 10**9), patch.object(histogram.time, 'monotonic', return_value=minute * 60):
                    arrival_raw, arrival = histogram.update(arrival_raw, observations)
                    ledger_raw, ledger = canonical.update(ledger_raw,
                        [('m', 'h', 1, 700 if wrong else 3)], 0, observed // 60 * 60, observed)
                origins = origins or (arrival[0], ledger[0])
                assert (arrival[0], ledger[0]) == origins
                if wrong and json.loads(arrival_raw).get('clock_reanchors'):
                    future_stamps.append(json.loads(arrival_raw)['at'] / 1000)
                for body in list(exporter._payloads(arrival)) + [json.dumps(canonical.payload(ledger)).encode()]:
                    assert exporter._submit(front + '/opentelemetry/v1/metrics', body, '')
                    exporter._queue.join()
        urllib.request.urlopen(base + '/internal/force_flush').close()
        assert len(future_stamps) > 2
        assert json.loads(arrival_raw)['clock_reanchors'] == 2
        gate = ('hermes_ledger_window_count'
            ' and on(service_instance_id) (hermes_ledger_window_complete == 1)'
            ' and on(service_instance_id) (hermes_ledger_window_dropped_series == 0)'
            ' and on(service_instance_id) (hermes_ledger_window_end_seconds >= time()-180)'
            ' and on(service_instance_id) (hermes_ledger_window_end_seconds <= time()+60)')
        # They are far ahead of real UTC, yet Date admitted them. When query time
        # reaches the poisoned stamps the hub's canonical gates can open on 700,
        # although the corrected full Ledger snapshot is 3. Do not assert safety.
        exposed = []
        for stamp in (future_stamps[0], future_stamps[len(future_stamps) // 2], future_stamps[-1]):
            for offset in (3, 30):
                assert query(base, 'hermes_turn_stage_seconds_count', stamp + offset)
                exposed.extend(float(row['value'][1]) for row in query(base, gate, stamp + offset))
        assert exposed and set(exposed) == {700}
        assert float(query(base, gate, now + 1)[0]['value'][1]) == 3
