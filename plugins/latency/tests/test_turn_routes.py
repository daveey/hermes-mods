import importlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from test_api import API, api
from test_turn_stages import complete


class TurnRoutes(API):
    def spans(self):
        offset = time.time_ns()-1_500_000_000
        result = []
        for row in complete():
            start = int(row['start_time_unix_nano'])+offset
            end = int(row['end_time_unix_nano'])+offset
            result.append(dict(name=row['metric'], trace_id=row['trace_id'], span_id=row['span_id'],
                               **({'parent_span_id': row['parent_span_id']} if 'parent_span_id' in row else {}),
                               start_time_unix_nano=str(start), end_time_unix_nano=str(end),
                               attributes={'service.name': 'hermes-desktop' if row['metric'] in ('turn.send', 'turn.painted') else 'hermes-gateway',
                                           'host.name': 'fixture', 'hermes.gateway': 'fixture', 'hermes.session_id': 'fixture-turn'}))
        return result

    def test_routes_join_partial_arrival_replay_and_no_histogram_pollution(self):
        spans = self.spans()
        for row in reversed(spans):
            response = self.client.post('/v1/spans', json={'spans': [row]})
            self.assertEqual(response.status_code, 200, response.text)
        response = self.client.get('/v1/series?metric=turn_first').json()['metrics'][0]
        self.assertEqual(response['n'], 0)
        self.assertTrue(response['turn_trace']['complete'])
        self.assertEqual(response['turn_trace']['accounted_ms'], 100)
        self.assertEqual(self.client.post('/v1/spans', json={'spans': spans}).json()['inserted'], 0)
        rows = [r for g in self.client.get('/v1/ledger').json()['groups'] for r in g['rows']]
        self.assertEqual(next(r for r in rows if r['id'] == 'turn_first')['stages'], response['stages'])

    def test_missing_routes_pruning_and_journal_recovery(self):
        spans = self.spans()
        self.assertEqual(self.client.post('/v1/spans', json={'spans': spans[:2]}).status_code, 200)
        view = self.client.get('/v1/series?metric=turn_first').json()['metrics'][0]
        self.assertFalse(view['turn_trace']['complete'])
        self.assertEqual([s['dur_ms'] for s in view['stages']], [10, None, None, None])
        turns = importlib.import_module(api.pkg().__name__+'.turn_stages')
        bridge = importlib.import_module(api.pkg().__name__+'.spans')
        collectors = importlib.import_module(api.pkg().__name__+'.collectors')
        _, _, store, _ = api.services()
        path = self.root/'stages.jsonl'
        path.write_text(''.join(json.dumps(bridge.validate_span(s))+'\n' for s in spans[2:]))
        collectors.collect_journals([path], store, [], time.time())
        self.assertTrue(turns.latest(store, 0, time.time())['complete'])
        collectors.collect_journals([path], store, [], time.time())
        turns.ingest(store, [], time.time()+3601)
        self.assertIsNone(turns.latest(store, 0, time.time()+3601)['trace_id'])

    def test_default_sampler_discovers_native_turn_journal_without_custom_metric(self):
        spans = self.spans()
        bridge = importlib.import_module(api.pkg().__name__+'.spans')
        sampler = importlib.import_module(api.pkg().__name__+'.sampler')
        turns = importlib.import_module(api.pkg().__name__+'.turn_stages')
        _, definitions, store, _ = api.services()
        self.assertFalse(any(d['source'] == 'request-stages' for d in definitions.registry(self.root)))
        # Desktop posts only the root and painted point; the native gateway
        # writes the three middle points to its ordinary request-stage journal.
        self.assertEqual(self.client.post('/v1/spans', json={'spans': [spans[0], spans[-1]]}).status_code, 200)
        folder = self.root/'logs'
        folder.mkdir(exist_ok=True)
        path = folder/'request-stages-123.jsonl'
        native = [{**bridge.validate_span(s), 'stage': s['name'], 'seq': i,
                   'boot': 'native-boot', 'pid': 123, 'utc_ns': int(s['start_time_unix_nano']),
                   'mono_ns': 12345+i, 'dropped': 0, 'io_lost': 0}
                  for i, s in enumerate(spans[1:-1])]
        path.write_text(''.join(json.dumps(row)+'\n' for row in native))
        now = time.time()
        result = sampler.cycle(self.root, store, now, include_github=False)
        self.assertEqual(result['errors'], {})
        trace = turns.latest(store, 0, now)
        self.assertTrue(trace['complete'], trace)
        self.assertEqual([s['dur_ms'] for s in trace['stages']], [10, 20, 60, 10])
        self.assertEqual(store.view('turn_first', 0, now)['n'], 0)
        sampler.cycle(self.root, store, now, include_github=False)
        with store._connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM turn_spans').fetchone()[0], 5)

    def test_default_journals_do_not_pair_and_unchanged_files_do_no_projection_io(self):
        collectors = importlib.import_module(api.pkg().__name__+'.collectors')
        _, _, store, _ = api.services()
        path = self.root/'request-stages-default.jsonl'
        now = time.time()
        path.write_text(''.join(json.dumps(dict(boot='boot', id=str(i), stage='ingress',
                         utc_ns=int(now*1e9), mono_ns=i, method='GET', path='/api/board'))+'\n'
                         for i in range(1000)))
        class NonPair(dict):
            def __getitem__(self, key):
                if key in ('start', 'end'):
                    raise AssertionError('non-pair definition used for HTTP pairing')
                return super().__getitem__(key)
        definitions = [NonPair(id='other', source='desktop')]
        with patch.object(store, 'meta_set', wraps=store.meta_set) as meta, \
             patch.object(store, 'meta_get', side_effect=AssertionError('default pairing meta read')):
            collectors.collect_journals([path], store, definitions, now)
            self.assertFalse(any(c.args[0] == 'stage_pending' for c in meta.call_args_list))
        self.assertIsNone(store.meta_get('stage_pending'))
        with patch.object(store, 'meta_get', side_effect=AssertionError('unchanged meta read')), \
             patch.object(store, 'meta_set', side_effect=AssertionError('unchanged meta write')), \
             patch.object(store, 'ingest', side_effect=AssertionError('unchanged cursor write')):
            self.assertEqual(collectors.collect_journals([path], store, definitions, now+1), 0)

    def test_invalid_turn_does_not_poison_cursor_and_expired_replay_is_not_exported(self):
        collectors = importlib.import_module(api.pkg().__name__+'.collectors')
        turns = importlib.import_module(api.pkg().__name__+'.turn_stages')
        bridge = importlib.import_module(api.pkg().__name__+'.spans')
        exporter = importlib.import_module(api.pkg().__name__+'.exporter')
        _, _, store, _ = api.services()
        samples = [bridge.validate_span(s) for s in self.spans()]
        bad = {**samples[1], 'parent_span_id': samples[1]['span_id']}
        a, b = self.root/'a.jsonl', self.root/'b.jsonl'
        a.write_text(json.dumps(bad)+'\n')
        b.write_text(''.join(json.dumps(s)+'\n' for s in samples))
        now = time.time()
        with patch.object(exporter, 'enqueue') as enqueue:
            collectors.collect_journals([a, b], store, [], now)
            self.assertTrue(turns.latest(store, 0, now)['complete'])
            self.assertEqual(len(enqueue.call_args.args[0]), 5)
            # Force a real replay from offset 0, rather than an unchanged-file read.
            a.unlink()
            b.write_text(b.read_text()+json.dumps(bad)+'\n')
            fresh = self.root/'replay.jsonl'
            fresh.write_bytes(b.read_bytes())
            collectors.collect_journals([fresh], store, [], now)
            with store._connection() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM turn_spans').fetchone()[0], 5)
            # Prune before replay: retained rows would hide a missing expiry
            # filter through INSERT OR IGNORE deduplication.
            turns.ingest(store, [], now+3602)
            with store._connection() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM turn_spans').fetchone()[0], 0)
            enqueue.reset_mock()
            # A different registry/source cursor re-reads the complete journal.
            collectors.collect_journals([b], store, [{'id':'other','source':'desktop'}], now+3602)
            self.assertIsNone(turns.latest(store, 0, now+3602)['trace_id'])
            enqueue.assert_not_called()

    def test_journal_rows_newer_than_cycle_start_are_not_consumed_and_lost(self):
        collectors = importlib.import_module(api.pkg().__name__+'.collectors')
        turns = importlib.import_module(api.pkg().__name__+'.turn_stages')
        bridge = importlib.import_module(api.pkg().__name__+'.spans')
        _, _, store, _ = api.services()
        samples = [bridge.validate_span(s) for s in self.spans()]
        path = self.root/'during-cycle.jsonl'
        path.write_text(''.join(json.dumps(s)+'\n' for s in samples))
        began = min(s['start'] for s in samples)-1
        collectors.collect_journals([path], store, [], began)
        # A live gateway can append these after the sampler captures cycle.now.
        # The committed cursor must not permanently lose those valid points.
        self.assertTrue(turns.latest(store, 0, time.time())['complete'])

    def test_actual_exporter_delivers_one_trace_with_root_parent_links(self):
        received = []
        arrived = threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                if self.path.endswith('/v1/metrics'):
                    self.send_response(200)
                    self.end_headers()
                    return
                received.append(json.loads(raw))
                self.send_response(200)
                self.end_headers()
                arrived.set()
            def log_message(self, format, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        exporter = importlib.import_module(api.pkg().__name__+'.exporter')
        try:
            url = f'http://127.0.0.1:{server.server_port}/v1/traces'
            with patch.object(exporter, 'configured_url', return_value=url), \
                 patch.object(exporter, 'configured_token_file', return_value=''):
                response = self.client.post('/v1/spans', json={'spans': self.spans()})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(arrived.wait(3), 'OTLP stub did not receive actual exporter request')
            exported = [s for r in received if 'resourceSpans' in r for resource in r['resourceSpans'] for scope in resource['scopeSpans'] for s in scope['spans']]
            self.assertEqual(len(exported), 5)
            self.assertEqual({s['traceId'] for s in exported}, {'a'*32})
            root = next(s for s in exported if s['name'] == 'turn.send')
            self.assertFalse(root.get('parentSpanId'))
            self.assertEqual({s['parentSpanId'] for s in exported if s is not root}, {root['spanId']})
        finally:
            server.shutdown()
            server.server_close()
            worker.join(3)
