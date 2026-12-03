"""OTLP bearer-token auth and histogram metrics, through real routes and a local stub."""
import importlib
import json
import os
import random
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import unittest

from test_api import api
from test_turn_stages import complete

SECRET = 'tok-' + 'x' * 24


class Stub:
    def __init__(self, status=200):
        self.received = []
        self.lock = threading.Condition()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                if self.path.endswith('/v1/metrics'):
                    from proto_decode import decode
                    assert self.headers['Content-Type'] == 'application/x-protobuf'
                    body = decode(raw)
                else:
                    body = json.loads(raw)
                with outer.lock:
                    outer.received.append((self.path, self.headers.get('Authorization'), body))
                    outer.lock.notify_all()
                self.send_response(status)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}/insert/opentelemetry/v1/traces'

    def wait(self, predicate, timeout=4):
        with self.lock:
            self.lock.wait_for(lambda: predicate(self.received), timeout)
            return list(self.received)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)


def points(received, name):
    result = []
    for path, _, body in received:
        for resource in body.get('resourceMetrics', []):
            for scope in resource['scopeMetrics']:
                for metric in scope['metrics']:
                    if metric['name'] == name:
                        result.extend(metric['exponentialHistogram']['dataPoints'])
    return result


def latest(received, name):
    """Last cumulative datapoint per label set (the collector's current view)."""
    result = {}
    for point in points(received, name):
        result[tuple((a['key'], a['value']['stringValue']) for a in point['attributes'])] = point
    return result


def quantile(point, q):
    """Prometheus histogram_quantile on an OTLP datapoint."""
    if 'positive' in point:
        positive = point['positive']
        counts = [int(point['zeroCount'])] + [int(n) for n in positive['bucketCounts']]
        rank, seen = q * int(point['count']), counts[0]
        if rank <= seen:
            return 0.0
        for i, n in enumerate(counts[1:]):
            if n and seen + n >= rank:
                width = 2 ** point.get('scale', 5)
                lower = 2 ** ((positive['offset'] + i) / width)
                upper = 2 ** ((positive['offset'] + i + 1) / width)
                return lower + (upper - lower) * (rank - seen) / n
            seen += n
        raise AssertionError('empty histogram')
    counts = [int(n) for n in point['bucketCounts']]
    bounds = point['explicitBounds']
    rank, seen = q * sum(counts), 0
    for i, n in enumerate(counts):
        if seen + n >= rank and n:
            lower = bounds[i-1] if i else 0.0
            upper = bounds[i] if i < len(bounds) else bounds[-1]
            return lower + (upper-lower) * (rank-seen) / n
        seen += n
    raise AssertionError('empty histogram')


class Harness(unittest.TestCase):
    """The API fixture without inheriting (and re-running) its test methods."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sampler = importlib.import_module(api.pkg().__name__+'.sampler')
        self.mock = patch.object(self.sampler, 'home', return_value=self.root)
        self.mock.start()
        api._cache.clear()
        app = FastAPI()
        app.include_router(api.router)
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.mock.stop()
        self.temp.cleanup()


class ExporterBase(Harness):
    def setUp(self):
        super().setUp()
        self.exporter = importlib.import_module(api.pkg().__name__+'.exporter')
        self.stub = Stub()
        self.tokens = tempfile.TemporaryDirectory()
        self.token_file = Path(self.tokens.name) / 'token'
        self.token_file.write_text(SECRET + '\n')
        self.patches = [patch.object(self.exporter, 'configured_url', side_effect=lambda: self.stub.url),
                        patch.object(self.exporter, 'configured_token_file', side_effect=lambda: str(self.token_file))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.stub.close()
        self.tokens.cleanup()
        super().tearDown()

    def span(self, name='ui.session_switch', ident='a', dur_ms=123):
        start = time.time_ns() - 1_000_000_000
        return dict(trace_id=ident*32, span_id='b'*16, name=name,
                    start_time_unix_nano=str(start), end_time_unix_nano=str(start+dur_ms*1_000_000),
                    attributes={'host.name': 'desktop', 'service.name': 'hermes-desktop', 'hermes.session_id': 'session-1'})


class TokenFile(ExporterBase):
    def test_bearer_on_traces_and_inferred_metrics_endpoints_without_leaking(self):
        response = self.client.post('/v1/spans', json={'spans': [self.span()]})
        self.assertEqual(response.status_code, 200, response.text)
        received = self.stub.wait(lambda r: {p for p, *_ in r} >= {'/insert/opentelemetry/v1/traces', '/opentelemetry/v1/metrics'})
        self.assertEqual({p for p, *_ in received}, {'/insert/opentelemetry/v1/traces', '/opentelemetry/v1/metrics'})
        self.assertEqual({auth for _, auth, _ in received}, {'Bearer ' + SECRET})
        self.assertNotIn(SECRET, response.text)
        self.assertNotIn(SECRET, json.dumps([body for *_, body in received]))

    def test_token_is_reread_for_each_request(self):
        self.client.post('/v1/spans', json={'spans': [self.span(ident='a')]})
        self.stub.wait(lambda r: len(r) >= 2)
        self.token_file.write_text('rotated-token\n')
        self.client.post('/v1/spans', json={'spans': [self.span(ident='c')]})
        received = self.stub.wait(lambda r: len(r) >= 4)
        self.assertEqual([auth for _, auth, _ in received][-2:], ['Bearer rotated-token'] * 2)

    def test_unusable_token_file_exports_nothing_and_ingestion_survives(self):
        for bad in ('', 'two words', 'x'*5000, '\u00e9'):
            with self.subTest(bad=bad[:8]):
                self.token_file.write_text(bad)
                self.assertEqual(self.client.post('/v1/spans', json={'spans': [self.span(ident=str(len(bad) % 9+1))]}).status_code, 200)
        self.token_file.unlink()
        self.assertEqual(self.client.post('/v1/spans', json={'spans': [self.span(ident='f')]}).status_code, 200)
        time.sleep(0.4)
        self.assertEqual(self.stub.received, [], 'never fall back to unauthenticated export')

    def test_unset_token_file_sends_no_authorization_header(self):
        with patch.object(self.exporter, 'configured_token_file', return_value=''):
            self.client.post('/v1/spans', json={'spans': [self.span()]})
            received = self.stub.wait(lambda r: len(r) >= 2)
        self.assertEqual({auth for _, auth, _ in received}, {None})

    def test_invalid_configured_path_refuses_export(self):
        with patch.object(self.exporter, 'configured_token_file', return_value=None):
            self.assertFalse(self.exporter.enqueue([]))
            self.assertFalse(self.exporter.export_metrics([dict(metric='m', host='h', dur_ms=1)]))
        self.assertFalse(hasattr(self.exporter, '_state'))

    def test_failed_delivery_is_not_retried(self):
        self.stub.close()
        self.stub = Stub(status=500)
        self.client.post('/v1/spans', json={'spans': [self.span()]})
        self.stub.wait(lambda r: len(r) >= 2)
        time.sleep(0.5)
        self.assertEqual(len(self.stub.received), 2, 'one traces + one metrics attempt, no retry')

    def test_read_token_limits(self):
        read = self.exporter.read_token
        self.assertEqual(read(str(self.token_file)), SECRET)
        self.assertIsNone(read(self.tokens.name), 'directory')
        self.assertIsNone(read(str(Path(self.tokens.name)/'missing')))
        link = Path(self.tokens.name) / 'link'
        link.symlink_to(self.token_file)  # orchestrator secret mounts are symlinks
        self.assertEqual(read(str(link)), SECRET)
        fifo = Path(self.tokens.name) / 'fifo'
        os.mkfifo(fifo)
        self.assertIsNone(read(str(fifo)), 'non-regular files are never blocked on')


class Config(Harness):
    def configure(self, **values):
        module = types.ModuleType('hermes_cli.config')
        module.load_config = lambda: {'latency': values}
        package = types.ModuleType('hermes_cli')
        return patch.dict(sys.modules, {'hermes_cli': package, 'hermes_cli.config': module})

    def setUp(self):
        super().setUp()
        self.exporter = importlib.import_module(api.pkg().__name__+'.exporter')

    def test_url_userinfo_and_bad_shapes_are_refused(self):
        for url in ('http://user:pw@hub:8427/v1/traces', 'http://user@hub:8427/v1/traces',
                    'http://:pw@hub:8427/v1/traces', 'ftp://hub/v1/traces', 'http://hub:99999/v1/traces',
                    'http://hub/v1/traces#x', 'http://hub/ v1'):
            with self.subTest(url=url), self.configure(otlp_export_url=url):
                self.assertEqual(self.exporter.configured_url(), '')
        with self.configure(otlp_export_url='http://hub:8427/insert/opentelemetry/v1/traces'):
            self.assertEqual(self.exporter.configured_url(), 'http://hub:8427/insert/opentelemetry/v1/traces')

    def test_token_file_setting(self):
        for value, expected in (('', ''), (None, ''), ('/run/secrets/otlp', '/run/secrets/otlp'),
                                ('relative/path', None), (7, None), ('/a\nb', None), ('/' + 'a'*5000, None)):
            with self.subTest(value=str(value)[:12]), self.configure(otlp_export_token_file=value):
                self.assertEqual(self.exporter.configured_token_file(), expected)
        with patch.dict(sys.modules, {'hermes_cli.config': None}):
            self.assertIsNone(self.exporter.configured_token_file(), 'unreadable config fails closed')

    def test_metrics_url_inference(self):
        infer = self.exporter.metrics_url
        self.assertEqual(infer('http://hub:8427/insert/opentelemetry/v1/traces'), 'http://hub:8427/opentelemetry/v1/metrics')
        self.assertEqual(infer('http://127.0.0.1:10428/insert/opentelemetry/v1/traces'), 'http://127.0.0.1:8428/opentelemetry/v1/metrics')
        self.assertEqual(infer('https://c.example/v1/traces?x=1'), 'https://c.example/v1/metrics?x=1')
        self.assertEqual(infer('http://hub/custom'), '')


class Metrics(ExporterBase):
    def test_replays_through_every_door_never_double_count(self):
        otel = importlib.import_module(api.pkg().__name__+'.otel')
        spans = importlib.import_module(api.pkg().__name__+'.spans')
        sample = self.span()
        canonical = spans.validate_span(sample)
        for _ in range(2):
            self.assertEqual(self.client.post('/v1/spans', json={'spans': [sample]}).status_code, 200)
            self.assertEqual(self.client.post('/v1/otlp/traces', json=otel.to_otlp([canonical])).status_code, 200)
        self.client.post('/v1/spans', json={'spans': [self.span(ident='c', dur_ms=500)]})
        received = self.stub.wait(lambda r: sum(int(p['count']) for p in latest(r, 'hermes_latency_seconds').values()) >= 2)
        current = latest(received, 'hermes_latency_seconds')
        self.assertEqual(sum(int(p['count']) for p in current.values()), 2)
        point = current[(('host', 'desktop'), ('metric', 'ui.session_switch'))]
        self.assertEqual(point['count'], '2')
        self.assertAlmostEqual(point['sum'], 0.623, places=6)
        self.assertEqual(sum(map(int, point['positive']['bucketCounts'])), 2)
        self.assertEqual(point['scale'], 0)
        self.assertEqual(point['zeroThreshold'], 2.0 ** -8)

    def test_accepted_list_excludes_ignored_identities(self):
        store_module = importlib.import_module(api.pkg().__name__+'.store')
        store = store_module.Store(self.root / 'x.db')
        sample = dict(id='one', metric='m', start=time.time()-5, dur_ms=10, host='h', gateway='g', attrs={})
        first, second = [], []
        self.assertEqual(store.ingest([sample, sample], accepted=first), 1)
        self.assertEqual(store.ingest([sample], accepted=second), 0)
        self.assertEqual((len(first), second), (1, []))

    def test_no_metrics_when_traces_url_shape_is_unknown(self):
        with patch.object(self.exporter, 'configured_url', return_value=self.stub.url.replace('/v1/traces', '/custom')):
            self.client.post('/v1/spans', json={'spans': [self.span()]})
            received = self.stub.wait(lambda r: len(r) >= 1)
        self.assertEqual([p for p, *_ in received], ['/insert/opentelemetry/custom'])
        self.assertFalse(hasattr(self.exporter, '_state'))

    def test_disabled_exporter_keeps_no_state(self):
        with patch.object(self.exporter, 'configured_url', return_value=''):
            self.client.post('/v1/spans', json={'spans': [self.span()]})
        self.assertFalse(hasattr(self.exporter, '_state'))
        self.assertEqual(self.stub.received, [])

    def test_series_cardinality_and_payload_size_are_bounded(self):
        histogram = importlib.import_module(api.pkg().__name__+'.histogram')
        store_module = importlib.import_module(api.pkg().__name__+'.store')
        store = store_module.Store(self.root / 'bounded.db')
        observations = [('hermes_latency_seconds', {'metric': f'm{i}', 'host': 'h'}, 1.0)
                        for i in range(1000)]
        snapshot = store.observe_export_histograms(observations)
        gauges = set(dict(histogram.DROP_GAUGES).values())
        self.assertEqual(len([n for n, _ in snapshot[1] if n not in gauges]), histogram.LATENCY_SERIES)
        self.assertEqual(histogram.PHYSICAL_SERIES, 1323)
        payloads = list(self.exporter._payloads(snapshot))
        self.assertGreaterEqual(len(payloads), 1)
        self.assertTrue(all(len(p) <= self.exporter.MAX_PAYLOAD for p in payloads))
        # Reopening the same DB does not admit churn labels after saturation.
        again = store_module.Store(store.path).observe_export_histograms(observations)
        self.assertEqual(again[0], snapshot[0])
        self.assertEqual(len([n for n, _ in again[1] if n not in gauges]), histogram.LATENCY_SERIES)
        self.assertEqual({p['count'] for n, p in again[1] if n not in gauges}, {'2'})

    def test_percentiles_within_documented_coarse_bound_of_ledger(self):
        store_module = importlib.import_module(api.pkg().__name__+'.store')
        rng = random.Random(7)
        for scale in (0.05, 0.5, 5.0, 30.0):  # inside the fixed 1ms..4096s domain
            with self.subTest(scale=scale):
                store = store_module.Store(self.root / f'p{scale}.db')
                samples = [dict(id=f'{scale}-{i}', metric='m', start=time.time()-5, dur_ms=rng.lognormvariate(0, 1.2) * scale * 1000,
                                host='h', gateway='g', attrs={}) for i in range(3000)]
                accepted = []
                store.ingest(samples, accepted=accepted)
                with patch.object(self.exporter, 'configured_url', return_value=self.stub.url):
                    self.exporter.export_metrics(latency_samples=accepted, store=store)
                received = self.stub.wait(lambda r: any(int(p['count']) == len(accepted) and abs(p['sum'] - sum(s['dur_ms'] / 1000 for s in accepted)) < 0.001 for p in points(r, 'hermes_latency_seconds')))
                point = [p for p in points(received, 'hermes_latency_seconds') if abs(p['sum'] - sum(s['dur_ms'] / 1000 for s in accepted)) < 0.001][-1]
                hist = {}
                for sample in accepted:
                    bucket = store_module._bucket(sample['dur_ms'])
                    hist[bucket] = hist.get(bucket, 0) + 1
                ledger = store_module._stats(hist)
                for label, q in (('p50', .5), ('p90', .9)):
                    ours, theirs = quantile(point, q), ledger[label] / 1000
                    # Fixed factor-2 grid: documented bound, measured 15.6% worst on 200k points.
                    self.assertLess(abs(ours-theirs) / theirs, 0.25, (label, ours, theirs))


class TurnMetrics(ExporterBase):
    def spans(self):
        offset = time.time_ns()-1_500_000_000
        result = []
        for row in complete():
            result.append(dict(name=row['metric'], trace_id=row['trace_id'], span_id=row['span_id'],
                               **({'parent_span_id': row['parent_span_id']} if 'parent_span_id' in row else {}),
                               start_time_unix_nano=str(int(row['start_time_unix_nano'])+offset),
                               end_time_unix_nano=str(int(row['end_time_unix_nano'])+offset),
                               attributes={'service.name': 'hermes-desktop' if row['metric'] in ('turn.send', 'turn.painted') else 'hermes-gateway',
                                           'host.name': 'fixture', 'hermes.gateway': 'fixture', 'hermes.session_id': 'fixture-turn'}))
        return result

    def test_each_stage_is_observed_once_across_split_arrival_and_replay(self):
        spans = self.spans()
        for row in [spans[4], spans[0], spans[2], spans[0], spans[1], spans[3], spans[3]]:
            self.assertEqual(self.client.post('/v1/spans', json={'spans': [row]}).status_code, 200)
        self.assertEqual(self.client.post('/v1/spans', json={'spans': spans}).status_code, 200)
        received = self.stub.wait(lambda r: sum(int(p['count']) for p in latest(r, 'hermes_turn_stage_seconds').values()) >= 4)
        stages = latest(received, 'hermes_turn_stage_seconds')
        got = {dict(k)['stage']: p for k, p in stages.items()}
        self.assertEqual(set(got), {'send_hub', 'hub_admitted', 'admitted_first_token', 'first_token_painted'})
        self.assertEqual({dict(k)['host'] for k in stages}, {'fixture'})
        for name, seconds in (('send_hub', .010), ('hub_admitted', .020), ('admitted_first_token', .060), ('first_token_painted', .010)):
            self.assertEqual(got[name]['count'], '1', name)
            self.assertAlmostEqual(got[name]['sum'], seconds, places=9)
        # turn.* spans never become ordinary latency observations.
        self.assertEqual(latest(received, 'hermes_latency_seconds'), {})
