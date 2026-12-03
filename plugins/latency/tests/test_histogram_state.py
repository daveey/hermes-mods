"""Persistent admission/counter ownership, including actual process churn."""
import importlib
import json
import multiprocessing
import sqlite3
import tempfile
import time
import unittest
import unittest.mock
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
                self.assertEqual(len(snapshot[1]), histogram.LATENCY_SERIES + len(histogram.DROP_GAUGES))  # reserved rows plus all loss gauges
                origin = snapshot[0]
            else:
                self.assertEqual(snapshot[0], origin)
                self.assertEqual(len(snapshot[1]), histogram.LATENCY_SERIES + len(histogram.DROP_GAUGES))
        raw = self.store.meta_get(histogram.METADATA_NAME)
        self.assertEqual(len(raw['rows']), histogram.LATENCY_SERIES)
        self.assertEqual(raw['physical'], histogram.LATENCY_SERIES * histogram.ROW_COST)
        self.assertEqual(raw['drops']['cap'], 300 - histogram.LATENCY_SERIES)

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

    def test_discrete_percentiles_stay_within_bucket_width_bound_at_all_edges(self):
        for value in [2 ** (i / 32) for i in range(-320, 700)]:
            for sample in (value, value * (1 + 1e-8)):
                if not 2.0 ** histogram.MIN_INDEX < sample <= histogram.MAX_SECONDS:
                    continue  # zero bucket / dropped outside the fixed domain
                _, snapshot = histogram.update(None, [observation(sample)] * 100)
                point = snapshot[1][0][1]
                ledger = store_module._edge(store_module._bucket(sample * 1000)) / 1000
                for q in (.5, .9):
                    # Degenerate point mass in one factor-2 bucket, linear interpolation:
                    # worst case p90 = 1.9x bucket floor, i.e. <90%. Spread populations are far tighter.
                    self.assertLess(abs(quantile(point, q) - ledger) / ledger, .9)


def drop_gauges(snapshot):
    names = {name: reason for reason, name in histogram.DROP_GAUGES}
    return {names[n]: p['asDouble'] for n, p in snapshot[1] if n in names}


class ReceiverVisibleDrops(unittest.TestCase):
    def test_range_and_cap_drops_are_cumulative_gauges_with_zero_defaults(self):
        self.assertEqual(histogram.PHYSICAL_SERIES, 1323)
        raw, empty = histogram.update(None, [])
        self.assertEqual(drop_gauges(empty), {'range': 0.0, 'cap': 0.0, 'stage_range': 0., 'stage_cap': 0.})
        self.assertEqual([n for n, _ in empty[1]], [n for _, n in histogram.DROP_GAUGES])
        raw, snap = histogram.update(raw, [observation(-1), observation(float('nan')), observation(1e12)]
                                     + [observation(1, f'h{i}') for i in range(histogram.LATENCY_SERIES + 2)])
        self.assertEqual(drop_gauges(snap), {'range': 3.0, 'cap': 2.0, 'stage_range': 0., 'stage_cap': 0.})
        self.assertEqual(snap[0], empty[0])  # same origin: one stable resource
        hist = [p for n, p in snap[1] if n == 'hermes_latency_seconds']
        self.assertEqual(sum(int(p['count']) for p in hist), histogram.LATENCY_SERIES)  # drops are not observations
        # An empty later tick republishes the same cumulative values with a newer timestamp.
        _, again = histogram.update(raw, [])
        self.assertEqual(drop_gauges(again), {'range': 3.0, 'cap': 2.0, 'stage_range': 0., 'stage_cap': 0.})
        self.assertGreater(int(again[1][-1][1]['timeUnixNano']), int(snap[1][-1][1]['timeUnixNano']))

    def test_physical_cap_drop_is_visible_and_survives_reopen(self):
        raw, _ = histogram.update(None, [observation(1, str(i)) for i in range(90)])
        raw, _ = histogram.update(raw, [observation(2 ** (-i / 32 - 1), '0') for i in range(histogram.PHYSICAL_SERIES)])
        state = json.loads(raw)
        self.assertEqual(state['physical'], histogram.LATENCY_SERIES * histogram.ROW_COST)
        self.assertGreater(state['drops']['cap'], 0)
        _, snap = histogram.update(raw, [])
        self.assertEqual(drop_gauges(snap)['cap'], float(state['drops']['cap']))

    def test_payload_carries_gauges_even_for_empty_snapshot_and_decodes(self):
        from proto_decode import decode
        encoder = importlib.import_module(api.pkg().__name__ + '.otlp_metrics')
        _, snap = histogram.update(None, [observation(-1)])
        self.assertEqual(snap[1][0][0], histogram.DROP_GAUGES[0][1])  # no histogram rows at all
        payloads = list(exporter._payloads(snap))
        self.assertEqual(len(payloads), 1)
        metrics = decode(encoder.encode(json.loads(payloads[0])))['resourceMetrics'][0]['scopeMetrics'][0]['metrics']
        got = {m['name']: m['gauge']['dataPoints'][0]['asDouble'] for m in metrics}
        self.assertEqual(got, {'hermes_latency_histogram_range_drops': 1.0, 'hermes_latency_histogram_cap_drops': 0.0, 'hermes_turn_stage_histogram_range_drops': 0., 'hermes_turn_stage_histogram_cap_drops': 0.})

    def test_gauges_ride_every_chunk_next_to_histograms(self):
        _, snap = histogram.update(None, [observation(1, f'h{i}') for i in range(40)] + [observation(-1)])
        with patch.object(exporter, 'CHUNK_TARGET', 2000):
            payloads = list(exporter._payloads(snap))
            bodies = [json.loads(p) for p in payloads]
        self.assertGreater(len(bodies), 1)
        names = [[m['name'] for m in b['resourceMetrics'][0]['scopeMetrics'][0]['metrics']] for b in bodies]
        gauge_names = {n for _, n in histogram.DROP_GAUGES}
        self.assertTrue(all(set(n) & gauge_names == gauge_names for n in names))
        from proto_decode import decode
        encoder = importlib.import_module(api.pkg().__name__ + '.otlp_metrics')
        for payload in payloads:
            self.assertLessEqual(len(payload), exporter.MAX_PAYLOAD)
            metrics = decode(encoder.encode(json.loads(payload)))['resourceMetrics'][0]['scopeMetrics'][0]['metrics']
            values = {m['name']: m['gauge']['dataPoints'][0]['asDouble'] for m in metrics if 'gauge' in m}
            self.assertEqual(values, {'hermes_latency_histogram_range_drops': 1.0,
                                      'hermes_latency_histogram_cap_drops': 0.0, 'hermes_turn_stage_histogram_range_drops': 0., 'hermes_turn_stage_histogram_cap_drops': 0.})
        self.assertEqual(len({json.dumps(b['resourceMetrics'][0]['resource']) for b in bodies}), 1)


class StateFileOpenIsShort(unittest.TestCase):
    def test_exporter_opens_shared_state_with_short_timeout(self):
        self.assertEqual(exporter.STATE_TIMEOUT, .25)
        with tempfile.TemporaryDirectory() as root:
            fake = unittest.mock.MagicMock()
            fake.observe_export_histograms.return_value = ('o', [])
            fake.claim_export_samples.return_value = []
            with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
                 patch.object(exporter, 'configured_state_file', return_value=str(Path(root) / 's.sqlite')), \
                 patch.object(exporter, '_submit', return_value=True), \
                 patch.object(store_module, 'Store', return_value=fake) as constructor:
                exporter.export_metrics(store=object())
                exporter.export_accepted(object(), samples=[{'id': 'x', 'start': 1}])
            self.assertEqual(constructor.call_count, 2)
            for call in constructor.call_args_list:
                self.assertEqual(call.kwargs, {'timeout': exporter.STATE_TIMEOUT})

    def test_locked_shared_state_file_loses_export_without_waiting_30s(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'host.sqlite'
            store_module.Store(path)  # existing state: reopening still writes metadata
            local = store_module.Store(Path(root) / 'local.sqlite')
            holder = sqlite3.connect(path, timeout=0.25, isolation_level=None)
            holder.execute('BEGIN IMMEDIATE')
            try:
                with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
                     patch.object(exporter, 'configured_state_file', return_value=str(path)), \
                     patch.object(exporter, '_submit') as submit:
                    started = time.monotonic()
                    self.assertFalse(exporter.export_metrics(stage_observations=[('s', 'h', 1)], store=local))
                    self.assertFalse(exporter.export_accepted(local, samples=[{'id': 'x', 'start': time.time()}]))
                    elapsed = time.monotonic() - started
                    submit.assert_not_called()
            finally:
                holder.rollback()
                holder.close()
            self.assertLess(elapsed, 3)  # bounded .25s attempts, nowhere near the old 30s

    def test_store_constructor_honours_timeout(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'host.sqlite'
            store_module.Store(path)
            holder = sqlite3.connect(path, timeout=0.25, isolation_level=None)
            holder.execute('BEGIN IMMEDIATE')
            try:
                started = time.monotonic()
                with self.assertRaises(sqlite3.OperationalError):
                    store_module.Store(path, timeout=.25)
                self.assertLess(time.monotonic() - started, 3)
            finally:
                holder.rollback()
                holder.close()
