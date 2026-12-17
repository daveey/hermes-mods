"""Real runners FastAPI router for the jsdom contract; external adapters only are fixtures.

This is not an auth acceptance test: router auth is explicitly overridden in this
isolated loopback process. Existing test_api.py exercises real core auth separately.
"""
import importlib.util
import json
from pathlib import Path
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import time
from datetime import datetime, timezone

from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('desktop_contract_api', ROOT / 'plugins/runners/dashboard/plugin_api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
state = dict(mode='healthy', calls=[], min=1, max=3,
             throttle=dict(user_cap_per_s=None, rate_per_s=10, pools=[]))
api.active_profile = lambda: 'default'
api._local_cap = lambda: None
api.FLEET_CACHE_S = 0.1
api.fleet_pusher = lambda: type('Interest', (), {'note': lambda self: None})()
api._ci_section = lambda: dict(state='unavailable', reason='fixture_no_ci', machines=[])


def cp_get(_url, _token, path, **kwargs):
    state['calls'].append(path)
    # Native scaler reads are independent of fleet-view faults, just like the
    # legacy CLI fixture below. Exercise the real adapter, not its fallback.
    if path == '/v1/workers/scaler/status':
        return dict(config=dict(mode='on', min_workers=state['min'],
                                max_workers=state['max'], slots_per_worker=4),
                    slots=[dict(slot='worker-a1', step='ACTIVE')])
    time.sleep(0.08)
    if state['mode'] == 'degraded':
        raise OSError('fixture_cp_down')
    if path == '/v1/workers':
        return dict(workers=[dict(worker_id='worker-a1', status='online', max_slots=4,
                                 last_seen_at=datetime.now(timezone.utc).isoformat(), capabilities=['linux'])])
    assert path == '/v1/views/fleet', path
    return dict(schema_version='fleet-capacity/v1', complete=True, snapshot_age_seconds=0,
                snapshot_at='2020-01-01T00:00:00Z' if state['mode'] == 'frozen' else datetime.now(timezone.utc).isoformat(),
                unmatched_ready_cards=3, unmatched_ready_by_reason={'capability': 2, 'lane_policy': 1},
                online_worker_slots=4, total_busy_slots=0, total_schedulable_slots=4,
                total_free_schedulable_slots=4,
                workers=[dict(worker_id='worker-a1', status='online', max_slots=4, waiting_ready_cards=7, schedulable_slots=4,
                              busy_slots=0, free_schedulable_slots=4, trouble_reason=None)])


def cards(_url, _token, **kwargs):
    assert kwargs['status'] == 'running', 'consumer must not reimplement placement by scanning ready cards'
    state['calls'].append('running')
    time.sleep(0.08)
    return []


api._aurora_cp = lambda: dict(DEFAULT_ENABLE_KEYS=(), config=lambda *a, **k: ('fixture', 'not-a-secret'),
                            get=cp_get, list_cards=cards, normalize_gateway=lambda x: x,
                            parse_ts=lambda value: datetime.fromisoformat(value).timestamp() if value else None)


def workers(args, **kwargs):
    state['calls'].append(args)
    if args[0] == 'limits' and '--min' in args:
        state['min'] = int(args[args.index('--min') + 1])
        state['max'] = int(args[args.index('--max') + 1])
    return 0, json.dumps(dict(min=state['min'], max=state['max'], active=1, asg_max=10,
                             cap_default=4, slots=[dict(slot='worker-a1', cap=4, override=False,
                                                       delivery='delivered', adopted=True, error=None)]))


api._run_workers = workers
app = FastAPI()
app.dependency_overrides[api.authorize] = lambda: None
app.include_router(api.router, prefix='/api/plugins/runners')


@app.post('/fixture')
def fixture(payload: dict):
    state['mode'] = payload['mode']
    # Explicit invalidation makes the next request observe the requested fault.
    api._join_rebuilds(timeout=3)
    api._fleet_invalidate()
    return dict(ok=True)


@app.get('/fixture')
def inspect():
    return state


class HTTPFixture(BaseHTTPRequestHandler):
    """Minimal HTTP/ASGI adapter, test-only; routing remains the real FastAPI app.

    Keep the contract runnable with CI's installed fastapi, without an optional
    uvicorn/httpx dependency or a network package install inside a test.
    """
    def handle_request(self):
        path, _, query = self.path.partition('?')
        body = self.rfile.read(int(self.headers.get('content-length', '0')))
        messages = []

        async def receive():
            return {'type': 'http.request', 'body': body, 'more_body': False}

        async def send(message):
            messages.append(message)

        asyncio.run(app(dict(type='http', asgi={'version': '3.0'}, http_version='1.1',
                             method=self.command, scheme='http', path=path,
                             raw_path=path.encode(), query_string=query.encode(), root_path='',
                             headers=[(k.lower().encode(), v.encode()) for k, v in self.headers.items()],
                             client=self.client_address, server=self.server.server_address), receive, send))
        start = next(m for m in messages if m['type'] == 'http.response.start')
        content = b''.join(m.get('body', b'') for m in messages if m['type'] == 'http.response.body')
        self.send_response(start['status'])
        for key, value in start.get('headers', []):
            self.send_header(key.decode(), value.decode())
        self.end_headers()
        self.wfile.write(content)

    do_GET = do_POST = handle_request

    def log_message(self, format, *args):
        pass


if __name__ == '__main__':
    server = ThreadingHTTPServer(('127.0.0.1', 0), HTTPFixture)
    print(json.dumps(dict(url=f'http://127.0.0.1:{server.server_port}')), flush=True)
    server.serve_forever()
