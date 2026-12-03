"""Fixed bounded arrival-histogram domain: realistic fleet spread stays usable.

Lifetime first-come sparse scale-5 admission let wide, realistic duration
spreads consume the 1325-series budget and permanently censor later stages.
These tests pin the replacement: a fixed scale-0 grid with a documented
domain, worst-case reservation per labelset, honest counts and legacy refusal.
"""
import json
import math
import random
import unittest

from test_histogram_state import histogram, exporter
from test_api import api

STAGES = ['hermes_turn_stage_seconds', 'stage']
LATENCY = ['hermes_latency_seconds', 'metric']
HOSTS = ['alpha', 'beta', 'gamma']
# Bounded fixture: 13 metric names + four actual stages x three hosts = 51 rows.
# This is not a claim that the full live registry has only 17 names.
NAMES = [(LATENCY, f'metric{i}') for i in range(13)] + [(STAGES, f'stage{i}') for i in range(4)]


def point_quantile(point, q):
    """Prometheus/VM-style linear interpolation over a scale-0 OTLP datapoint."""
    assert point['scale'] == 0
    threshold = point['zeroThreshold']
    positive = point['positive']
    counts = [int(point['zeroCount'])] + [int(n) for n in positive['bucketCounts']]
    rank, seen = q * sum(counts), counts[0]
    if rank <= seen:
        return threshold * rank / seen if seen else 0.0
    for i, n in enumerate(counts[1:]):
        if n and seen + n >= rank:
            lower, upper = 2.0 ** (positive['offset'] + i), 2.0 ** (positive['offset'] + i + 1)
            return lower + (upper - lower) * (rank - seen) / n
        seen += n
    raise AssertionError('empty histogram')


def exact_quantile(values, q):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * q) - 1)]


def population(total=200_000, seed=6159):
    rng = random.Random(seed)
    spec = []
    for i, ((metric, label), name) in enumerate(NAMES):
        for h, host in enumerate(HOSTS):
            median = 0.02 * 3000 ** (((i * 3 + h) % 17) / 16)  # 20 ms .. 60 s
            spec.append((metric, {label: name, 'host': host}, median))
    observations = []
    for _ in range(total):
        metric, labels, median = rng.choice(spec)
        observations.append((metric, labels, rng.lognormvariate(math.log(median), 1.2)))
    return observations


def feed(observations, batch=5000):
    raw = None
    snapshot = None
    for start in range(0, len(observations), batch):
        raw, snapshot = histogram.update(raw, observations[start:start + batch])
    return raw, snapshot


class FixedDomain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.observations = population()
        cls.raw, cls.snapshot = feed(cls.observations)
        cls.state = json.loads(cls.raw)

    def test_realistic_fleet_is_fully_admitted_with_no_loss(self):
        """RED on scale-5 first-come admission: wide spread exhausted the cap."""
        total = len(self.observations)
        in_domain = sum(1 for _, _, v in self.observations if v <= histogram.MAX_SECONDS)
        self.assertEqual(len(self.state['rows']), 51)
        self.assertEqual(self.state['drops']['cap'], 0)
        self.assertEqual(self.state['drops']['range'], total - in_domain)
        self.assertEqual(sum(r['count'] for r in self.state['rows'].values()), in_domain)
        self.assertLessEqual(self.state['physical'], histogram.PHYSICAL_SERIES)
        points = [p for n, p in self.snapshot[1] if n in ('hermes_latency_seconds', 'hermes_turn_stage_seconds')]
        self.assertEqual(sum(int(p['count']) for p in points), in_domain)
        for name in ('hermes_latency_seconds', 'hermes_turn_stage_seconds'):
            self.assertTrue(any(n == name for n, _ in self.snapshot[1]), name)

    def test_quantiles_have_explicit_bounded_error_and_headroom(self):
        """Linear interpolation inside factor-2 buckets, vs exact in-domain data."""
        by_key = {}
        for name, labels, v in self.observations:
            if v <= histogram.MAX_SECONDS:
                by_key.setdefault(json.dumps([name, sorted(labels.items())], separators=(',', ':')), []).append(v)
        worst = 0.0
        for name, point in self.snapshot[1]:
            if 'positive' not in point:
                continue
            labels = sorted((a['key'], a['value']['stringValue']) for a in point['attributes'])
            values = by_key[json.dumps([name, labels], separators=(',', ':'))]
            for q in (.5, .9):
                got, want = point_quantile(point, q), exact_quantile(values, q)
                worst = max(worst, abs(got / want - 1))
        print('WORST_REL_QUANTILE_ERROR', round(worst, 4))
        self.assertLessEqual(worst, MAX_RELATIVE_ERROR)
        # Headroom: the bound is a documented ceiling, not a tuned-to-pass edge.
        self.assertLess(worst, .75 * MAX_RELATIVE_ERROR)

    def test_physical_reservation_is_worst_case_and_fits_budget_exactly(self):
        self.assertEqual(histogram.ROW_COST, 3 + histogram.BUCKETS)
        self.assertLessEqual(histogram.MAX_SERIES * histogram.ROW_COST, histogram.PHYSICAL_SERIES)
        # 1325 arrival + 2 drop gauges + 273 canonical = 1600 per-store.
        self.assertEqual(histogram.PHYSICAL_SERIES + len(histogram.DROP_GAUGES) + 273, 1600)
        self.assertGreaterEqual(histogram.MAX_SERIES, 51)

    def test_full_occupancy_never_exceeds_reservation_or_drops_a_bucket(self):
        """Every admitted labelset can occupy every bucket at any later time."""
        raw, snapshot = None, None
        rows = [(LATENCY[0], {'metric': f'm{i}', 'host': 'h'}, 1.0) for i in range(histogram.LATENCY_SERIES)]
        raw, _ = histogram.update(raw, rows)
        wide = [(LATENCY[0], {'metric': f'm{i}', 'host': 'h'}, 2.0 ** (k + .5))
                for i in range(histogram.LATENCY_SERIES) for k in range(histogram.MIN_INDEX, histogram.MAX_INDEX + 1)]
        raw, snapshot = histogram.update(raw, wide)
        state = json.loads(raw)
        self.assertEqual(state['drops'], {'range': 0, 'cap': 0, 'stage_range': 0, 'stage_cap': 0})
        emitted = sum(3 + len(r['buckets']) for r in state['rows'].values())
        self.assertLessEqual(emitted, state['physical'])
        self.assertLessEqual(state['physical'], histogram.PHYSICAL_SERIES)
        raw, _ = histogram.update(raw, [(LATENCY[0], {'metric': 'overflow', 'host': 'h'}, 1.0)])
        self.assertEqual(json.loads(raw)['drops']['cap'], 1)
        self.assertEqual(json.loads(raw)['physical'], state['physical'])

    def test_domain_edges_are_labelled_honestly(self):
        low, high = 2.0 ** histogram.MIN_INDEX, 2.0 ** (histogram.MAX_INDEX + 1)
        self.assertEqual(histogram.MAX_SECONDS, high)
        obs = [(LATENCY[0], {'metric': 'm', 'host': 'h'}, v)
               for v in (0, low, math.nextafter(low, 1), 1.0, high, math.nextafter(high, math.inf), -1, math.nan)]
        raw, snapshot = histogram.update(None, obs)
        state = json.loads(raw)
        row = next(iter(state['rows'].values()))
        self.assertEqual(row['zero'], 2)  # exact zero and <= threshold, declared by zeroThreshold
        self.assertEqual(state['drops'], {'range': 3, 'cap': 0, 'stage_range': 0, 'stage_cap': 0})
        self.assertEqual(row['count'], 5)
        point = snapshot[1][0][1]
        self.assertEqual((point['scale'], point['zeroThreshold']), (0, low))
        self.assertEqual(int(point['count']), 5)
        self.assertEqual(int(point['zeroCount']) + sum(map(int, point['positive']['bucketCounts'])), 5)
        self.assertEqual((point['positive']['offset'], len(point['positive']['bucketCounts'])),
                         (histogram.MIN_INDEX, histogram.BUCKETS))
        self.assertEqual(point['positive']['bucketCounts'][-1], '1')  # exactly 4096 in the last bucket

    def test_scale_zero_index_matches_closed_form_at_all_edges(self):
        for k in range(histogram.MIN_INDEX, histogram.MAX_INDEX + 1):
            edge = 2.0 ** (k + 1)
            self.assertEqual(histogram.domain_index(edge), k)
            self.assertEqual(histogram.domain_index(math.nextafter(edge, 0)), k)
            if k < histogram.MAX_INDEX:
                self.assertEqual(histogram.domain_index(math.nextafter(edge, math.inf)), k + 1)

    def test_grid_never_changes_so_receiver_series_are_bounded_for_life(self):
        """Minted (name, vmrange) identities are a subset of a fixed finite grid."""
        raw = None
        seen = set()
        rng = random.Random(1)
        for _ in range(20):
            raw, snapshot = histogram.update(raw, [(LATENCY[0], {'metric': 'm', 'host': 'h'}, rng.lognormvariate(0, 4))
                                                    for _ in range(500)])
            for _, p in snapshot[1]:
                if 'positive' in p:
                    self.assertEqual(p['scale'], 0)
                    self.assertEqual(p['zeroThreshold'], 2.0 ** histogram.MIN_INDEX)
                    seen.update(p['positive']['offset'] + i for i, n in enumerate(p['positive']['bucketCounts']) if int(n))
        self.assertTrue(seen <= set(range(histogram.MIN_INDEX, histogram.MAX_INDEX + 1)))


class LegacyRefusal(unittest.TestCase):
    def test_v3_state_is_refused_without_mutation(self):
        legacy = json.dumps({'origin': 'abc', 'start': 1, 'at': 5, 'physical': 7,
                             'drops': {'range': 2, 'cap': 3},
                             'rows': {'k': {'buckets': {'3': 1}, 'zero': 0, 'count': 1, 'sum': 1.0}}}, separators=(',', ':'))
        before = legacy
        with self.assertRaises(histogram.LegacyHistogramState):
            histogram.update(legacy, [(LATENCY[0], {'metric': 'm', 'host': 'h'}, 1.0)])
        self.assertEqual(legacy, before)

    def test_store_refuses_without_rewriting_old_origin_or_losses(self):
        import tempfile
        from pathlib import Path
        import importlib
        store_module = importlib.import_module(api.pkg().__name__ + '.store')
        legacy = json.dumps({'origin': 'abc', 'start': 1, 'at': 5, 'physical': 7,
                             'drops': {'range': 2, 'cap': 3}, 'rows': {}}, separators=(',', ':'))
        with tempfile.TemporaryDirectory() as folder:
            store = store_module.Store(Path(folder) / 's.sqlite')
            store.meta_set(histogram.METADATA_NAME, json.loads(legacy))
            with self.assertRaises(histogram.LegacyHistogramState):
                store.observe_export_histograms([(LATENCY[0], {'metric': 'm', 'host': 'h'}, 1.0)])
            self.assertEqual(store.meta_get(histogram.METADATA_NAME), json.loads(legacy))
            # The exporter swallows the refusal: lossy, never raising into ingestion.
            from unittest.mock import patch
            with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
                 patch.object(exporter, '_submit') as submit:
                self.assertFalse(exporter.export_metrics(stage_observations=[('s', 'h', 1)], store=store))
                submit.assert_not_called()


MAX_RELATIVE_ERROR = .25


if __name__ == '__main__':
    unittest.main()
