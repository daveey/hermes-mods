"""Actual VM readback of full mutable Ledger windows; no filtered-population oracle."""
import contextlib
from datetime import datetime, timezone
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
import types
import sys
import unittest
from unittest.mock import patch
import urllib.parse
import urllib.request

from test_canonical import canonical, store_module, sample

BINARY = os.environ.get('HERMES_LATENCY_TEST_VM_BINARY', '')


@contextlib.contextmanager
def receiver():
    with tempfile.TemporaryDirectory() as folder:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        with open(Path(folder) / 'log', 'wb') as log:
            proc = subprocess.Popen([BINARY, '-httpListenAddr=127.0.0.1:' + str(port),
                '-storageDataPath=' + folder + '/data', '-opentelemetry.usePrometheusNaming=true',
                '-storage.maxHourlySeries=50000', '-search.latencyOffset=1s', '-loggerLevel=ERROR'], stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        urllib.request.urlopen(base + '/health', timeout=1).close()
                        break
                    except OSError:
                        if proc.poll() is not None:
                            raise RuntimeError('VM exited')
                        time.sleep(.05)
                else:
                    raise RuntimeError('VM startup timeout')
                yield base
            finally:
                proc.terminate()
                proc.wait(timeout=10)


def post(base, snap):
    body = canonical.encode(canonical.payload(snap))
    with urllib.request.urlopen(urllib.request.Request(base + '/opentelemetry/v1/metrics',
            data=body, headers={'Content-Type': 'application/x-protobuf'}), timeout=2) as response:
        assert response.status == 200
    with urllib.request.urlopen(base + '/internal/force_flush') as response:
        response.read()


def query(base, expr, at):
    url = base + '/api/v1/query?' + urllib.parse.urlencode({'query': expr, 'time': at, 'nocache': 1})
    with urllib.request.urlopen(url) as response:
        return json.load(response)['data']['result']


@unittest.skipUnless(BINARY and Path(BINARY).is_file(), 'real VM binary not configured')
class CanonicalReceiver(unittest.TestCase):
    def test_lost_first_chunk_cannot_hide_histogram_loss_status(self):
        from test_histogram_state import histogram, exporter
        encoder = importlib.import_module(canonical.__package__ + '.otlp_metrics')
        with receiver() as base:
            # First deliver old zero loss status, then lose the first request of
            # a censored snapshot. Every surviving chunk must invalidate it.
            raw, initial = histogram.update(None, [])
            raw, censored = histogram.update(raw, [
                ('hermes_turn_stage_seconds', {'stage': 'work', 'host': f'h{i}'}, 1)
                for i in range(40)] + [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'bad'}, -1)])
            with patch.object(exporter, 'CHUNK_TARGET', 2000):
                chunks = list(exporter._payloads(censored))
            self.assertGreater(len(chunks), 1)
            for payload in list(exporter._payloads(initial)) + chunks[1:]:
                with urllib.request.urlopen(urllib.request.Request(base + '/opentelemetry/v1/metrics',
                        data=encoder.encode(json.loads(payload)),
                        headers={'Content-Type': 'application/x-protobuf'}), timeout=2) as response:
                    self.assertEqual(response.status, 200)
            with urllib.request.urlopen(base + '/internal/force_flush') as response:
                response.read()
            at = time.time() + 2
            self.assertTrue(query(base, 'hermes_turn_stage_seconds_bucket', at))
            self.assertEqual(float(query(base, 'hermes_latency_histogram_range_drops', at)[0]['value'][1]), 1)
            gated = ('hermes_turn_stage_seconds_bucket'
                     ' and on(service_instance_id) (hermes_latency_histogram_cap_drops == 0)'
                     ' and on(service_instance_id) (hermes_latency_histogram_range_drops == 0)')
            self.assertEqual(query(base, gated, at), [])

    def test_old_loss_ages_out_without_origin_reset_on_real_receiver(self):
        from test_histogram_state import histogram, exporter
        encoder = importlib.import_module(canonical.__package__ + '.otlp_metrics')
        with receiver() as base:
            now = int(time.time()) - 30
            raw, origin = None, None
            for tick in range(21):
                observations = [('hermes_turn_stage_seconds', {'stage': 'send_hub', 'host': 'h'}, 1.0)]
                if tick == 1:
                    observations.append(('hermes_turn_stage_seconds', {'stage': 'send_hub', 'host': 'h'}, -1))
                at = now - 1200 + tick * 60
                with patch.object(histogram.time, 'time_ns', return_value=at * 10**9):
                    raw, snap = histogram.update(raw, observations)
                origin = origin or snap[0]
                self.assertEqual(origin, snap[0])
                for body in exporter._payloads(snap):
                    with urllib.request.urlopen(urllib.request.Request(base + '/opentelemetry/v1/metrics',
                            data=encoder.encode(json.loads(body)),
                            headers={'Content-Type': 'application/x-protobuf'})) as response:
                        self.assertEqual(response.status, 200)
            with urllib.request.urlopen(base + '/internal/force_flush') as response:
                response.read()
            gate = ('hermes_turn_stage_seconds_bucket'
                    ' and on(service_instance_id) (increase_pure(hermes_turn_stage_histogram_cap_drops[15m]) == 0)'
                    ' and on(service_instance_id) (increase_pure(hermes_turn_stage_histogram_range_drops[15m]) == 0)')
            self.assertEqual(query(base, gate, now - 1100), [])
            self.assertTrue(query(base, gate, now + 1))
            self.assertEqual(json.loads(raw)['drops']['range'], 1)

    def test_exact_quantiles_at_zero_subnormal_and_90day_boundaries(self):
        with tempfile.TemporaryDirectory() as folder, receiver() as base:
            store = store_module.Store(Path(folder) / 'boundary.sqlite')
            end = int((time.time() - 180) // 60) * 60
            for i, seconds in enumerate((0, math.ulp(0.0), 2 * math.ulp(0.0), 90 * 86400)):
                metric = f'boundary{i}'
                store.ingest([sample(j, end - 100, seconds * 1000, metric=metric) for j in range(10)])
            post(base, canonical.snapshot(store, end))
            self.assertEqual(float(query(base, 'hermes_ledger_window_complete', end + 1)[0]['value'][1]), 1)
            for i in range(4):
                metric = f'boundary{i}'
                expected = store.view(metric, end - 900, end)
                for q, key in ((.5, 'p50'), (.9, 'p90')):
                    result = query(base, f'2 ^ hermes_ledger_window_quantile_log2_seconds{{metric="{metric}",quantile="{q}"}}', end + 1)
                    self.assertEqual(len(result), 1)
                    got, want = float(result[0]['value'][1]), expected[key] / 1000
                    self.assertLessEqual(abs(got / want - 1), 1e-12) if want else self.assertEqual(got, 0)
            self.assertEqual(float(query(base, 'sum(hermes_ledger_window_count)', end + 1)[0]['value'][1]), 40)

    def test_full_ledger_event_windows_late_arrivals_reruns_and_lost_delivery(self):
        with tempfile.TemporaryDirectory() as folder, receiver() as base:
            store = store_module.Store(Path(folder) / 'ledger.sqlite')
            until = int((time.time() - 300) // 60) * 60
            rng = random.Random(73)
            rows_by_metric = {}
            for i in range(17):
                metric = f'm{i}'
                median = (3e-8, 2, 2e6)[i % 3]
                rows = [sample(j, until - 840 + j * 9, 1000 * rng.lognormvariate(math.log(median), .4), host='abc'[j % 3], metric=metric)
                        for j in range(90)]
                # Already present old-start backfill must not enter the window.
                rows += [sample(999, until - 3600, 9999, metric=metric)]
                store.reconcile(rows, {metric}, metric, {}, [], until)
                rows_by_metric[metric] = rows
            phases = []
            for phase in range(3):
                edge = until + phase * 60
                if phase:
                    for metric, rows in rows_by_metric.items():
                        # Correct an existing run, retract one, and admit a late event.
                        changed = {**rows[1], 'dur_ms': rows[1]['dur_ms'] * 3, 'start': edge - 100}
                        late = sample(1000 + phase, edge - 800, 2000, metric=metric)
                        store.reconcile([changed, late], {metric}, metric, {}, [rows[0]['id']], edge)
                snap = canonical.snapshot(store, edge, now=edge + 10)
                state = store.meta_get(canonical.METADATA_NAME)
                self.assertEqual(state['drops'], 0)
                if phase == 1:
                    continue  # Deliberately lost whole snapshot; next recomputation repairs it.
                # Exercise the production opt-in, encoder, bounded queue and HTTP
                # worker, not only a test-side POST of hand-encoded gauges.
                exporter = importlib.import_module(canonical.__package__ + '.exporter')
                config = types.ModuleType('hermes_cli.config')
                config.load_config = lambda: {'latency': {'otlp_export_ledger_window': True}}
                with patch.dict(sys.modules, {'hermes_cli.config': config}), \
                     patch.object(exporter, '_target', return_value=(base + '/opentelemetry/v1/traces', '')), \
                     patch.object(exporter, 'parsedate_to_datetime', return_value=datetime.fromtimestamp(edge + 10, timezone.utc)):
                    # This historical Ledger replay advances receiver Date with
                    # its fixture clock. Real unpatched UTC admission is covered
                    # by test_receiver_clock_transport on an actual VM worker.
                    self.assertTrue(exporter.export_canonical(store, edge + 10))
                    exporter._queue.join()
                with urllib.request.urlopen(base + '/internal/force_flush') as response:
                    response.read()
                got_count = query(base, 'hermes_ledger_window_count', edge + 11)
                got_counts = {r['metric']['metric']: float(r['value'][1]) for r in got_count}
                for metric in rows_by_metric:
                    expected = store.view(metric, edge - 900, edge)
                    self.assertEqual(got_counts[metric], expected['n'])
                    for q, key in ((.5, 'p50'), (.9, 'p90')):
                        result = query(base, f'2 ^ hermes_ledger_window_quantile_log2_seconds{{metric="{metric}",quantile="{q}"}}', edge + 11)
                        self.assertEqual(len(result), 1)
                        got = float(result[0]['value'][1])
                        want = expected[key] / 1000
                        self.assertLessEqual(abs(got / want - 1), .05, (phase, metric, q, got, want))
                gated = ('(2 ^ hermes_ledger_window_quantile_log2_seconds{quantile="0.9"})'
                         ' and on(metric, service_instance_id) (hermes_ledger_window_count > 0)'
                         ' and on(service_instance_id) (hermes_ledger_window_complete == 1)'
                         ' and on(service_instance_id) (hermes_ledger_window_dropped_series == 0)'
                         ' and on(service_instance_id) (hermes_ledger_window_end_seconds >= time() - 180)')
                self.assertEqual(len(query(base, gated, edge + 11)), 17)
                # Minute phase 59 + a delayed next tick must not flap at 120s.
                self.assertEqual(len(query(base, gated, edge + 123)), 17)
                self.assertEqual(len(query(base, gated, edge + 180)), 17)
                self.assertFalse(query(base, gated, edge + 181), 'stale windows must be absent')
                self.assertEqual(float(query(base, 'hermes_ledger_window_complete', edge + 11)[0]['value'][1]), 1)
                phases.append(dict(phase=phase, window_end=edge, observations=sum(got_counts.values())))
            # Slide everything out; zero tombstones must replace receiver's old buckets.
            edge = until + 1200
            post(base, canonical.snapshot(store, edge, now=edge + 10))
            self.assertEqual(float(query(base, 'sum(hermes_ledger_window_count)', edge + 11)[0]['value'][1]), 0)
            physical = float(query(base, 'count({__name__=~"hermes_ledger_window_.*"})', edge + 11)[0]['value'][1])
            self.assertLessEqual(physical, canonical.MAX_SERIES)
            print('REAL_VM_CANONICAL', json.dumps(dict(phases=phases, metrics=17, physical=physical, drops=store.meta_get(canonical.METADATA_NAME)['drops'])))
