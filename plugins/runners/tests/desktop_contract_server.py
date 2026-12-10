"""Real runners FastAPI router for the jsdom contract; external adapters only are fixtures.

This is not an auth acceptance test: router auth is explicitly overridden in this
isolated loopback process. Existing test_api.py exercises real core auth separately.
"""
import importlib.util
import json
from pathlib import Path
import socket
import sys
import time
from datetime import datetime, timezone

import uvicorn
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location('desktop_contract_api', ROOT / 'plugins/runners/dashboard/plugin_api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)
state = dict(mode='healthy', calls=[], min=1, max=3)
api.active_profile = lambda: 'default'
api._local_cap = lambda: None
api.FLEET_CACHE_S = 0.1
api.fleet_pusher = lambda: type('Interest', (), {'note': lambda self: None})()
api._ci_section = lambda: dict(state='unavailable', reason='fixture_no_ci', machines=[])


def cp_get(_url, _token, path, **kwargs):
    state['calls'].append(path)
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
                workers=[dict(worker_id='worker-a1', waiting_ready_cards=7, schedulable_slots=4,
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


if __name__ == '__main__':
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    print(json.dumps(dict(url=f'http://127.0.0.1:{sock.getsockname()[1]}')), flush=True)
    uvicorn.Server(uvicorn.Config(app, log_level='error')).run(sockets=[sock])
