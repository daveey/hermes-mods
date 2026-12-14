"""HTTP boundary: auth/Origin contract, range validation, refresh rate limit, and the snapshot pusher."""
import importlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
PREFIX = '/api/plugins/merge-queues/v1'
TOKEN = 'session-token-for-tests'


def _stub_core_auth(monkeypatch):
    """Stand-in for core hermes_cli.web_server auth: a bearer session token (the core enforces the real one)."""
    mod = types.ModuleType('hermes_cli.web_server')

    def _ok(request):
        return request.headers.get('authorization') == f'Bearer {TOKEN}'

    def _require_token(request):
        if not _ok(request):
            raise HTTPException(401, 'unauthorized')

    mod._require_token = _require_token
    mod._has_valid_session_token = _ok
    pkg = types.ModuleType('hermes_cli')
    pkg.__path__ = []
    monkeypatch.setitem(sys.modules, 'hermes_cli', pkg)
    monkeypatch.setitem(sys.modules, 'hermes_cli.web_server', mod)


@pytest.fixture
def api(monkeypatch, tmp_path, _sqlite_test_backend):
    _stub_core_auth(monkeypatch)
    spec = importlib.util.spec_from_file_location('mq_plugin_api_under_test', ROOT / 'dashboard/plugin_api.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    home = tmp_path / 'home'
    monkeypatch.setenv('HERMES_HOME', str(home))
    mod.pkg()
    svc_mod = importlib.import_module(mod.PKG + '.service')
    _sqlite_test_backend(svc_mod.Store)

    class NoGitHub:
        def __init__(self):
            raise AssertionError('tests never reach GitHub')

    def service():
        s = mod._services.get(home)
        if s is None:
            s = mod._services[home] = svc_mod.Service(home, github_factory=NoGitHub)
            s.ensure = lambda: False  # no collector thread in API tests
        return s

    monkeypatch.setattr(mod, 'service', service)
    mod._cache.clear()
    app = FastAPI()
    app.include_router(mod.router, prefix='/api/plugins/merge-queues')
    client = TestClient(app, base_url='http://127.0.0.1:9119')
    yield types.SimpleNamespace(mod=mod, client=client, home=home)
    mod.stop_pusher()


AUTH = {'Authorization': f'Bearer {TOKEN}'}


def test_status_initialization_does_not_block_event_loop(api, monkeypatch):
    import asyncio
    import threading

    svc = api.mod.service()
    entered, release = threading.Event(), threading.Event()
    def ensure():
        entered.set()
        assert release.wait(2)
    monkeypatch.setattr(svc, 'ensure', ensure)
    monkeypatch.setattr(api.mod, 'cached_status', lambda _: {'ok': True})
    monkeypatch.setattr(api.mod, 'pusher', lambda: types.SimpleNamespace(note=lambda _: None))

    async def check():
        task = asyncio.create_task(api.mod.status('24h'))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            # This coroutine must run while ensure is blocked in another thread.
            assert not task.done()
        finally:
            release.set()
        assert await task == {'ok': True}
    asyncio.run(check())


def test_status_requires_auth(api):
    assert api.client.get(f'{PREFIX}/status').status_code == 401
    assert api.client.get(f'{PREFIX}/status', headers=AUTH).status_code == 200


def test_status_contract_when_unconfigured(api):
    body = api.client.get(f'{PREFIX}/status?range=7d', headers=AUTH).json()
    for key in ('contract_version', 'feed', 'generated_at', 'stale', 'stale_reason', 'rate_limit', 'summary',
                'bottlenecks', 'repos', 'time_breakdown'):
        assert key in body
    assert body['contract_version'] == 1 and body['configured'] is False and body['range'] == '7d'


def test_invalid_range_is_rejected(api):
    assert api.client.get(f'{PREFIX}/status?range=1y', headers=AUTH).status_code == 422


def test_cross_origin_is_rejected(api):
    r = api.client.get(f'{PREFIX}/status', headers=dict(AUTH, Origin='https://evil.example'))
    assert r.status_code == 403
    r = api.client.get(f'{PREFIX}/status', headers=dict(AUTH, Origin='http://127.0.0.1:9119'))
    assert r.status_code == 200
    r = api.client.get(f'{PREFIX}/status', headers=dict(AUTH, **{'Sec-Fetch-Site': 'cross-site'}))
    assert r.status_code == 403


def test_refresh_needs_config_then_rate_limits(api):
    assert api.client.post(f'{PREFIX}/refresh', headers=AUTH).status_code == 409
    api.home.mkdir(parents=True, exist_ok=True)
    (api.home / 'merge-queues.yaml').write_text('repos: [acme/widgets]\n')
    r = api.client.post(f'{PREFIX}/refresh', headers=AUTH)
    assert r.status_code == 200 and r.json()['accepted'] is True
    assert api.client.post(f'{PREFIX}/refresh', headers=AUTH).status_code == 429


def test_status_is_cached_single_flight(api, monkeypatch):
    calls = []
    svc = api.mod.service()
    real = svc.status
    monkeypatch.setattr(svc, 'status', lambda r: calls.append(r) or real(r))
    for _ in range(3):
        api.client.get(f'{PREFIX}/status?range=6h', headers=AUTH)
    assert calls == ['6h']


def _status(depth, wait=10, feed='host:1'):
    return dict(configured=True, feed=feed, generated_at=1.0, rate_limit={'remaining': 5000 - wait},
                summary=dict(total_queued=depth, oldest_wait_s=wait), repos=[dict(depth=depth, entries=[dict(wait_s=wait)])])


def test_pusher_sends_on_change_heartbeat_otherwise(api):
    mod = api.mod
    sent, clock = [], [0.0]
    state = {'depth': 1, 'wait': 10}
    p = mod.Pusher(sent.append, lambda r: _status(state['depth'], state['wait']), clock=lambda: clock[0], wall=lambda: 5.0)
    assert p.step() is None  # nobody is watching: nothing to push
    p.ranges['24h'] = 0.0
    first = p.step()
    assert first['statuses']['24h']['summary']['total_queued'] == 1 and first['seq'] == 1
    clock[0] = 15
    state['wait'] = 25  # only ever-growing waits moved: not a change
    assert p.step() is None
    clock[0] = 30
    state['depth'] = 2
    assert p.step()['statuses']['24h']['summary']['total_queued'] == 2
    clock[0] = 95
    state['wait'] = 99
    assert p.step()['statuses'] is not None  # heartbeat due and the full hash moved: full status again
    clock[0] = 160
    hb = p.step()
    assert hb['heartbeat'] is True and 'statuses' not in hb
    clock[0] = 160 + mod.INTEREST_S + 1
    assert p.step() is None  # interest expired


def test_pusher_skips_unconfigured_and_oversized(api, monkeypatch):
    mod = api.mod
    sent = []
    p = mod.Pusher(sent.append, lambda r: dict(configured=False), clock=lambda: 0.0)
    p.ranges['24h'] = 0.0
    assert p.step() is None and sent == []
    monkeypatch.setattr(mod, 'PUSH_MAX_BYTES', 10)
    p = mod.Pusher(sent.append, lambda r: _status(1), clock=lambda: 0.0)
    p.ranges['24h'] = 0.0
    body = p.step()
    assert body['statuses'] is None and body['changed'] == ['24h']


def test_push_event_name_matches_desktop():
    text = (ROOT / 'dashboard/plugin_api.py').read_text()
    assert "PLUGIN_ID = 'merge_queues'" in text and "PUSH_EVENT = 'snapshot'" in text
    js = (ROOT.parents[1] / 'desktop-plugins/workspace/merge-queues/view.js')
    if js.is_file():
        assert "'plugin.merge_queues.snapshot'" in js.read_text()


def test_real_merge_queues_sort_before_manual_pr_queues(api):
    api.home.mkdir(parents=True, exist_ok=True)
    (api.home / 'merge-queues.yaml').write_text(
        'repos:\n'
        '  - repo: acme/manual-heavy\n    mode: pr_queue\n'
        '  - repo: acme/real-train\n    mode: merge_train\n'
    )
    svc = api.mod.service()
    svc.store().record(dict(
        generated_at=svc.clock(),
        repos=[
            dict(repo='acme/manual-heavy', branch='main', mode='pr_queue', depth=20,
                 entries=[dict(number=1, state='UNMERGEABLE', wait_s=100, alarm=False)]),
            dict(repo='acme/real-train', branch='main', mode='merge_train', depth=2,
                 entries=[dict(number=2, state='AWAITING_CHECKS', wait_s=100, alarm=True)]),
        ],
        bottlenecks=[], merged=[], jobs_done=[], rate_limit={}, calls={},
    ))
    st = svc.status('24h')
    assert [r['repo'] for r in st['repos']] == ['acme/real-train', 'acme/manual-heavy']
    # Author-held merge_train entries (alarm=False) must not force severity='blocked'.
    svc.store().record(dict(
        generated_at=svc.clock(),
        repos=[
            dict(repo='acme/real-train', branch='main', mode='merge_train', depth=2,
                 entries=[
                     dict(number=2, state='AWAITING_CHECKS', wait_s=100, alarm=True),
                     dict(number=3, state='UNMERGEABLE', train_state='held', wait_s=99999, alarm=False),
                 ]),
        ],
        bottlenecks=[], merged=[], jobs_done=[], rate_limit={}, calls={},
    ))
    st2 = svc.status('24h')
    train_repo = next(r for r in st2['repos'] if r['repo'] == 'acme/real-train')
    assert train_repo['severity'] == 'active'


def test_poll_once_records_upcoming_poll_interval_before_sleep(api, monkeypatch):
    api.home.mkdir(parents=True, exist_ok=True)
    (api.home / 'merge-queues.yaml').write_text('repos:\n  - repo: acme/widgets\n    mode: pr_queue\n')
    svc = api.mod.service()

    class FakeRate:
        def lowest(self):
            return 500  # below RATE_SLOW (1000) -> upcoming sleep is 180s

    class FakeCollector:
        gh = type('GH', (), {'rate': FakeRate()})()

        def collect(self, cfg):
            return dict(generated_at=svc.clock(), repos=[dict(repo='acme/widgets', branch='main', mode='pr_queue',
                                                              depth=1, entries=[])],
                        bottlenecks=[], merged=[], jobs_done=[], rate_limit={}, calls={})

    svc.collector = FakeCollector()
    assert svc.interval_s is None
    svc.poll_once()
    assert svc.interval_s == 180
    assert svc.status('24h')['poll_interval_s'] == 180


def test_ui_api_auth_avoids_importing_web_server(api, monkeypatch):
    ui_pkg = types.ModuleType('hermes_cli.ui_api')
    ui_pkg.__path__ = []
    auth_mod = types.ModuleType('hermes_cli.ui_api.auth')
    auth_mod.has_session_token = lambda req: req.headers.get('authorization') == f'Bearer {req.app.state.ui_session_token}'
    monkeypatch.setitem(sys.modules, 'hermes_cli.ui_api', ui_pkg)
    monkeypatch.setitem(sys.modules, 'hermes_cli.ui_api.auth', auth_mod)
    monkeypatch.setitem(sys.modules, 'hermes_cli.web_server', None)  # force ImportError if touched
    api.client.app.state.ui_session_token = 'ui-api-tok'
    assert api.client.get(f'{PREFIX}/status').status_code == 401
    assert api.client.get(f'{PREFIX}/status', headers={'Authorization': 'Bearer ui-api-tok'}).status_code == 200
