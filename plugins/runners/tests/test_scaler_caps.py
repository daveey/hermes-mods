"""Save and delivery are separate operations at the authenticated HTTP boundary."""
import json
import threading
import time
import pytest
from test_api import api, PREFIX, TOKEN  # noqa: F401
from test_scaler_limits import cli, legacy_scaler  # noqa: F401


def caps(n=16, **extra):
    return dict(contract_version=1, ok=True, default=n, overrides={},
        slots=[dict(slot='worker-a2', cap=n, override=False, applied=False,
                    delivery='pending', adopted=None, error=None)], **extra)


def test_save_returns_readback_during_delivery_and_newer_saves_coalesce(api, monkeypatch):
    module, client, _ = api
    entered, release = threading.Event(), threading.Event()
    deliveries, desired = [], [16]
    def run(args, **kwargs):
        if '--no-deliver' in args:
            desired[0] = int(args[2])
            return 0, json.dumps(caps(desired[0]))
        assert args == ['cap', '--deliver']
        deliveries.append(desired[0])
        entered.set()
        assert release.wait(5)
        return 0, json.dumps(caps(desired[0]))
    monkeypatch.setattr(module, '_run_workers', run)
    try:
        start = time.monotonic()
        first = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 12})
        assert time.monotonic() - start < 1
        assert first.status_code == 200 and first.json()['default'] == 12
        assert entered.wait(2) and not release.is_set()
        for n in (13, 14, 16):
            reply = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': n})
            assert reply.status_code == 200 and reply.json()['default'] == n
        assert deliveries == [12], 'no concurrent delivery and no queue of stale values'
    finally:
        release.set()
        thread = module._caps_job['thread']
        if thread: thread.join(5)
    assert deliveries == [12, 16], 'only latest saved desire delivered after in-flight predecessor'


@pytest.mark.parametrize('payload,args', [({'all': 32}, ['--all', '32']),
    ({'slot': 'worker-a2', 'cap': 12}, ['--slot', 'worker-a2', '12']),
    ({'slot': 'worker-a2', 'clear': True}, ['--slot', 'worker-a2', '--clear'])])
def test_save_cli_argv_and_receipt(cli, payload, args):
    client, calls, answer = cli
    answer.stdout = json.dumps(caps())
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json=payload)
    assert response.status_code == 200 and response.json() == caps()
    assert calls[0][0][1:] == ['cap', *args, '--no-deliver', '--json']


def test_get_preserves_adoption_and_delivery_error(cli):
    client, calls, answer = cli
    rows = [dict(slot='worker-a2', cap=16, override=False, delivery='failed', adopted=False, error='offline')]
    answer.stdout = json.dumps(dict(cap_default=16, slots=rows))
    response = client.get(PREFIX + '/scaler/caps', headers=TOKEN)
    assert response.status_code == 200
    assert response.json() == dict(contract_version=1, ok=True, default=16, overrides={}, slots=rows)


def test_successful_save_can_carry_observation_error(cli):
    client, _, answer = cli
    body = caps(); body['slots'][0].update(delivery='failed', adopted=False, error='offline')
    answer.stdout = json.dumps(body)
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16})
    assert response.status_code == 200 and response.json() == body


@pytest.mark.parametrize('code,body,status', [(2, {'ok': False, 'error': 'save refused'}, 400),
    (3, {}, 404), (1, {}, 503), (0, {}, 503)])
def test_save_failures_are_http_errors(cli, code, body, status):
    client, calls, answer = cli
    answer.returncode, answer.stdout = code, json.dumps(body)
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16})
    assert response.status_code == status
    assert len(calls) == 1, 'failed save never starts delivery'


@pytest.mark.parametrize('cancel', [False, True])
def test_teardown_drains_delivery_even_when_cancelled(api, monkeypatch, cancel):
    import asyncio
    module, _, _ = api
    release, entered = threading.Event(), threading.Event()
    def run(args, **kwargs):
        if '--deliver' in args:
            entered.set(); assert release.wait(5)
        return 0, json.dumps(caps())
    monkeypatch.setattr(module, '_run_workers', run)
    async def exercise():
        lifespan = module._lifespan(None)
        await lifespan.__aenter__()
        module.set_scaler_caps({'all': 16})
        assert entered.wait(2)
        shutdown = asyncio.create_task(lifespan.__aexit__(None, None, None))
        await asyncio.sleep(0)
        try:
            assert not shutdown.done()
            with pytest.raises(module.HTTPException) as refusal:
                module.set_scaler_caps({'all': 12})
            assert refusal.value.status_code == 503
            if cancel:
                shutdown.cancel(); await asyncio.sleep(0)
                assert not shutdown.done()
        finally:
            release.set()
            try: await shutdown
            except asyncio.CancelledError: assert cancel
        assert not module._caps_job['thread'].is_alive()
    asyncio.run(exercise())


@pytest.mark.parametrize('payload', [{}, {'all': True}, {'all': 1.0}, {'all': 0}, {'all': 33},
    {'all': '12'}, {'all': 12, 'extra': 1}, {'slot': 'worker-a2', 'cap': False},
    {'slot': 'worker-a2', 'cap': 12.0}, {'slot': 'worker-a2', 'cap': 33},
    {'slot': 'worker-a2', 'clear': 1}, {'slot': 'worker-a2', 'clear': False},
    {'slot': 'worker-a2', 'cap': 12, 'clear': True}, {'slot': 'mini', 'cap': 12},
    {'slot': True, 'cap': 12}, {'slot': 'worker-a2', 'cap': 12, 'extra': 1}])
def test_caps_validation(cli, payload):
    client, calls, _ = cli
    assert client.post(PREFIX + '/scaler/caps', headers=TOKEN, json=payload).status_code == 400
    assert calls == []


@pytest.mark.parametrize('code,body,status', [(2, {'ok': False, 'error': 'invalid cap'}, 400),
    (3, {}, 404), (1, {}, 503), (0, {}, 503), (0, [], 503),
    (0, {'cap_default': True, 'slots': []}, 503),
    (0, {'cap_default': 16, 'slots': [{'slot': 'worker-a2', 'cap': 12, 'override': 1}]}, 503)])
def test_caps_errors(cli, code, body, status):
    client, calls, answer = cli
    answer.returncode, answer.stdout = code, json.dumps(body)
    assert client.get(PREFIX + '/scaler/caps', headers=TOKEN).status_code == status
    assert len(calls) == 1, 'even an unsupported host must reach the CLI, not a missing route'


def test_caps_auth_origin_missing_cli_and_timeout(cli, monkeypatch, tmp_path):
    import subprocess
    client, calls, _ = cli
    path = PREFIX + '/scaler/caps'
    assert client.get(path).status_code == 401
    assert client.post(path, json={'all': 12}).status_code == 401
    assert client.post(path, headers={**TOKEN, 'origin': 'https://foreign.example.com'}, json={'all': 12}).status_code == 403
    assert calls == []
    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired('hermes-workers', 45)
    monkeypatch.setattr(subprocess, 'run', timeout)
    assert client.get(path, headers=TOKEN).status_code == 503
    monkeypatch.setattr('shutil.which', lambda _: None)
    monkeypatch.setattr('pathlib.Path.home', lambda: tmp_path)
    assert client.get(path, headers=TOKEN).status_code == 404

@pytest.mark.parametrize('failure', ['exit', 'exception'])
def test_delivery_failure_is_not_retried_or_a_save_failure(api, monkeypatch, failure):
    module, client, _ = api
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if '--no-deliver' in args:
            return 0, json.dumps(caps())
        if failure == 'exception':
            raise module.HTTPException(503, 'unreachable')
        return 2, json.dumps({'ok': False, 'error': 'offline'})
    monkeypatch.setattr(module, '_run_workers', run)
    reply = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16})
    assert reply.status_code == 200 and reply.json()['default'] == 16
    module._caps_job['thread'].join(5)
    assert calls == [['cap', '--all', '16', '--no-deliver'], ['cap', '--deliver']]
    assert not module._caps_job['running']


@pytest.mark.parametrize('field,value', [('delivery', 'unknown'), ('adopted', 1), ('error', False)])
def test_bad_observation_fields_fail_closed(cli, field, value):
    client, _, answer = cli
    body = caps(); body['slots'][0][field] = value
    answer.stdout = json.dumps(body)
    assert client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16}).status_code == 503
