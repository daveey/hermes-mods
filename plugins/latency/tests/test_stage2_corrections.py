"""Substantive review regressions, through durable store transactions."""
import json
from test_canonical import Canonical, canonical, UNTIL, sample, values


class Corrections(Canonical):
    def test_two_forward_day_ticks_do_not_poison_normal_windows(self):
        canonical.snapshot(self.store, UNTIL)
        canonical.snapshot(self.store, UNTIL + 86400)
        canonical.snapshot(self.store, UNTIL + 86460)
        normal = canonical.snapshot(self.store, UNTIL + 120)
        self.assertEqual(values(normal, 'complete')[0][1], 1)

    def test_shipped_metric_reserved_after_custom_lifetime_domain_is_full(self):
        from pathlib import Path
        registry = __import__(canonical.__package__ + '.registry', fromlist=['load_yaml'])
        shipped = {m['id'] for m in registry.load_yaml(Path(canonical.__file__).with_name('metrics.yaml'))['metrics']}
        # 70 supported custom slots + 20 reserved shipped names. Idle custom
        # names must never prevent the first observation of a shipped metric.
        old = [('custom' + str(i), 'h', 1, 1) for i in range(90)]
        raw, first = canonical.update(None, old, 0, UNTIL, UNTIL)
        self.assertEqual(values(first, 'complete')[0][1], 0)
        raw, later = canonical.update(raw, [('ui.session_switch', 'h', 1, 1)], 0, UNTIL + 900, UNTIL + 900)
        self.assertEqual(values(later, 'complete')[0][1], 1)
        self.assertEqual(first[0], later[0])
        self.assertIn('ui.session_switch', json.loads(raw)['metrics'])

    def test_single_forward_day_does_not_poison_following_windows(self):
        self.store.ingest([sample(1, UNTIL - 100, 1000)])
        first = canonical.snapshot(self.store, UNTIL)
        leap = canonical.snapshot(self.store, UNTIL + 86400)
        self.assertEqual(values(leap, 'complete')[0][1], 0)
        self.assertLessEqual(int(leap[1][0][1]['timeUnixNano']), (UNTIL + 60) * 10**9)
        normal = canonical.snapshot(self.store, UNTIL + 60)
        self.assertEqual(values(normal, 'complete')[0][1], 1)
        self.assertEqual(normal[0], first[0])

    def test_long_idle_uses_independent_elapsed_monotonic_witness(self):
        from unittest.mock import patch
        with patch.object(canonical.time, 'monotonic', return_value=100):
            first = canonical.snapshot(self.store, UNTIL)
        with patch.object(canonical.time, 'monotonic', return_value=86500):
            resumed = canonical.snapshot(self.store, UNTIL + 86400)
        self.assertEqual(values(resumed, 'complete')[0][1], 1)
        self.assertEqual(first[0], resumed[0])

    def test_legacy_overbudget_canonical_refused_without_deleting_state(self):
        legacy = dict(origin='old-origin', admitted={'old-bucket': 1}, metrics={'m': 1}, drops=17, at=0)
        self.store.meta_set(canonical.METADATA_NAME, legacy)
        with self.assertRaisesRegex(ValueError, 'legacy'):
            canonical.snapshot(self.store, UNTIL)
        self.assertEqual(self.store.meta_get(canonical.METADATA_NAME), legacy)

    def test_future_end_refused_without_poisoning_state(self):
        canonical.snapshot(self.store, UNTIL)
        old = self.store.meta_get(canonical.METADATA_NAME)
        with self.assertRaisesRegex(ValueError, 'future'):
            canonical.snapshot(self.store, UNTIL + 120, now=UNTIL)
        self.assertEqual(self.store.meta_get(canonical.METADATA_NAME), old)
