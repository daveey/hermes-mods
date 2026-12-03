"""Wide lifetime spread must not spend canonical quantile cardinality."""
import json
import math
import random
import unittest
from test_canonical import Canonical, canonical, store_module, sample, values, UNTIL


class LifetimeBudget(Canonical):
    def test_wide_sliding_windows_and_arrival_saturation_cannot_starve_canonical(self):
        rng = random.Random(51)
        # Saturate the separate diagnostic stream first, as in review reproduction F.
        self.store.observe_export_histograms([
            ('hermes_latency_seconds', {'metric': f'm{i % 17}', 'host': str(i % 3)},
             rng.lognormvariate(0, 1)) for i in range(20000)])
        arrival = self.store.meta_get('otlp.histogram.v3')
        self.assertEqual(arrival['drops']['cap'], 0)  # the fixed grid admits the realistic 51 labelsets
        # Labelset churn still saturates the diagnostic reservation.
        self.store.observe_export_histograms([
            ('hermes_latency_seconds', {'metric': 'churn', 'host': f'c{i}'}, 1.0) for i in range(200)])
        arrival = self.store.meta_get('otlp.histogram.v3')
        self.assertGreater(arrival['drops']['cap'], 0)
        origin = None
        for tick in range(120):
            until = UNTIL + tick * 60
            # Actual Ledger reconciliation replaces mutable populations, at sigma1.
            for m in range(17):
                metric = f'm{m}'
                rows = [sample(i, until - 100, 1000 * rng.lognormvariate(m % 5 - 1, 1), metric=metric)
                        for i in range(20)]
                self.store.reconcile(rows, {metric}, metric, {}, [], until)
            snap = self.assert_population(until)
            origin = origin or snap[0]
            self.assertEqual(snap[0], origin)
            self.assertEqual(len(snap[1]), 54)
            self.assertEqual(values(snap, 'dropped_series')[0][1], 0)
            self.assertLessEqual(arrival['physical'] + 2 + len(snap[1]), 1600)
        state = self.store.meta_get(canonical.METADATA_NAME)
        self.assertNotIn('admitted', state)
        self.assertEqual(state['drops'], 0)

    def test_rejects_backdated_window_without_changing_origin_or_timestamp(self):
        self.store.ingest([sample(1, UNTIL - 100, 1000)])
        canonical.snapshot(self.store, UNTIL)
        old = self.store.meta_get(canonical.METADATA_NAME)
        with self.assertRaises(ValueError):
            canonical.snapshot(self.store, UNTIL - 60, now=UNTIL + 10)
        self.assertEqual(self.store.meta_get(canonical.METADATA_NAME), old)

    def test_long_metric_is_explicitly_incomplete_and_recovers_same_origin(self):
        self.store.ingest([sample(1, UNTIL - 100, 1000, metric='x' * 513)])
        snap = canonical.snapshot(self.store, UNTIL)
        self.assertEqual(values(snap, 'complete')[0][1], 0)
        self.assertEqual(values(snap, 'dropped_series')[0][1], 1)
        later = canonical.snapshot(self.store, UNTIL + 900)
        self.assertEqual(later[0], snap[0])
        self.assertEqual(values(later, 'complete')[0][1], 1)
        self.assertEqual(values(later, 'dropped_series')[0][1], 0)
