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
        overrides={'worker-a2': 12}, slots=[dict(slot='worker-a2', cap=12, override=True)], apply=None)
    assert calls[0][0][1:] == ['status', '--json']


@pytest.mark.parametrize('payload,args', [({'all': 32}, ['--all', '32']),
    ({'slot': 'worker-a2', 'cap': 12}, ['--slot', 'worker-a2', '12']),
    ({'slot': 'worker-a2', 'clear': True}, ['--slot', 'worker-a2', '--clear'])])
def test_post_caps_starts_the_apply_and_reports_it(cli, payload, args):
    client, calls, answer = cli
    answer.stdout = json.dumps(caps())
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json=payload)
    assert response.status_code == 200
    body = response.json()
    assert (body['contract_version'], body['ok']) == (1, True)
    apply = body['apply']
    assert (apply['state'], apply['error'], apply['request']) == ('done', None, payload)
    assert apply['slots'] == [dict(slot='worker-a2', cap=16, applied=True, error=None)]
    argv, kwargs = calls[0]
    assert argv[1:] == ['cap', *args, '--json']
    assert kwargs['timeout'] >= 300, 'applying to every worker over SSM takes minutes'


def test_post_answers_before_a_slow_apply_finishes_and_get_reports_progress(cli, monkeypatch):
    """The bug: POST ran the whole CLI (~25 s per live worker over SSM) inside the request, past the
    45 s server and 60 s Desktop timeouts, so the panel sat on "Saving..." and the CLI was killed mid-apply."""
    import subprocess
    import threading
    import time
    client, calls, answer = cli
    release = threading.Event()
    def slow(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[1] == 'cap':
            release.wait(10)
            answer.stdout = json.dumps(caps())
        else:
            answer.stdout = json.dumps(dict(cap_default=16, slots=[dict(slot='worker-a2', cap=16, override=False)]))
        return answer
    monkeypatch.setattr(subprocess, 'run', slow)
    started = time.monotonic()
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16})
    assert time.monotonic() - started < 5
    assert response.status_code == 200 and response.json()['apply']['state'] == 'running'
    assert client.get(PREFIX + '/scaler/caps', headers=TOKEN).json()['apply']['state'] == 'running'
    busy = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 12})
    assert busy.status_code == 409, 'one apply at a time; never queue or retry a mutation'
    assert [c[0][1] for c in calls].count('cap') == 1
    release.set()
    for _ in range(100):
        apply = client.get(PREFIX + '/scaler/caps', headers=TOKEN).json()['apply']
        if apply['state'] != 'running':
            break
        time.sleep(0.05)
    assert apply['state'] == 'done' and apply['finished_at'] >= apply['started_at']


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


def test_partial_failure_reports_each_worker_error(cli):
    client, _, answer = cli
    body = caps(); body['ok'] = False
    body['slots'][0].update(applied=False, error='worker unavailable')
    answer.returncode, answer.stdout = 2, json.dumps(body)
    apply = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16}).json()['apply']
    assert apply['state'] == 'failed'
    assert apply['error'] == 'worker-a2: worker unavailable'
    assert apply['slots'] == [dict(slot='worker-a2', cap=16, applied=False, error='worker unavailable')]


@pytest.mark.parametrize('code,body,error', [(2, {'ok': False, 'error': 'unknown slot worker-a9'}, 'unknown slot worker-a9'),
    (3, {}, 'scaler_unsupported'), (1, {}, 'scaler_unavailable'), (0, [], 'invalid_scaler_response')])
def test_refusals_and_broken_output_fail_the_apply(cli, code, body, error):
    client, _, answer = cli
    answer.returncode, answer.stdout = code, json.dumps(body)
    apply = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16}).json()['apply']
    assert (apply['state'], apply['error']) == ('failed', error)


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
    apply = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 16}).json()['apply']
    assert apply['state'] == 'failed' and apply['slots'] is None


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
