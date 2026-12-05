"""Caps use the authenticated HTTP boundary and real CLI argv."""
import json
import pytest
from test_api import api, PREFIX, TOKEN  # noqa: F401
from test_scaler_limits import cli  # noqa: F401


def caps(**extra):
    return dict(contract_version=1, ok=True, default=16, overrides={},
                slots=[dict(slot='worker-a2', cap=16, override=False, applied=True, error=None)], **extra)


def test_get_caps(cli):
    client, calls, answer = cli
    answer.stdout = json.dumps(dict(cap_default=16, slots=[dict(slot='worker-a2', cap=12, override=True)]))
    response = client.get(PREFIX + '/scaler/caps', headers=TOKEN)
    assert response.status_code == 200
    assert response.json() == dict(contract_version=1, ok=True, default=16,
        overrides={'worker-a2': 12}, slots=[dict(slot='worker-a2', cap=12, override=True)])
    assert calls[0][0][1:] == ['status', '--json']


@pytest.mark.parametrize('payload,args', [({'all': 32}, ['--all', '32']),
    ({'slot': 'worker-a2', 'cap': 12}, ['--slot', 'worker-a2', '12']),
    ({'slot': 'worker-a2', 'clear': True}, ['--slot', 'worker-a2', '--clear'])])
def test_post_caps(cli, payload, args):
    client, calls, answer = cli
    answer.stdout = json.dumps(caps())
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json=payload)
    assert response.status_code == 200
    assert response.json() == caps()
    assert calls[0][0][1:] == ['cap', *args, '--json']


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


def test_partial_failure_is_400_with_slot_errors(cli):
    client, _, answer = cli
    body = caps(); body['ok'] = False
    body['slots'][0].update(applied=False, error='worker unavailable')
    answer.returncode, answer.stdout = 2, json.dumps(body)
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16})
    assert response.status_code == 400
    assert 'worker unavailable' in response.text


@pytest.mark.parametrize('fault', ['version_bool', 'version_float', 'missing_error', 'nonoverride_cap', 'missing_override', 'success_error'])
def test_broken_mutation_envelopes_fail_closed(cli, fault):
    client, _, answer = cli
    body = caps()
    row = body['slots'][0]
    if fault == 'version_bool':
        body['contract_version'] = True
    elif fault == 'version_float':
        body['contract_version'] = 1.0
    elif fault == 'missing_error':
        del row['error']
    elif fault == 'nonoverride_cap':
        row['cap'] = 12
    elif fault == 'missing_override':
        row.update(cap=12, override=True)
    else:
        row['error'] = 'worker unavailable'
    answer.stdout = json.dumps(body)
    assert client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16}).status_code == 503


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
