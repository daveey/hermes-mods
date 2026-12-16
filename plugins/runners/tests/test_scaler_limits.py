"""Authenticated HTTP -> actual argv contract; no AWS or production writes."""
import json
import subprocess
from types import SimpleNamespace

import pytest
from test_api import api, PREFIX, TOKEN  # noqa: F401 -- shared real-core auth fixture


@pytest.fixture(autouse=True)
def legacy_scaler(api, monkeypatch):
    module, _, _ = api
    monkeypatch.setattr(module, "_native_scaler", lambda: None)


@pytest.fixture
def cli(api, monkeypatch, legacy_scaler):
    module, client, _ = api
    calls = []
    answer = SimpleNamespace(returncode=0, stdout=json.dumps(
        dict(ok=True, min=1, max=5, active=2, asg_max=5)))
    monkeypatch.setattr('shutil.which', lambda name: '/example/bin/hermes-workers')
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return answer
    monkeypatch.setattr(subprocess, 'run', run)
    return client, calls, answer


def test_accept_returns_cli_readback(cli):
    client, calls, _ = cli
    response = client.post(PREFIX + '/scaler/limits', headers=TOKEN, json={'min': 1, 'max': 5})
    assert response.status_code == 200
    assert response.json() == dict(contract_version=1, ok=True, min=1, max=5, active=2, asg_max=5)
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ['/example/bin/hermes-workers', 'scale', '--min', '1', '--max', '5', '--json']
    assert {k: v for k, v in kwargs.items() if k != 'env'} == dict(
        capture_output=True, text=True, timeout=45, check=False)


@pytest.mark.parametrize('method', ['get', 'post'])
def test_cli_runs_without_the_servers_python_settings(api, monkeypatch, tmp_path, method, legacy_scaler):
    """Real subprocess: the server's PYTHONPATH (its own site-packages) must not reach the CLI.

    On the scaler host that leak broke the CLI's AWS imports under the system interpreter, so
    status answered asg=null and the endpoint returned 503 invalid_scaler_response.
    """
    import shlex
    import sys
    _, client, _ = api
    body = tmp_path / 'hermes_workers_body.py'
    body.write_text(
        'import json, os\n'
        'leaked = sorted(k for k in os.environ if k.startswith("PYTHON"))\n'
        'asg = None if leaked else {"desired": 2, "max": 5}\n'
        'print(json.dumps(dict(ok=True, min=1, max=5, active=2, asg=asg,\n'
        '                      asg_error=",".join(leaked) or None)))\n')
    # A shell wrapper, not a shebang: the interpreter path may contain a space (macOS).
    fake = tmp_path / 'hermes-workers'
    fake.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(str(body))} "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setattr('shutil.which', lambda name: str(fake))
    monkeypatch.setenv('PYTHONPATH', str(tmp_path / 'server-site-packages'))
    monkeypatch.setenv('PYTHONUNBUFFERED', '1')
    response = getattr(client, method)(PREFIX + '/scaler/limits', headers=TOKEN,
                                     **({'json': {'min': 1, 'max': 5}} if method == 'post' else {}))
    assert response.status_code == 200, response.text
    assert response.json() == dict(contract_version=1, ok=True, min=1, max=5, active=2, asg_max=5)


def test_get_normalizes_status_without_writing(cli):
    client, calls, answer = cli
    answer.stdout = json.dumps(dict(min=0, max=0, active=2, asg={'desired': 2, 'max': 0}))
    response = client.get(PREFIX + '/scaler/limits', headers=TOKEN)
    assert response.status_code == 200
    assert response.json() == dict(contract_version=1, ok=True, min=0, max=0, active=2, asg_max=0)
    assert calls[0][0] == ['/example/bin/hermes-workers', 'status', '--json']


def test_accept_up_to_ten_workers(cli):
    client, calls, answer = cli
    answer.stdout = json.dumps(dict(ok=True, min=2, max=10, active=8, asg_max=10))
    response = client.post(PREFIX + '/scaler/limits', headers=TOKEN, json={'min': 2, 'max': 10})
    assert response.status_code == 200
    assert response.json() == dict(contract_version=1, ok=True, min=2, max=10, active=8, asg_max=10)
    assert calls[0][0] == ['/example/bin/hermes-workers', 'scale', '--min', '2', '--max', '10', '--json']

    answer.stdout = json.dumps(dict(min=2, max=10, active=10, asg={'desired': 10, 'max': 10}))
    read = client.get(PREFIX + '/scaler/limits', headers=TOKEN)
    assert read.status_code == 200
    assert read.json() == dict(contract_version=1, ok=True, min=2, max=10, active=10, asg_max=10)


@pytest.mark.parametrize('payload', [
    {'min': 3, 'max': 2}, {'min': -1, 'max': 5}, {'min': 0, 'max': 11},
    {'min': 11, 'max': 11}, {'min': 0.0, 'max': 5}, {'min': 0, 'max': 5.0},
    {'min': True, 'max': 5}, {'min': 0, 'max': False}, {'min': '1', 'max': 5},
    {'min': None, 'max': 5}, {'min': 0}, {'max': 5}, {},
    {'min': 0, 'max': 5, 'host': 'example'},
])
def test_invalid_limits_never_invoke_cli(cli, payload):
    client, calls, _ = cli
    response = client.post(PREFIX + '/scaler/limits', headers=TOKEN, json=payload)
    assert response.status_code == 400
    assert response.json() == {'detail': 'limits must be integers with 0 <= min <= max <= 10'}
    assert calls == []


@pytest.mark.parametrize('method', ['get', 'post'])
def test_non_scaler_host_is_unsupported(cli, method):
    client, _, answer = cli
    answer.returncode, answer.stdout = 3, 'not the scaler host'
    response = getattr(client, method)(PREFIX + '/scaler/limits', headers=TOKEN,
                                     **({'json': {'min': 0, 'max': 5}} if method == 'post' else {}))
    assert response.status_code == 404
    assert response.json()['detail'] == 'scaler_unsupported'


def test_absent_cli_is_unsupported(cli, monkeypatch, tmp_path):
    client, calls, _ = cli
    monkeypatch.setattr('shutil.which', lambda name: None)
    monkeypatch.setattr('pathlib.Path.home', lambda: tmp_path)
    assert client.get(PREFIX + '/scaler/limits', headers=TOKEN).status_code == 404
    assert calls == []


def test_cli_error_maps_to_400_with_error(cli):
    client, _, answer = cli
    answer.returncode, answer.stdout = 2, json.dumps(dict(ok=False, error='capacity below current desired'))
    response = client.post(PREFIX + '/scaler/limits', headers=TOKEN, json={'min': 0, 'max': 0})
    assert response.status_code == 400
    assert response.json() == {'detail': 'capacity below current desired'}


@pytest.mark.parametrize('stdout,code', [('not json', 0), ('[]', 0), ('{}', 0),
    ('{"ok":false}', 0), ('{"ok":false,"error":"oops"}', 1),
    ('{"min":1,"max":5,"active":1,"asg":null}', 0),
    ('{"min":1,"max":11,"active":1,"asg":{"max":10}}', 0),
    ('{"min":1,"max":10,"active":11,"asg":{"max":10}}', 0),
    ('{"min":1,"max":10,"active":1,"asg":{"max":11}}', 0)])
def test_broken_cli_fails_closed(cli, stdout, code):
    client, _, answer = cli
    answer.returncode, answer.stdout = code, stdout
    assert client.get(PREFIX + '/scaler/limits', headers=TOKEN).status_code == 503


def test_timeout_maps_to_503(cli, monkeypatch):
    client, _, _ = cli
    def timeout(*a, **kw):
        raise subprocess.TimeoutExpired('hermes-workers', 45)
    monkeypatch.setattr(subprocess, 'run', timeout)
    assert client.get(PREFIX + '/scaler/limits', headers=TOKEN).status_code == 503


def test_auth_and_origin_protect_write(cli):
    client, calls, _ = cli
    path = PREFIX + '/scaler/limits'
    assert client.get(path).status_code == 401
    assert client.post(path, json={'min': 1, 'max': 5}).status_code == 401
    assert client.post(path, headers={**TOKEN, 'origin': 'https://foreign.example.com'},
                       json={'min': 1, 'max': 5}).status_code == 403
    assert calls == []
