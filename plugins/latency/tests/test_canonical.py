"""Canonical full Ledger event-window population, including mutable corrections."""
import importlib
import json
import math
import random
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_api import api
from proto_decode import fields

pkg = api.pkg().__name__
canonical = importlib.import_module(pkg + '.canonical')
store_module = importlib.import_module(pkg + '.store')
UNTIL = 1800000600


def sample(i, start, dur, host='a', metric='m'):
    return dict(id=f'{metric}-{host}-{i}', metric=metric, host=host, gateway='g', start=start, dur_ms=dur)


def decode_gauges(raw):
    out = {}
    for resource in fields(raw)[1]:
        for scope in fields(resource)[2]:
            for metric in fields(scope)[2]:
                m = fields(metric)
                for point in fields(m[5][0])[1]:
                    p = fields(point)
                    attrs = {}
                    for attr in p.get(7, []):
                        a = fields(attr)
                        attrs[a[1][0].decode()] = fields(a[2][0])[1][0].decode()
                    out.setdefault(m[1][0].decode(), []).append(
                        (attrs, struct.unpack('<d', p[4][0])[0], struct.unpack('<Q', p[3][0])[0]))
    return out


def values(snap, suffix):
    return [(dict((a['key'], a['value']['stringValue']) for a in p['attributes']), p['asDouble'])
            for n, p in snap[1] if n == canonical.PREFIX + suffix]


class Canonical(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = store_module.Store(Path(self.temp.name) / 'l.db')

    def tearDown(self):
        self.temp.cleanup()

    def assert_population(self, until=UNTIL):
        snap = canonical.snapshot(self.store, until)
        self.assertEqual(values(snap, 'complete')[0][1], 1)
        for labels, count in values(snap, 'count'):
            view = self.store.view(labels['metric'], until - 900, until)
            self.assertEqual(count, view['n'])
            for attrs, value in values(snap, 'quantile_log2_seconds'):
                if attrs['metric'] == labels['metric']:
                    key = {'0.5': 'p50', '0.9': 'p90'}[attrs['quantile']]
                    want = (view[key] / 1000) if view[key] is not None else 0
                    got = math.exp2(value)
                    self.assertLessEqual(abs(got / want - 1), 1e-12) if want else self.assertEqual(got, 0)
        return snap

    def test_full_17_metrics_hosts_late_backfill_and_mutable_retractions(self):
        rng = random.Random(3)
        for i in range(17):
            metric = f'm{i}'
            rows = [sample(j, UNTIL - 800 + j, rng.lognormvariate(8, .1), host=rng.choice('abc'), metric=metric) for j in range(100)]
            self.store.reconcile(rows, {metric}, metric, {}, [], UNTIL)
        first = self.assert_population()
        # Late in-window versus old-start backfill, both discovered in same scan.
        self.store.ingest([sample(999, UNTIL - 100, 1000), sample(1000, UNTIL - 3000, 90000)])
        self.assert_population()
        self.store.reconcile([sample(0, UNTIL - 100, 90000, metric='m0')], {'m0'}, 'm0', {},
                             [f'm0-{host}-{j}' for host in 'abc' for j in range(100)], UNTIL)
        changed = self.assert_population()
        self.assertEqual(dict((a['metric'], n) for a,n in values(changed, 'count'))['m0'], 1)
        self.assertEqual(first[0], changed[0])
        self.assert_population(UNTIL + 900)

    def test_count_drops_caps_tombstones_and_wire_bounds(self):
        self.store.ingest([sample(i, UNTIL - 100, 10 ** i, metric=f'm{i}') for i in range(6)])
        with patch.object(canonical, 'MAX_SERIES', 6):
            snap = canonical.snapshot(self.store, UNTIL)
        self.assertEqual(len(snap[1]), 6)
        self.assertEqual(values(snap, 'complete')[0][1], 0)
        self.assertGreater(values(snap, 'dropped_series')[0][1], 0)
        later = canonical.snapshot(self.store, UNTIL + 900)
        self.assertTrue(all(n == 0 for _, n in values(later, 'count')))
        self.assertEqual(values(later, 'dropped_series')[0][1], 0)
        body = canonical.encode(canonical.payload(snap))
        got = decode_gauges(body)
        self.assertEqual(got[canonical.PREFIX + 'complete'][0][1], 0)
        self.assertLessEqual(len(body), 256 * 1024)

    def test_window_coverage_and_alignment_fail_closed(self):
        self.store.ingest([sample(1, UNTIL - 100, 1000)])
        self.store.meta_set('hist_min_since', UNTIL - 300)
        snap = canonical.snapshot(self.store, UNTIL)
        self.assertEqual(values(snap, 'complete')[0][1], 0)
        self.assertFalse(values(snap, 'bucket_count'))
        with self.assertRaises(ValueError):
            canonical.snapshot(self.store, UNTIL + .1)

    def test_restart_and_rollback_do_not_replace_newer_delivery_timestamp(self):
        self.store.ingest([sample(1, UNTIL - 100, 1000)])
        first = canonical.snapshot(self.store, UNTIL)
        again = canonical.snapshot(self.store, UNTIL, now=UNTIL - 1)
        self.assertEqual(first[0], again[0])
        self.assertLess(int(first[1][0][1]['timeUnixNano']), int(again[1][0][1]['timeUnixNano']))

    def test_quantized_90day_and_positive_subnormal_are_not_zero_or_rejected(self):
        seconds = (0, math.ulp(0.0), 90 * 86400)
        self.store.ingest([sample(i, UNTIL - 100, v * 1000) for i, v in enumerate(seconds)])
        snap = self.assert_population()
        self.assertEqual(values(snap, 'count')[0][1], 3)
        self.assertFalse(values(snap, 'bucket_count'))

    def test_unrepresentable_unit_conversion_is_incomplete_not_a_fake_zero(self):
        self.store.ingest([sample(1, UNTIL - 100, math.ulp(0.0))])
        snap = canonical.snapshot(self.store, UNTIL)
        self.assertEqual(values(snap, 'complete')[0][1], 0)
        self.assertFalse(values(snap, 'bucket_count'))

    def test_opt_in_is_strict_and_state_file_never_redirects_population(self):
        import sys
        import types
        exporter = importlib.import_module(pkg + '.exporter')
        config = types.ModuleType('hermes_cli.config')
        self.store.ingest([sample(1, UNTIL - 100, 1000)])
        for enabled in (None, False, 'true', True):
            config.load_config = lambda: {'latency': {'otlp_export_ledger_window': enabled}}
            with (patch.dict(sys.modules, {'hermes_cli.config': config}),
                  patch.object(exporter, '_target', return_value=('http://collector/opentelemetry/v1/traces', '')),
                  patch.object(exporter, 'configured_state_file', return_value='/must/not/be/opened'),
                  patch.object(exporter, '_submit', return_value=True) as submit):
                self.assertEqual(exporter.export_canonical(self.store, UNTIL + 10), enabled is True)
                if enabled is True:
                    self.assertEqual(submit.call_count, 1)
                    envelope = json.loads(submit.call_args.args[1])
                    # Queued JSON stays inspectable until receiver-clock admission;
                    # the worker then encodes the identical OTLP gauge envelope.
                    wire = importlib.import_module(pkg + '.otlp_metrics')
                    decoded = decode_gauges(wire.encode(envelope))
                    self.assertEqual(decoded[canonical.PREFIX + 'count'][0][1], 1)
                else:
                    submit.assert_not_called()

    def test_canonical_and_arrival_independent_allocations_fit_receiver_budget(self):
        rows = [(f'm{i}', 'host', store_module._bucket(1000 * math.exp2(j / 16)), 1)
                for i in range(17) for j in range(100)]
        # Use the real store lock/read/write path, not two independent caps.
        self.store.ingest([sample(i * 100 + j, UNTIL - 100, store_module._edge(b), metric=m)
                           for i, (m, host, b, n) in enumerate(rows) for j in [0]])
        canonical.snapshot(self.store, UNTIL)
        state = self.store.meta_get(canonical.METADATA_NAME)
        reserved = 3 + 3 * len(state['metrics'])
        self.store.observe_export_histograms([('hermes_latency_seconds', {'metric': 'arrival', 'host': 'host'}, 1)])
        arrival = self.store.meta_get('otlp.histogram.v3')
        self.assertLessEqual(reserved + arrival['physical'], 1600)
        self.assertEqual(arrival['drops']['cap'], 0)
        self.assertLessEqual(reserved + arrival['physical'] + 2, 1600)

    def test_maximum_snapshot_is_one_bounded_wire_payload(self):
        raw = None
        names = list(canonical.SUPPORTED_METRICS) + ['m' + str(i).zfill(511) for i in range(90 - len(canonical.SUPPORTED_METRICS))]
        rows = [(name, 'host', store_module._bucket(1000), 1) for name in names]
        raw, snap = canonical.update(raw, rows, 0, UNTIL, UNTIL)
        self.assertEqual(len(snap[1]), canonical.MAX_SERIES)
        self.assertLess(len(canonical.encode(canonical.payload(snap))), 256 * 1024)
        self.assertEqual(3 * len(json.loads(raw)['metrics']) + 3, canonical.MAX_SERIES)

    def test_maximum_utf8_names_fit_actual_canonical_queue_not_only_protobuf(self):
        import sys
        import types
        exporter = importlib.import_module(pkg + '.exporter')
        config = types.ModuleType('hermes_cli.config')
        config.load_config = lambda: {'latency': {'otlp_export_ledger_window': True}}
        for char in ('x', '\u00e9', '\U0001f600', '"', '\\', '\n', '\r', '\t', '\u0001', '\u001f'):
            repetitions = min(508 // len(char.encode('utf-8')),
                              1020 // (len(json.dumps(char, ensure_ascii=False).encode('utf-8')) - 2))
            names = list(canonical.SUPPORTED_METRICS) + [
                str(i).zfill(4) + char * repetitions
                for i in range(canonical.MAX_METRICS - len(canonical.SUPPORTED_METRICS))]
            rows = [(name, 'host', store_module._bucket(1000), 1) for name in names]
            _, snap = canonical.update(None, rows, 0, UNTIL, UNTIL)
            self.assertEqual(len(snap[1]), canonical.MAX_SERIES)
            queued = []
            def submit(url, body, token_file):
                queued.append(body)
                return len(body) <= exporter.MAX_PAYLOAD
            with (patch.dict(sys.modules, {'hermes_cli.config': config}),
                  patch.object(exporter, '_target', return_value=('http://collector/opentelemetry/v1/traces', '')),
                  patch.object(canonical, 'snapshot', return_value=snap),
                  patch.object(exporter, '_submit', side_effect=submit)):
                self.assertTrue(exporter.export_canonical(self.store, UNTIL), char)
            self.assertEqual(len(queued), 1)
            self.assertLessEqual(len(queued[0]), exporter.MAX_PAYLOAD)
            self.assertEqual(json.loads(queued[0]), canonical.payload(snap))
            self.assertEqual(len(decode_gauges(canonical.encode(json.loads(queued[0])))[canonical.PREFIX + 'count']), 90)

    def test_json_name_cap_rejects_the_first_byte_over_1026(self):
        pairs = [(chr(1) * 170 + 'xxxx', chr(1) * 170 + 'xxxxx'),
                 ('"' * 512, '"' * 511 + chr(1)),
                 ('\n' * 512, '\n' * 510 + chr(31))]
        for fit, over in pairs:
            with self.subTest(over_bytes=len(json.dumps(over).encode())):
                self.assertEqual(len(json.dumps(fit, ensure_ascii=False).encode()), 1026)
                self.assertGreater(len(json.dumps(over, ensure_ascii=False).encode()), 1026)
                self.assertLessEqual(len(over.encode()), 512)
                row = store_module._bucket(1000)
                raw, snap = canonical.update(None, [(fit, 'h', row, 1), (over, 'h', row, 1)],
                                             0, UNTIL, UNTIL)
                self.assertEqual(list(json.loads(raw)['metrics']), [fit])
                self.assertEqual(values(snap, 'dropped_series'), [({}, 1)])

    def test_existing_state_checks_bad_name_after_a_fitting_name(self):
        row = store_module._bucket(1000)
        raw, _ = canonical.update(None, [('a', 'h', row, 1)], 0, UNTIL, UNTIL)
        state = json.loads(raw)
        state['metrics']['zzzz' + chr(1) * 300] = 1
        state['metrics']['zzzzz'] = 1  # bad name is between fitting names in both orders
        with self.assertRaisesRegex(ValueError, 'metric encoding requires operator review'):
            canonical.update(json.dumps(state), [('a', 'h', row, 1)],
                             0, UNTIL + 60, UNTIL + 60)

    def test_json_expanding_names_are_counted_not_admitted_and_recover_without_reset(self):
        for char in ('\u0001', '\u001f'):
            bad = char * 512
            rows = [('safe', 'host', store_module._bucket(1000), 1),
                    (bad, 'host', store_module._bucket(1000), 1)]
            raw, snap = canonical.update(None, rows, 0, UNTIL, UNTIL)
            state = json.loads(raw)
            self.assertEqual(state['metrics'], {'safe': 1})
            self.assertEqual(values(snap, 'complete'), [({}, 0)])
            self.assertEqual(values(snap, 'dropped_series'), [({}, 1)])
            raw2, recovered = canonical.update(raw, rows[:1], 0, UNTIL + 60, UNTIL + 60)
            self.assertEqual(json.loads(raw2)['origin'], state['origin'])
            self.assertEqual(json.loads(raw2)['drops'], 1)
            self.assertEqual(values(recovered, 'complete'), [({}, 1)])
            self.assertEqual(values(recovered, 'dropped_series'), [({}, 0)])

    def test_previously_admitted_json_expanding_name_refuses_without_mutating_state(self):
        self.store.ingest([sample(1, UNTIL - 100, 1000)])
        canonical.snapshot(self.store, UNTIL)
        state = self.store.meta_get(canonical.METADATA_NAME)
        state['metrics']['\u0001' * 512] = 1
        self.store.meta_set(canonical.METADATA_NAME, state)
        with self.assertLogs(canonical.__name__, level='WARNING') as logs:
            with self.assertRaisesRegex(ValueError, 'operator review'):
                canonical.snapshot(self.store, UNTIL + 60)
        self.assertEqual(self.store.meta_get(canonical.METADATA_NAME), state)
        self.assertIn('canonical metric encoding requires operator review', logs.output[0])
        self.assertNotIn('\u0001', ''.join(logs.output))
