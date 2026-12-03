"""Opt-in real VM protocol/parity test. Set HERMES_LATENCY_TEST_VM_BINARY.

Uses only a disposable loopback receiver and the actual production encoder/state.
Never sends test data to the fleet. Missing binary is an explicit skip, not proof.
"""
import importlib
import json
import math
import os
from pathlib import Path
import random
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from unittest.mock import patch

from test_histogram_state import histogram, exporter, store_module

encoder = importlib.import_module(str(exporter.__package__) + '.otlp_metrics')
BINARY = os.environ.get('HERMES_LATENCY_TEST_VM_BINARY', '')


@unittest.skipUnless(BINARY and Path(BINARY).is_file(), 'real VM binary not configured')
class Receiver(unittest.TestCase):
    def test_fleet_sparse_histogram_population_quantiles_and_series(self):
        with tempfile.TemporaryDirectory() as folder:
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            base = f'http://127.0.0.1:{port}'
            log = open(Path(folder) / 'vm.log', 'wb')
            proc = subprocess.Popen([BINARY, '-httpListenAddr=127.0.0.1:' + str(port),
                '-storageDataPath=' + folder + '/data', '-opentelemetry.usePrometheusNaming=true',
                '-storage.maxHourlySeries=50000', '-search.latencyOffset=1s', '-loggerLevel=ERROR'],
                stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urllib.request.urlopen(base + '/health', timeout=1).close()
                        break
                    except OSError:
                        if proc.poll() is not None:
                            self.fail('VM exited; see disposable receiver log')
                        time.sleep(.05)
                else:
                    self.fail('VM did not start')
                now = int(time.time()) - 30
                rng = random.Random(17)
                populations = {'fast': [], 'ordinary': [], 'long': []}  # inside the fixed 1ms..4096s domain
                for origin in range(8):
                    raw = None
                    # Snapshots at minute cadence; intentionally omit two POSTs.
                    for step in range(21):
                        observations = []
                        for metric, median in [('fast', .01), ('ordinary', 2), ('long', 300)]:
                            values = [min(histogram.MAX_SECONDS, rng.lognormvariate(math.log(median), .4)) for _ in range(5)]
                            populations[metric].extend(values)
                            observations.extend(('hermes_latency_seconds', {'metric': metric, 'host': f'h{origin}'}, v) for v in values)
                        with patch.object(histogram.time, 'time_ns', return_value=(now - 1200 + step * 60) * 10**9):
                            raw, snapshot = histogram.update(raw, observations)
                        if step in (7, 19):
                            continue
                        for payload in exporter._payloads(snapshot):
                            request = urllib.request.Request(base + '/opentelemetry/v1/metrics',
                                data=encoder.encode(json.loads(payload)), headers={'Content-Type': 'application/x-protobuf'})
                            with urllib.request.urlopen(request, timeout=2) as response:
                                self.assertEqual(response.status, 200)
                    assert raw is not None
                    self.assertEqual(json.loads(raw)['drops'], {'range': 0, 'cap': 0, 'stage_range': 0, 'stage_cap': 0})
                # Flush receiver's in-memory insert buffer, not a fleet polling loop.
                with urllib.request.urlopen(base + '/internal/force_flush') as response:
                    response.read()
                def query(expr):
                    url = base + '/api/v1/query?' + urllib.parse.urlencode({'query': expr, 'time': now + 5, 'nocache': 1})
                    with urllib.request.urlopen(url) as response:
                        return json.load(response)['data']['result']
                # Fresh buckets must contribute their first cumulative value.
                for metric, values in populations.items():
                    selector = 'hermes_latency_seconds_bucket{metric="' + metric + '"}'
                    for q in (.5, .9):
                        expr = f'clamp_min(histogram_quantile({q}, sum by (vmrange) (increase_pure({selector}[30m]))), 0)'
                        rows = query(expr)
                        self.assertEqual(len(rows), 1)
                        got = float(rows[0]['value'][1])
                        # Ledger's 1.005 upper-edge quantization, full population; the fixed
                        # scale-0 grid interpolates linearly within factor-2 buckets.
                        edges = sorted(store_module._edge(store_module._bucket(v * 1000)) / 1000 for v in values)
                        expected = edges[math.ceil(len(edges) * q) - 1]
                        self.assertLessEqual(abs(got / expected - 1), .25, (metric, q, got, expected))
                rows = query('sum(increase_pure(hermes_latency_seconds_count[30m]))')
                self.assertEqual(float(rows[0]['value'][1]), sum(map(len, populations.values())))
                count = float(query('count({__name__=~"hermes_latency_seconds.*"})')[0]['value'][1])
                self.assertLessEqual(count, 8 * histogram.PHYSICAL_SERIES)
                self.assertGreater(count, 24)
                print('REAL_VM_PARITY', json.dumps({'series': count, 'observations': sum(map(len, populations.values())), 'origins': 8}))
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                log.close()
