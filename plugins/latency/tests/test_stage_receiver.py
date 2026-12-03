"""Actual VM stage-domain isolation and first-nonzero/gapped loss gates."""
import importlib
import json
import math
import random
import tempfile
import time
from pathlib import Path
from unittest.mock import patch
import urllib.request
import unittest

from test_canonical_vm import BINARY, receiver, query
from test_histogram_state import histogram, exporter, store_module

encoder = importlib.import_module(str(exporter.__package__) + '.otlp_metrics')
GATE = ('increase_pure(hermes_turn_stage_seconds_bucket[15m])'
        ' and on(service_instance_id) (increase_pure(hermes_turn_stage_histogram_cap_drops[15m]) == 0)'
        ' and on(service_instance_id) (increase_pure(hermes_turn_stage_histogram_range_drops[15m]) == 0)')


def send(base, snapshot):
    for payload in exporter._payloads(snapshot):
        with urllib.request.urlopen(urllib.request.Request(base + '/opentelemetry/v1/metrics',
                data=encoder.encode(json.loads(payload)), headers={'Content-Type': 'application/x-protobuf'})) as response:
            assert response.status == 200
    with urllib.request.urlopen(base + '/internal/force_flush') as response:
        response.read()


@unittest.skipUnless(BINARY and Path(BINARY).is_file(), 'real VM binary not configured')
class StageReceiver(unittest.TestCase):
    def test_clock_spike_hides_loss_then_recovers_without_future_population(self):
        with receiver() as base:
            now = int(time.time()) - 30
            raw, origin = None, None
            for tick in range(51):
                at = now - 3000 + tick * 60
                observed = at + 86400 if tick == 20 else at
                obs = [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.5)] * 5
                with patch.object(histogram.time, 'time_ns', return_value=observed * 10**9), patch.object(histogram.time, 'monotonic', return_value=tick * 60):
                    raw, snap = histogram.update(raw, obs)
                origin = origin or snap[0]
                self.assertEqual(snap[0], origin)
                self.assertLessEqual(json.loads(raw)['at'], at * 1000)
                send(base, snap)
                if tick == 19:
                    self.assertTrue(query(base, GATE, at + 1))
                if 20 <= tick < 35:
                    self.assertEqual(query(base, GATE, at + 1), [])
            self.assertTrue(query(base, GATE, now + 1))
            self.assertEqual(json.loads(raw)['drops']['stage_range'], 5)
            self.assertEqual(float(query(base, 'sum(increase_pure(hermes_turn_stage_seconds_count[15m]))', now + 1)[0]['value'][1]), 75)

    def test_stage_histograms_survive_real_inventory_shaped_latency_churn(self):
        with tempfile.TemporaryDirectory() as folder, receiver() as base:
            store = store_module.Store(Path(folder) / 's.db')
            now = int(time.time()) - 30
            rng = random.Random(6159)
            counts, origin = 0, None
            for tick in range(21):
                # 85 distinct latency names can never steal stage capacity, even
                # when they keep causing cap drops throughout the stage window.
                observations = [('hermes_latency_seconds', {'metric': f'm{i}', 'host': 'h'}, 1.) for i in range(85)]
                for i in range(10000):
                    k = rng.randrange(12)
                    value = rng.lognormvariate(math.log(.02 * 3000 ** (k / 11)), 1.2)
                    observations.append(('hermes_turn_stage_seconds',
                                         {'stage': f'stage{k // 3}', 'host': 'abc'[k % 3]}, value))
                counts += 10000
                at = now - 1200 + tick * 60
                with patch.object(histogram.time, 'time_ns', return_value=at * 10**9):
                    snap = store.observe_export_histograms(observations)
                origin = origin or snap[0]
                self.assertEqual(origin, snap[0])
                if tick not in (7, 19):
                    send(base, snap)  # no retry; later cumulative snapshot repairs loss
            state = store.meta_get(histogram.METADATA_NAME)
            self.assertEqual(state['drops']['stage_cap'], 0)
            self.assertEqual(state['drops']['stage_range'], 0)
            self.assertGreater(state['drops']['cap'], 0)
            self.assertTrue(query(base, GATE, now + 1))
            got = query(base, 'sum(increase_pure(hermes_turn_stage_seconds_count[30m]))', now + 1)
            self.assertEqual(float(got[0]['value'][1]), counts)
            physical = float(query(base, 'count({__name__=~"hermes_(latency|turn_stage).*"})', now + 1)[0]['value'][1])
            self.assertLessEqual(physical + 273, 1600)
            print('REAL_VM_STAGE_ISOLATION', json.dumps(dict(count=counts, physical=physical,
                  reserved=state['physical'], drops=state['drops'], origins=1)))

    def test_first_nonzero_and_delivery_gap_losses_hide_then_recover_same_origin(self):
        for gap in (False, True):
            for reason in ('range', 'cap'):
                with self.subTest(gap=gap, reason=reason), receiver() as base:
                    now = int(time.time()) - 30
                    raw = None
                    for tick in range(51):
                        at = now - 3000 + tick * 60
                        observations = [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.)]
                        # First delivered bad value is large enough to trigger
                        # ordinary increase's receiver-specific first-value heuristic.
                        if tick == 20:
                            observations += ([('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, histogram.MAX_SECONDS * 2)] * 90
                                             if reason == 'range' else
                                             [('hermes_turn_stage_seconds', {'stage': 'work', 'host': f'x{i}'}, 1.) for i in range(101)])
                        with patch.object(histogram.time, 'time_ns', return_value=at * 10**9):
                            raw, snap = histogram.update(raw, observations)
                        if (tick < 20 and not (gap and tick == 0)):
                            continue
                        send(base, snap)
                        if tick == 20:
                            self.assertTrue(query(base, 'hermes_turn_stage_seconds_bucket', at + 1))
                            self.assertEqual(query(base, GATE, at + 1), [])
                    self.assertTrue(query(base, GATE, now + 1))
                    self.assertEqual(snap[0], json.loads(raw)['origin'])
