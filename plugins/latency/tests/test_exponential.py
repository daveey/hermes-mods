"""Sparse admission, binary wire round trips, and idle repair."""
import importlib
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_api import api
from test_histogram_state import histogram, observation, exporter, store_module
from proto_decode import decode

encoder = importlib.import_module(api.pkg().__name__ + '.otlp_metrics')


class Exponential(unittest.TestCase):
    def test_boundaries_and_subnormals(self):
        for i in range(-1074, 23):
            v = math.ldexp(1.0, i)
            self.assertEqual(histogram.bucket_index(v), i * 32 - 1)
            if i > -1022:
                self.assertEqual(histogram.bucket_index(math.nextafter(v, math.inf)), i * 32)
                self.assertEqual(histogram.bucket_index(math.nextafter(v, 0)), i * 32 - 1)
        for i in range(-320, 700):
            v = math.exp2(i / 32)
            self.assertEqual(histogram.bucket_index(v), i - 1)
            self.assertEqual(histogram.bucket_index(math.nextafter(v, math.inf)), i)
            self.assertEqual(histogram.bucket_index(math.nextafter(v, 0)), i - 1)

    def test_entire_supported_range_and_wire(self):
        values = [0, math.ulp(0.0), 1e-300, 1e-12, 1, histogram.MAX_SECONDS]
        raw, snapshot = histogram.update(None, [observation(v) for v in values])
        body = json.loads(next(exporter._payloads(snapshot)))
        metric = decode(encoder.encode(body))['resourceMetrics'][0]['scopeMetrics'][0]['metrics'][0]
        h = metric['exponentialHistogram']
        p = h['dataPoints'][0]
        self.assertEqual(h['aggregationTemporality'], 2)
        self.assertEqual(p, snapshot[1][0][1])
        self.assertEqual(p['zeroCount'], '1')
        self.assertEqual(p['zeroThreshold'], 0)
        self.assertEqual(p['count'], '6')
        self.assertEqual(p['positive']['offset'], -34369)
        self.assertEqual(json.loads(raw)['drops'], {'range': 0, 'cap': 0})
        self.assertLess(len(encoder.encode(body)), exporter.MAX_PAYLOAD)

    def test_lifetime_physical_cap_counts_reserved_zero_and_all_hosts(self):
        raw, _ = histogram.update(None, [observation(1, str(i)) for i in range(90)])
        raw, _ = histogram.update(raw, [observation(2 ** (-i / 32 - 1), '0') for i in range(histogram.PHYSICAL_SERIES - 360)])
        state = json.loads(raw)
        self.assertEqual(state['physical'], histogram.PHYSICAL_SERIES)
        before = state['rows']
        raw, _ = histogram.update(raw, [observation(1e-100, '0'), observation(1, 'new'), observation(-1)])
        after = json.loads(raw)
        self.assertEqual(after['rows'], before)
        self.assertEqual(after['drops'], {'cap': 2, 'range': 1})
        raw, snapshot = histogram.update(raw, [observation(1, '0'), observation(0, '0')])
        self.assertEqual(json.loads(raw)['physical'], histogram.PHYSICAL_SERIES)
        self.assertEqual(len([n for n, _ in snapshot[1] if n not in dict(histogram.DROP_GAUGES).values()]), 90)

    def test_sampler_idle_export_and_failure_isolation(self):
        sampler = importlib.import_module(api.pkg().__name__ + '.sampler')
        with tempfile.TemporaryDirectory() as folder:
            store = store_module.Store(Path(folder) / 's.db')
            store.observe_export_histograms([observation()])
            with patch.object(exporter, 'export_metrics', side_effect=RuntimeError) as export:
                result = sampler.cycle(folder, store=store, include_github=False)
            export.assert_called_once_with(store=store)
            self.assertEqual(store.meta_get('last_cycle'), result)

    def test_explicit_encoder_remains_compatible(self):
        p = dict(attributes=[], startTimeUnixNano='1', timeUnixNano='2', count='2', sum=1.0,
                 bucketCounts=['1', '1'], explicitBounds=[0.5])
        body = {'resourceMetrics': [{'resource': {'attributes': []}, 'scopeMetrics': [
            {'scope': {'name': 'test'}, 'metrics': [{'name': 'legacy', 'unit': 's',
             'histogram': {'aggregationTemporality': 2, 'dataPoints': [p]}}]}]}]}
        self.assertEqual(decode(encoder.encode(body))['resourceMetrics'][0]['scopeMetrics'][0]['metrics'][0]['histogram']['dataPoints'], [p])
