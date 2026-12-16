"""Native scaler HTTP contracts; synthetic CP only, never production writes."""
import copy
import pytest
from test_api import api, PREFIX, TOKEN  # noqa: F401


@pytest.fixture
def native(api, monkeypatch):
    module, client, _ = api
    config = dict(mode='on', min_workers=3, max_workers=5, slots_per_worker=16,
                  rotate_interval_s=3600, max_scaleups_per_day=36, drain_max_s=7200, idle_s=1800)
    slots = [dict(slot=f'worker-a{i}', step='ACTIVE' if i <= 5 else 'FREE') for i in range(1, 11)]
    calls = []
    def request(url, token, method, path, *, body=None, timeout):
        assert (url, token) == ('http://cp.invalid', 'fixture-token')
        calls.append((method, path, copy.deepcopy(body)))
        if method == 'PUT':
            assert set(body) == set(config)
            config.update(body)
        return dict(config={**config, 'updated_at': 'metadata-only'}, slots=copy.deepcopy(slots))
    cp = dict(config=lambda *a, **kw: ('http://cp.invalid', 'fixture-token'),
              DEFAULT_ENABLE_KEYS=(), request_json=request)
    monkeypatch.setattr(module, '_aurora_cp', lambda: cp)
    def retired(*a, **kw):
        pytest.fail('retired scaler CLI must not be called')
    monkeypatch.setattr(module, '_run_workers', retired)
    return module, client, config, slots, calls, cp


def test_native_limits_and_caps_are_authoritative(native):
    _, client, _, _, calls, _ = native
    assert client.get(PREFIX + '/scaler/limits', headers=TOKEN).json() == dict(
        contract_version=1, ok=True, min=3, max=5, active=5, asg_max=10)
    caps = client.get(PREFIX + '/scaler/caps', headers=TOKEN).json()
    assert caps['contract_version'] == 1 and caps['default'] == 16 and caps['overrides'] == {}
    assert len(caps['slots']) == 10
    assert all(row['adopted'] is None and row['override'] is False for row in caps['slots'])
    assert calls == [('GET', '/v1/workers/scaler/status', None)] * 2


def test_native_limits_write_preserves_other_config_and_reads_back(native):
    _, client, config, _, calls, _ = native
    original = config.copy()
    response = client.post(PREFIX + '/scaler/limits', headers=TOKEN, json={'min': 2, 'max': 6})
    assert response.status_code == 200, response.text
    assert response.json() == dict(contract_version=1, ok=True, min=2, max=6, active=5, asg_max=10)
    assert config == {**original, 'min_workers': 2, 'max_workers': 6}
    assert [(m, p) for m, p, _ in calls] == [('GET', '/v1/workers/scaler/config'),
        ('PUT', '/v1/workers/scaler/config'), ('GET', '/v1/workers/scaler/status')]


def test_native_slots_write_supports_native_range(native):
    _, client, config, _, calls, _ = native
    response = client.post(PREFIX + '/scaler/caps', headers=TOKEN, json={'all': 64})
    assert response.status_code == 200, response.text
    assert response.json()['default'] == 64
    assert config['slots_per_worker'] == 64
    assert (config['min_workers'], config['max_workers'], config['mode']) == (3, 5, 'on')
    assert len(calls) == 3


@pytest.mark.parametrize('payload', [{'all': True}, {'all': 65}, {'all': 0},
    {'slot': 'worker-a1', 'cap': 12}, {'slot': 'worker-a1', 'clear': True}])
def test_native_caps_reject_legacy_overrides_without_writes(native, payload):
    _, client, _, _, calls, _ = native
    assert client.post(PREFIX + '/scaler/caps', headers=TOKEN, json=payload).status_code == 400
    assert calls == []


@pytest.mark.parametrize('path', ['/scaler/limits', '/scaler/caps'])
def test_native_failure_never_falls_back(native, path):
    _, client, _, _, _, cp = native
    def fail(*a, **kw):
        raise OSError('unavailable')
    cp['request_json'] = fail
    assert client.get(PREFIX + path, headers=TOKEN).status_code == 503
    payload = {'min': 2, 'max': 5} if path.endswith('limits') else {'all': 20}
    assert client.post(PREFIX + path, headers=TOKEN, json=payload).status_code == 503


@pytest.mark.parametrize('bad', [None, [], {}, {'config': {}, 'slots': []},
    {'config': {'min_workers': True, 'max_workers': 5}, 'slots': []}])
def test_native_malformed_status_fails_closed(native, bad):
    _, client, _, _, _, cp = native
    cp['request_json'] = lambda *a, **kw: bad
    assert client.get(PREFIX + '/scaler/limits', headers=TOKEN).status_code == 503


def test_native_auth_and_origin_guard_writes(native):
    _, client, _, _, calls, _ = native
    assert client.get(PREFIX + '/scaler/limits').status_code == 401
    assert client.post(PREFIX + '/scaler/limits', headers={**TOKEN, 'origin': 'https://foreign.example.com'},
                       json={'min': 1, 'max': 5}).status_code == 403
    assert calls == []
