import importlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('latency_api_gw_fixture', ROOT / 'dashboard/plugin_api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


def _make_buckets(counts_by_idx):
    b = [0] * 16
    for idx, val in counts_by_idx.items():
        b[idx] = val
    return b


class GatewayExecTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        package = api.pkg()
        self.sampler = importlib.import_module(package.__name__ + '.sampler')
        self.gw = importlib.import_module(package.__name__ + '.gateway_exec')
        self.mock = patch.object(self.sampler, 'home', return_value=self.root)
        self.mock.start()
        api.invalidate_cache()
        app = FastAPI()
        app.include_router(api.router)
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.mock.stop()
        self.temp.cleanup()

    def test_empty_home_returns_clean_payload(self):
        resp = self.client.get('/v1/gateway')
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data['api'], 1)
        self.assertFalse(data['has_execution_timings'])
        self.assertEqual(data['processes'], [])
        self.assertEqual(data['loops'], [])
        self.assertEqual(data['slow_spans'], [])
        self.assertEqual(set(data['categories']), {'http', 'rpc', 'turn_stages', 'api_server', 'control'})

    def test_execution_timings_merge_across_gateway_and_serve(self):
        la_dir = self.root / 'run' / 'loop-accounting'
        la_dir.mkdir(parents=True)
        now = 1796055000.0
        gw_snap = {
            'role': 'gateway',
            'pid': 1001,
            'uptime_s': 1000.0,
            'written_at': now - 5,
            'process': {'cpu_s': 200.0, 'accounted_cpu_s': 160.0},
            'gc': {
                'generations': {
                    '0': {'runs': 500, 'wall_s': 5.0, 'cpu_s': 4.8, 'max_wall_s': 0.02, 'collected': 50000},
                    '2': {'runs': 12, 'wall_s': 8.4, 'cpu_s': 8.1, 'max_wall_s': 0.85, 'collected': 4200},
                }
            },
            'slow_callbacks': {
                'slow_callbacks': 4,
                'threshold_s': 0.1,
                'identities': {'sync_tick': {'count': 4, 'max_s': 0.32, 'wall_s': 0.9}},
            },
            'residual': {
                'unaccounted_cpu_s': 40.0,
                'families': {
                    'AnyIO worker thread': {'cpu_s': 80.0, 'accounted_cpu_s': 50.0, 'unaccounted_cpu_s': 30.0},
                },
            },
            'loops': {
                'session_panel.feed_tick': {'runs': 100, 'skips': 20, 'changes': 10, 'cpu_s': 90.0, 'wall_s': 140.0, 'cpu_max_s': 2.5, 'errors': 1},
            },
            'http': {
                'totals': {'requests_started': 20, 'response_finished': 20, 'failed': 1, 'cancelled': 0, 'inflight': 0, 'request_body_bytes': 1024, 'response_body_bytes': 2 * 1024 * 1024},
                'routes': {
                    'GET /api/sessions': {'requests_started': 20, 'response_finished': 20, 'failed': 1, 'cancelled': 0, 'inflight': 0, 'request_body_bytes': 0, 'response_body_bytes': 2 * 1024 * 1024},
                },
            },
            'execution_timings': {
                'version': 1,
                'bounds_ms': list(self.gw.LATENCY_BOUNDS_MS),
                'categories': {
                    'http': {
                        'totals': {'count': 20, 'errors': 1, 'wall_ms_sum': 1800.0, 'wall_ms_max': 450.0, 'cpu_ms_sum': 600.0, 'ttfb_ms_sum': 1600.0, 'ttfb_ms_max': 420.0, 'queue_ms_sum': 200.0, 'queue_ms_max': 90.0, 'buckets': _make_buckets({5: 10, 6: 8, 8: 2})},
                        'keys': {
                            'GET /api/sessions': {'count': 20, 'errors': 1, 'wall_ms_sum': 1800.0, 'wall_ms_max': 450.0, 'cpu_ms_sum': 600.0, 'ttfb_ms_sum': 1600.0, 'ttfb_ms_max': 420.0, 'queue_ms_sum': 200.0, 'queue_ms_max': 90.0, 'buckets': _make_buckets({5: 10, 6: 8, 8: 2})},
                        },
                    },
                    'rpc': {
                        'totals': {'count': 10, 'errors': 0, 'wall_ms_sum': 250.0, 'wall_ms_max': 80.0, 'cpu_ms_sum': 80.0, 'queue_ms_sum': 40.0, 'queue_ms_max': 15.0, 'buckets': _make_buckets({4: 8, 6: 2})},
                        'keys': {
                            'session.prompt': {'count': 10, 'errors': 0, 'wall_ms_sum': 250.0, 'wall_ms_max': 80.0, 'cpu_ms_sum': 80.0, 'queue_ms_sum': 40.0, 'queue_ms_max': 15.0, 'buckets': _make_buckets({4: 8, 6: 2})},
                        },
                    },
                    'turn_stages': {
                        'totals': {'count': 5, 'errors': 0, 'wall_ms_sum': 9000.0, 'wall_ms_max': 3000.0, 'cpu_ms_sum': 120.0, 'buckets': _make_buckets({9: 3, 11: 2})},
                        'keys': {
                            'llm_api_call': {'count': 5, 'errors': 0, 'wall_ms_sum': 9000.0, 'wall_ms_max': 3000.0, 'cpu_ms_sum': 120.0, 'buckets': _make_buckets({9: 3, 11: 2})},
                        },
                    },
                    'api_server': {'totals': {'count': 0, 'buckets': [0] * 16}, 'keys': {}},
                    'control': {'totals': {'count': 0, 'buckets': [0] * 16}, 'keys': {}},
                },
                'slow_spans': [
                    {'category': 'turn_stages', 'key': 'llm_api_call', 'wall_ms': 3000.0, 'cpu_ms': 25.0, 'at': now - 2},
                ],
            },
        }
        serve_snap = {
            'role': 'serve',
            'pid': 1002,
            'uptime_s': 500.0,
            'written_at': now - 3,
            'process': {'cpu_s': 50.0, 'accounted_cpu_s': 45.0},
            'execution_timings': {
                'version': 1,
                'bounds_ms': list(self.gw.LATENCY_BOUNDS_MS),
                'categories': {
                    'http': {'totals': {'count': 0, 'buckets': [0] * 16}, 'keys': {}},
                    'rpc': {'totals': {'count': 0, 'buckets': [0] * 16}, 'keys': {}},
                    'turn_stages': {'totals': {'count': 0, 'buckets': [0] * 16}, 'keys': {}},
                    'api_server': {
                        'totals': {'count': 4, 'errors': 0, 'wall_ms_sum': 120.0, 'wall_ms_max': 50.0, 'buckets': _make_buckets({4: 3, 5: 1})},
                        'keys': {'POST /v1/chat/completions': {'count': 4, 'errors': 0, 'wall_ms_sum': 120.0, 'wall_ms_max': 50.0, 'buckets': _make_buckets({4: 3, 5: 1})}},
                    },
                    'control': {
                        'totals': {'count': 6, 'errors': 0, 'wall_ms_sum': 30.0, 'wall_ms_max': 10.0, 'buckets': _make_buckets({2: 4, 3: 2})},
                        'keys': {'ping': {'count': 6, 'errors': 0, 'wall_ms_sum': 30.0, 'wall_ms_max': 10.0, 'buckets': _make_buckets({2: 4, 3: 2})}},
                    },
                },
                'slow_spans': [],
            },
        }
        (la_dir / '1001.json').write_text(json.dumps(gw_snap))
        (la_dir / '1002.json').write_text(json.dumps(serve_snap))

        snap = self.gw.snapshot(self.root, now=now)
        self.assertTrue(snap['has_execution_timings'])
        self.assertEqual([p['role'] for p in snap['processes']], ['gateway', 'serve'])
        self.assertEqual(snap['summary']['gen2_runs'], 12)
        self.assertEqual(snap['summary']['gen2_max_wall_ms'], 850.0)
        self.assertEqual(snap['summary']['slow_callbacks'], 4)
        self.assertEqual(snap['summary']['http_requests'], 20)
        self.assertEqual(snap['categories']['http']['source'], 'execution_timings')
        http_row = snap['categories']['http']['rows'][0]
        self.assertEqual(http_row['key'], 'GET /api/sessions')
        self.assertEqual(http_row['p50_ms'], 50.0)
        self.assertEqual(http_row['p90_ms'], 100.0)
        self.assertEqual(http_row['p99_ms'], 500.0)
        self.assertEqual(http_row['total_mb'], 2.0)
        self.assertEqual(snap['categories']['rpc']['rows'][0]['key'], 'session.prompt')
        self.assertEqual(snap['categories']['turn_stages']['rows'][0]['key'], 'llm_api_call')
        self.assertEqual(snap['categories']['api_server']['rows'][0]['key'], 'POST /v1/chat/completions')
        self.assertEqual(snap['categories']['control']['rows'][0]['key'], 'ping')
        self.assertEqual(snap['loops'][0]['name'], 'session_panel.feed_tick')
        self.assertEqual(snap['unaccounted'][0]['family'], 'AnyIO worker thread')
        self.assertEqual(snap['slow_spans'][0]['key'], 'llm_api_call')

    def test_request_stages_fallback_phases_privacy_and_tail_cap(self):
        la_dir = self.root / 'run' / 'loop-accounting'
        logs_dir = self.root / 'logs'
        la_dir.mkdir(parents=True)
        logs_dir.mkdir(parents=True)
        now = 1796055000.0
        (la_dir / '2002.json').write_text(json.dumps({
            'role': 'gateway',
            'pid': 2002,
            'uptime_s': 100.0,
            'written_at': now - 2,
            'process': {'cpu_s': 10.0, 'accounted_cpu_s': 8.0},
            'http': {
                'totals': {'requests_started': 5, 'response_finished': 5, 'failed': 0, 'cancelled': 0, 'inflight': 0, 'request_body_bytes': 0, 'response_body_bytes': 512000},
                'routes': {
                    'GET /api/health': {'requests_started': 3, 'response_finished': 3, 'failed': 0, 'cancelled': 0, 'inflight': 0, 'request_body_bytes': 0, 'response_body_bytes': 3072},
                },
            },
        }))

        def ev(rid, stage, mono_ms, **extra):
            return json.dumps({
                'id': rid,
                'stage': stage,
                'mono_ns': int(mono_ms * 1_000_000),
                'utc_ns': int(now * 1e9),
                **extra,
            })

        lines = [
            # Sensitive dynamic session ID + query string must be normalized away.
            ev('r1', 'ingress', 1000, method='GET', path='/api/sessions/deadbeef12345678/messages?token=SECRET_VALUE'),
            ev('r1', 'handler_dispatch', 1005),
            ev('r1', 'read_group_wait', 1010),
            ev('r1', 'read_admission_wait', 1110),
            ev('r1', 'read_worker_start', 1115),
            ev('r1', 'read_phase_start', 1120, phase='live_build'),
            ev('r1', 'read_phase_end', 1320, phase='live_build'),
            ev('r1', 'read_worker_end', 1340),
            ev('r1', 'response_start', 1345, status=200),
            ev('r1', 'app_exit', 1350, bytes=40960),
        ]
        stage_file = logs_dir / 'request-stages-2002.jsonl'
        stage_file.write_text('\n'.join(lines) + '\n')

        snap = self.gw.snapshot(self.root, now=now)
        self.assertFalse(snap['has_execution_timings'])
        self.assertEqual(snap['categories']['http']['source'], 'request_stages')
        serialized = json.dumps(snap)
        self.assertNotIn('SECRET_VALUE', serialized)
        self.assertNotIn('deadbeef12345678', serialized)
        rows = snap['categories']['http']['rows']
        self.assertEqual(rows[0]['key'], 'GET /api/sessions/{session_id}/messages')
        self.assertEqual(rows[0]['p50_ms'], 350.0)
        self.assertEqual(rows[0]['queue_avg_ms'], 100.0)
        self.assertEqual(rows[0]['worker_avg_ms'], 225.0)
        self.assertEqual(rows[0]['phases'][0]['name'], 'live_build')
        self.assertEqual(rows[0]['phases'][0]['p50_ms'], 200.0)
        # Extra high-volume route from loop-accounting is appended cleanly.
        self.assertTrue(any(r['key'] == 'GET /api/health' and r['source'] == 'loop_accounting' for r in rows))
        # Slow request >= 250ms surfaces in slow_spans fallback.
        self.assertEqual(len(snap['slow_spans']), 1)
        self.assertEqual(snap['slow_spans'][0]['key'], 'GET /api/sessions/{session_id}/messages')

        # Bounded tail-read handles large files safely.
        padding = ('{"stage":"coverage","mono_ns":1}\n' * 120)
        stage_file.write_text(padding + '\n'.join(lines) + '\n')
        tail_snap = self.gw.snapshot(self.root, max_stage_bytes=2048, now=now)
        self.assertEqual(tail_snap['summary']['stage_sample_count'], 1)

    def test_gateway_route_uses_single_flight_cache(self):
        with patch.object(api, 'build_gateway', return_value={'api': 1, 'cached': True}) as mocked:
            r1 = self.client.get('/v1/gateway')
            r2 = self.client.get('/v1/gateway')
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.json(), r2.json())
            self.assertEqual(mocked.call_count, 1)
            api.invalidate_cache()
            r3 = self.client.get('/v1/gateway')
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(mocked.call_count, 2)


if __name__ == '__main__':
    unittest.main()
