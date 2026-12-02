"""Persistent admission/counter ownership, including actual process churn."""
import importlib
import json
import multiprocessing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_api import api
from test_otlp_export import quantile

store_module = importlib.import_module(api.pkg().__name__ + '.store')
histogram = importlib.import_module(api.pkg().__name__ + '.histogram')
exporter = importlib.import_module(api.pkg().__name__ + '.exporter')


def observation(value=1, host='h'):
    return ('hermes_latency_seconds', {'host': host, 'metric': 'm'}, value)


def child(path, value, result):
    # Forked process creates a fresh store object; no inherited exporter state.
    try:
        result.put((value, store_module.Store(path).observe_export_histograms([observation(value)])))
    except sqlite3.OperationalError:
        result.put((value, None))  # bounded contention is explicitly lossy


class PersistentHistogram(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'series.sqlite'
        self.store = store_module.Store(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_process_churn_has_one_counter_owner_and_no_reset(self):
        context = multiprocessing.get_context('fork')
        result = context.Queue()
        snapshots = []
        for value in range(1, 13):
            process = context.Process(target=child, args=(self.path, value, result))
            process.start()
            _, snapshot = result.get(timeout=5)
            self.assertIsNotNone(snapshot)
            snapshots.append(snapshot)
            process.join(5)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(len({origin for origin, _ in snapshots}), 1)
        points = [rows[0][1] for _, rows in snapshots]
        self.assertEqual([int(p['count']) for p in points], list(range(1, 13)))
        self.assertEqual(points[-1]['sum'], sum(range(1, 13)))
        self.assertEqual(len({p['startTimeUnixNano'] for p in points}), 1)
        self.assertEqual(len({int(p['timeUnixNano']) // 1000000 for p in points}), 12)
        result.close()
        result.join_thread()

    def test_concurrent_processes_do_not_overwrite_independent_totals(self):
        context = multiprocessing.get_context('fork')
        result = context.Queue()
        processes = [context.Process(target=child, args=(self.path, i, result)) for i in range(1, 9)]
        for p in processes:
            p.start()
        snapshots = [result.get(timeout=5) for p in processes]
        for p in processes:
            p.join(5)
            self.assertEqual(p.exitcode, 0)
        successful = [(value, snapshot) for value, snapshot in snapshots if snapshot is not None]
        self.assertTrue(successful)
        points = sorted((snapshot[1][0][1] for _, snapshot in successful), key=lambda p: int(p['timeUnixNano']))
        self.assertEqual([int(p['count']) for p in points], list(range(1, len(successful) + 1)))
        self.assertEqual(points[-1]['sum'], sum(value for value, _ in successful))
        self.assertEqual(sum(map(int, points[-1]['positive']['bucketCounts'])), len(successful))
        result.close()
        result.join_thread()

    def test_host_churn_budget_persists_without_eviction(self):
        for generation in range(3):
            store = store_module.Store(self.path)
            snapshot = store.observe_export_histograms([observation(host=f'h{generation * 100 + i}') for i in range(100)])
            if generation == 0:
                self.assertEqual(len(snapshot[1]), 90)
                origin = snapshot[0]
            else:
                self.assertEqual(snapshot[0], origin)
                self.assertEqual(len(snapshot[1]), 90)
        raw = self.store.meta_get(histogram.METADATA_NAME)
        self.assertEqual(len(raw['rows']), 90)
        self.assertEqual(raw['physical'], 360)
        self.assertEqual(raw['drops']['cap'], 210)

    def test_dropped_snapshot_is_repaired_not_retried_and_is_cumulative_protobuf(self):
        with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
             patch.object(exporter, '_submit', side_effect=[False, True]) as submit:
            self.assertFalse(exporter.export_metrics(stage_observations=[('s', 'h', 1)], store=self.store))
            self.assertTrue(exporter.export_metrics(store=self.store))
        self.assertEqual(submit.call_count, 2)
        from proto_decode import decode
        encoder = importlib.import_module(api.pkg().__name__ + '.otlp_metrics')
        body = decode(encoder.encode(json.loads(submit.call_args.args[1])))
        metric = body['resourceMetrics'][0]['scopeMetrics'][0]['metrics'][0]
        self.assertEqual(metric['exponentialHistogram']['aggregationTemporality'], 2)
        self.assertEqual(metric['exponentialHistogram']['dataPoints'][0]['count'], '1')
        self.assertEqual(metric['exponentialHistogram']['dataPoints'][0]['sum'], 1)

    def test_clock_rollback_does_not_create_equal_or_backwards_vm_timestamps(self):
        with patch.object(histogram.time, 'time_ns', return_value=1000000000):
            first = self.store.observe_export_histograms([observation()])
        with patch.object(histogram.time, 'time_ns', return_value=1000000):
            second = store_module.Store(self.path).observe_export_histograms([observation()])
        self.assertGreater(int(second[1][0][1]['timeUnixNano']), int(first[1][0][1]['timeUnixNano']))

    def test_out_of_range_is_loss_not_clamping_and_zero_is_exact(self):
        _, points = self.store.observe_export_histograms([observation(v) for v in
            (-1, float('nan'), float('inf'), 1e12, True, 0)])
        point = points[0][1]
        self.assertEqual(point['count'], '1')
        self.assertEqual(quantile(point, .5), 0)
        self.assertEqual(quantile(point, .9), 0)

    def test_lock_contention_is_loss_and_never_in_memory_fallback(self):
        with sqlite3.connect(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
                 patch.object(exporter, '_submit') as submit:
                self.assertFalse(exporter.export_metrics(stage_observations=[('s', 'h', 1)], store=self.store))
                submit.assert_not_called()
        self.assertIsNone(self.store.meta_get(histogram.METADATA_NAME))

    def test_discrete_percentiles_stay_within_five_percent_at_all_edges(self):
        for value in [2 ** (i / 32) for i in range(-320, 700)]:
            for sample in (value, value * (1 + 1e-8)):
                if sample > histogram.MAX_SECONDS:
                    continue
                _, snapshot = histogram.update(None, [observation(sample)] * 100)
                point = snapshot[1][0][1]
                ledger = store_module._edge(store_module._bucket(sample * 1000)) / 1000
                for q in (.5, .9):
                    self.assertLess(abs(quantile(point, q) - ledger) / ledger, .05)
