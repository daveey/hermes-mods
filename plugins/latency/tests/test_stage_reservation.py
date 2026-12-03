"""Latency-name churn must not starve the four shipped turn-stage histograms."""
import json
import unittest
from test_histogram_state import histogram


class StageReservation(unittest.TestCase):
    def test_legacy_refusal_logs_without_consuming_sample_claims(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from test_histogram_state import store_module, exporter
        with tempfile.TemporaryDirectory() as folder:
            store = store_module.Store(Path(folder) / 's.db')
            legacy = dict(origin='old', start=1, at=0, rows={}, physical=0, drops={'range': 2, 'cap': 3})
            store.meta_set(histogram.METADATA_NAME, legacy)
            sample = dict(id='legacy-sample', metric='m', host='h', gateway='g', start=1, dur_ms=1000)
            with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
                 patch.object(exporter, 'configured_state_file', return_value=''), \
                 patch.object(exporter, '_submit') as submit, \
                 self.assertLogs(exporter.__name__, level='WARNING'):
                self.assertFalse(exporter.export_accepted(store, [sample]))
            submit.assert_not_called()
            self.assertEqual(store.meta_get(histogram.METADATA_NAME), legacy)
            # An unconsumed identity can still be claimed; no retry is scheduled.
            self.assertEqual(store.claim_export_samples([sample]), [sample])

    def test_every_shipped_target_and_twice_target_is_in_domain(self):
        from pathlib import Path
        registry = __import__(histogram.__package__ + '.registry', fromlist=['load_yaml'])
        metrics = registry.load_yaml(Path(histogram.__file__).with_name('metrics.yaml'))['metrics']
        observations = [('hermes_latency_seconds', {'metric': m['id'], 'host': 'h'}, m['target_p90'] * k / 1000)
                        for m in metrics for k in (1, 2)]
        raw, _ = histogram.update(None, observations)
        self.assertEqual(json.loads(raw)['drops']['range'], 0)

    def test_latency_inventory_before_stages_cannot_take_stage_slots(self):
        # Shape of the observed Ledger inventory: 85 names before stage arrivals.
        raw, initial = histogram.update(None, [('hermes_latency_seconds', {'metric': f'm{i}', 'host': 'h'}, 1.)
                                               for i in range(85)])
        stages = [(name, host) for name in ('send_hub', 'hub_admitted', 'admitted_first_token', 'first_token_painted')
                  for host in ('alpha', 'beta', 'gamma')]
        raw, snapshot = histogram.update(raw, [('hermes_turn_stage_seconds', {'stage': name, 'host': host}, .5)
                                               for name, host in stages])
        points = [p for n, p in snapshot[1] if n == 'hermes_turn_stage_seconds']
        self.assertEqual(len(points), 12)
        self.assertEqual(sum(int(p['count']) for p in points), 12)
        self.assertEqual(snapshot[0], initial[0])
        stage_drops = {n: p['asDouble'] for n, p in snapshot[1] if n.startswith('hermes_turn_stage_histogram_')}
        self.assertEqual(stage_drops, {'hermes_turn_stage_histogram_cap_drops': 0.,
                                      'hermes_turn_stage_histogram_range_drops': 0.})
        self.assertGreater(json.loads(raw)['drops']['cap'], 0)
        self.assertLessEqual(json.loads(raw)['physical'] + 4 + 273, 1600)

    def test_stage_overflow_loss_is_visible_and_does_not_erase_totals(self):
        rows = [('hermes_turn_stage_seconds', {'stage': 'send_hub', 'host': f'h{i}'}, .5) for i in range(20)]
        raw, first = histogram.update(None, rows)
        self.assertEqual(sum(int(p['count']) for n, p in first[1] if n == 'hermes_turn_stage_seconds'), 12)
        losses = {n: p['asDouble'] for n, p in first[1] if n.startswith('hermes_turn_stage_histogram_')}
        self.assertEqual(losses['hermes_turn_stage_histogram_cap_drops'], 8)
        _, again = histogram.update(raw, [])
        self.assertEqual(first[0], again[0])
        self.assertEqual(losses, {n: p['asDouble'] for n, p in again[1] if n.startswith('hermes_turn_stage_histogram_')})
