"""Repair boundary uses authenticated owner principal, never request identity."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi import HTTPException

spec = importlib.util.spec_from_file_location('repair_api', Path(__file__).parents[1] / 'dashboard/plugin_api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


def test_principal_matches_core_transport_identity():
    request = SimpleNamespace(state=SimpleNamespace(session=SimpleNamespace(provider='oidc', user_id='example')))
    assert api.repair_principal(request) == 'oidc:example'


def test_legacy_token_has_no_invented_principal():
    request = SimpleNamespace(state=SimpleNamespace(token_authenticated=True))
    with pytest.raises(HTTPException) as error:
        api.repair_principal(request)
    assert error.value.status_code == 403


def test_retired_start_does_not_open_backend_or_domain(monkeypatch):
    def forbidden(*args):
        pytest.fail('retired start touched backend/domain')
    monkeypatch.setattr(api, 'service', forbidden)
    monkeypatch.setattr(api, 'repair_domain', forbidden)
    request = SimpleNamespace(state=SimpleNamespace(session=SimpleNamespace(provider='oidc', user_id='example')))
    for payload in ({}, {'principal': 'forged', 'expected_owner': {'profile': 'foreign'}}):
        with pytest.raises(HTTPException) as error:
            api.repair_invoke(request, 'reserve', payload)
        assert error.value.status_code == 410
        assert error.value.detail == 'repair_sessions_retired'


def test_repair_routes_exist_and_status_is_rest_not_unshipped_rpc():
    routes = {(r.path, m) for r in api.router.routes for m in r.methods}
    assert {('/v1/repairs', 'POST'), ('/v1/repairs/{repair_id}', 'GET'),
            ('/v1/repairs/{repair_id}/verify', 'POST'), ('/v1/maintenance', 'POST')} <= routes


from test_repairs import core_types, FakeCore


def test_shared_disk_and_tool_api_domain_registry(tmp_path, runners_cp, monkeypatch):
    from test_repair_projection import setup
    cfg, host, now, store, collector, backend = setup(tmp_path)
    second_spec = importlib.util.spec_from_file_location('another_repair_api', Path(__file__).parents[1] / 'dashboard/plugin_api.py')
    second = importlib.util.module_from_spec(second_spec)
    second_spec.loader.exec_module(second)
    api._backend()
    from hermes_runners_backend import repairs
    monkeypatch.setattr(repairs, 'aurora_runners_config', runners_cp.config)
    from plugins.runners.tests.cp_reference import ReferenceClient
    monkeypatch.setattr(repairs, 'RunnersCPClient',
                        lambda _url, _token, namespace: ReferenceClient(runners_cp, namespace))
    first = api.repair_domain(backend)
    try:
        assert second.repair_domain(backend) is first
        core = FakeCore()
        first.core_factory = lambda profile:core
        for domain in (first, second.repair_domain(backend)):
            with pytest.raises(RuntimeError, match='^repair_core_unavailable$'):
                domain.register('oidc:example')
        assert not core.resolvers
    finally:
        first.close()
        store.close()


def test_authenticated_route_refusals_and_maintenance_cas(tmp_path, monkeypatch, runners_cp):
    from fastapi import FastAPI
    import asyncio
    import fastapi.routing
    import httpx
    from test_repair_projection import setup
    from plugins.runners.repairs import RepairService
    from plugins.runners.collector import iso
    cfg, host, now, store, collector, backend = setup(tmp_path)
    domain = RepairService(backend, core_factory=lambda profile: FakeCore())
    monkeypatch.setattr(api, 'service', lambda:backend)
    monkeypatch.setattr(api, 'active_profile', lambda:cfg['owner_profile'])
    monkeypatch.setattr(api, 'repair_domain', lambda backend:domain)
    app = FastAPI()
    # Auth itself is covered by test_api; this fixture supplies verified state,
    # never payload identity. Missing/other principals still exercise policy.
    @app.middleware('http')
    async def authenticated(request, call_next):
        user = request.headers.get('x-fixture-user')
        if user:
            request.state.session = SimpleNamespace(provider='oidc', user_id=user)
        return await call_next(request)
    async def authorized():
        pass

    app.dependency_overrides[api.authorize] = authorized
    app.include_router(api.router)
    # Keep ASGI requests in-process, including the synchronous route adapter.
    # The sandbox disallows socket writes used to wake an asyncio portal thread.
    async def in_process(call, *args, **kwargs):
        return call(*args, **kwargs)

    monkeypatch.setattr(fastapi.routing, 'run_in_threadpool', in_process)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
            assert (await client.get('/v1/enrollment')).json()['features']['repair_sessions'] is False
            headers = {'x-fixture-user':'example'}
            enrollment = (await client.get('/v1/enrollment', headers=headers)).json()
            assert enrollment['features']['repair_sessions'] is False
            assert enrollment['repair_session_policy'] == 'retired'
            assert 'repair' not in enrollment['capabilities']
            assert 'maintenance' in enrollment['capabilities']
            rid = backend.inventory()['data']['runners'][0]['id']
            detail = (await client.get('/v1/runners/'+rid, headers=headers)).json()
            payload = dict(entity_id=rid, incident_id=detail['data']['incidents'][0]['id'],
                idempotency_key='request_0000000000000001', mode='diagnose', expected_owner=domain._owner())
            assert (await client.post('/v1/repairs', json=payload)).status_code == 403
            response = await client.post('/v1/repairs', json=payload, headers=headers)
            assert response.status_code == 410, response.text
            assert response.json()['detail'] == 'repair_sessions_retired'
            assert domain.list(principal='oidc:example') == []
            assert (await client.post('/v1/repairs', json=payload, headers=headers)).status_code == 410
            # A pre-retirement reservation remains queryable; retirement never
            # deletes it, changes its same-ID alias, or releases its host lock.
            from plugins.runners.tests.test_collector import F
            repair = domain.reserve(payload, F['Requester'], principal='oidc:example')
            path = '/v1/repairs/'+repair['id']
            assert (await client.get(path, headers={'x-fixture-user':'other'})).status_code == 403
            assert (await client.get('/v1/runners/'+rid)).json()['data']['repairs'] == []
            assert (await client.get('/v1/runners/'+rid, headers=headers)).json()['data']['repairs'][0]['id'] == repair['id']
            with pytest.raises(RuntimeError, match='^repair_core_unavailable$'):
                domain.start(repair['id'], principal='oidc:example')
            assert domain.reserve(payload, F['Requester'], principal='oidc:example')['id'] == repair['id']
            assert (await client.get(path, headers=headers)).status_code == 503
            verify = dict(expected_owner=domain._owner(), idempotency_key='verify_0000000000000001')
            assert (await client.post(path+'/verify', headers=headers, json=verify)).status_code == 503
            assert (await client.post(path+'/verify', headers=headers, json={**verify, 'repair_id': repair['id']})).status_code == 400
            assert domain.get(repair['id'], principal='oidc:example') == repair
            for state in ('active','inactive'):
                revision = (await client.get('/v1/maintenance', headers=headers)).json()['data']['revision']
                maintenance = dict(entity_id=host['resource_id'], state=state, reason='Inspection',
                    expires_at=iso(1100) if state=='active' else None, expected_config_revision=revision,
                    expected_owner=domain._owner())
                assert (await client.post('/v1/maintenance', headers=headers, json=maintenance)).status_code == 200
                assert (await client.post('/v1/maintenance', headers=headers, json=maintenance)).status_code == 409
                assert (await client.get('/v1/inventory')).json()['data']['hosts'][0]['maintenance']['state'] == state
    try:
        asyncio.run(exercise())
    finally:
        domain.close()
        store.close()

