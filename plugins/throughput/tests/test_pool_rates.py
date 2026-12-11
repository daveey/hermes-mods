"""CP observed token rates: independent coverage, bounded reads, no interpolation."""
from datetime import datetime, timezone

import pytest
from throughput_under_test import pool_rates as p
from throughput_under_test import cp_token_observations as observations


def row(value=12, sampled=1, **changes):
    result = ['worker', 'tokens_io', 0, value, sampled]
    for key, value in changes.items():
        result[int(key)] = value
    return result


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def run(samples=None, **changes):
    return dict({'id': 'r1', 'session_id': 's1', 'started_at': iso(60),
                 'ended_at': None, 'input_tokens': 999999, 'output_tokens': 999999,
                 'metadata': {'lane_usage_samples': [[125, 100], [155, 112]]
                              if samples is None else samples}}, **changes)


class Store:
    def __init__(self, body=None, error=False):
        self.body = body if body is not None else {'rows': []}
        self.error = error
        self.calls = []

    def _cp(self, method, path, *, params):
        self.calls.append((method, path, params))
        if self.error:
            raise RuntimeError('minute read unavailable')
        return self.body


class CP:
    def __init__(self, sessions=None):
        self.calls = []
        self.sessions = [dict(run(), metadata={'lane': 'alpha', 'lane_usage_samples': [[125, 100], [155, 112]]})] if sessions is None else sessions
        self.fail = set()

    def __call__(self, path, params=None):
        self.calls.append((path, params))
        if path in self.fail:
            raise RuntimeError('source unavailable')
        if path == '/v1/lanes':
            return {'lanes': [{'name': 'alpha', 'live_tokens_per_min': 999999},
                              {'name': 'beta', 'live_tokens_per_min': 999999}]}
        if path == '/v1/sessions':
            return {'sessions': self.sessions, 'total': 999999}
        raise AssertionError('unexpected CP read: ' + path)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(p.time, 'time', lambda: 190)


def test_cp_minutes_publish_observed_fleet_rate_and_explicit_zero():
    for rows, observed in [([], None), ([row(None, 0)], None),
                           ([row(0)], 0), ([row()], 12)]:
        result = p.rates({'rows': rows}, 190)
        assert result['source'] == 'cp_minutes'
        assert result['total'] == observed
        assert result['coverage'] == ('unknown' if observed is None else 'partial')
        assert result['observed_total'] == observed
        assert result['lanes'] == {}
    assert p.rates({'rows': [row(), ['worker', 'tokens_cache', 0, 999, 1]]}, 190)['total'] == 12
    assert p.rates({'rows': [row(0), row(50, **{'0': 'worker2'})]}, 190)['total'] == 50


@pytest.mark.parametrize('body', [None, {}, {'rows': [None]},
    {'rows': [row(), row()]}, {'rows': [row(True)]},
    {'rows': [row(-1)]}, {'rows': [row(float('nan'))]},
    {'rows': [row(10**400)]}, {'rows': [row(1, -1)]},
    {'rows': [row(1, True)]}, {'rows': [row(1, **{'2': True})]},
    {'rows': [row()] * 4097}])
def test_invalid_minutes_do_not_publish_a_subtotal(body):
    result = p.rates(body, 190)
    assert result['total'] is None
    assert result['observed_total'] is None


def test_existing_cp_transports_namespace_and_numeric_lane():
    cp, store = CP(), Store({'rows': [row(100)]})
    result = p.fetch(cp, store)
    assert result['total'] == result['observed_total'] == 100
    assert result['basis'] == 'cp_minutes'
    assert result['lanes'] == {'alpha': 12, 'beta': None}
    assert result['lane_coverage'] == {'alpha': 'partial', 'beta': 'unknown'}
    assert store.calls == [('GET', '/v1/stores/throughput/bucketed-sampled',
                            {'since': 120, 'until': 180, 'bucket_s': 60})]
    assert {path for path, _ in cp.calls} == {'/v1/lanes', '/v1/sessions'}
    assert dict(cp.calls)['/v1/sessions']['include_pinned'] is False
    assert result['at'] == iso(190).replace('+00:00', 'Z')


@pytest.mark.parametrize('value', [0, 12])
def test_sample_fleet_fallback_and_observed_lane_zero(value):
    data = run([[125, 100], [155, 100 + value]])
    data['metadata']['lane'] = 'alpha'
    result = p.fetch(CP([data]), Store(error=True))
    assert result['total'] == result['observed_total'] == value
    assert result['lanes'] == {'alpha': value, 'beta': None}
    assert result['basis'] == 'cp_run_samples'
    assert result['coverage'] == 'partial'


def test_minute_zero_is_not_replaced_or_added_to_session_samples():
    result = p.fetch(CP(), Store({'rows': [row(0)]}))
    assert result['total'] == 0
    assert result['lanes']['alpha'] == 12
    assert result['basis'] == 'cp_minutes'


@pytest.mark.parametrize('failed', ['/v1/lanes', '/v1/sessions'])
def test_one_cp_failure_does_not_erase_independent_fleet_minutes(failed):
    cp = CP()
    cp.fail.add(failed)
    result = p.fetch(cp, Store({'rows': [row(7)]}))
    assert result['total'] == 7
    if failed == '/v1/lanes':
        assert result['lanes']['alpha'] == 12
    else:
        assert result['lanes']['alpha'] is None


def test_missing_cp_can_still_read_fleet_minutes():
    assert p.fetch(None, Store({'rows': [row(0)]}))['total'] == 0
    assert p.fetch(None, Store(error=True))['total'] is None


def test_inventory_and_lifetime_counters_never_establish_zero_or_rate():
    result = p.fetch(CP([run([], tok_per_min=999, live_tokens_per_min=999)]), Store())
    assert result['total'] is None
    assert result['lanes'] == {'alpha': None, 'beta': None}


@pytest.mark.parametrize('samples', [[], [[125, 100]],
    [[119, 100], [181, 200]],  # no interpolation across the minute boundary
    [[100, 100], [119, 200]],  # stale
    [[181, 100], [185, 200]],  # current/incomplete minute
    [[60, 0], [155, 500]],  # synthetic run-start anchor, not a measured pair
    [[125, 112], [155, 100]], [[125, 100], [125, 112]],
    [[155, 100], [125, 112]], [[125, True], [155, 112]],
    [[125, 100], [155, float('inf')]], [[125, 100], [155, 10**400]],
    [[125, 100], None], [[125, 100]] * 65])
def test_unknown_sample_coverage_does_not_infer_rate(samples):
    assert observations.observed_tokens(run(samples), 120, 180) is None


def test_sum_only_wholly_observed_intervals_not_lifetime_or_boundary_estimates():
    data = [[100, 100], [125, 400], [155, 412], [180, 420], [190, 900]]
    assert observations.observed_tokens(run(data), 120, 180) == 20
    assert observations.observed_tokens(run([[120, 0], [180, 60]]), 120, 180) == 60
    assert observations.observed_tokens(run([[120, 100], [180, 100]]), 120, 180) == 0


@pytest.mark.parametrize('changes', [{'started_at': 'bad'}, {'started_at': iso(150)},
    {'ended_at': 'bad'}, {'ended_at': iso(140)}, {'started_at': '1970-01-01T00:01:00'}])
def test_invalid_run_time_custody_is_unknown(changes):
    assert observations.observed_tokens(run(**changes), 120, 180) is None


def cron(sid='cron1', lane='alpha', **changes):
    data = run(id=sid, source='cron', title='repo-manager-alpha')
    data['metadata']['lane'] = lane
    return dict(data, **changes)


def test_session_observations_deduplicate_identity():
    result = p.fetch(CP([cron(), cron(), cron('cron2', 'beta')]), Store())
    assert result['lanes'] == {'alpha': 12, 'beta': 12}
    assert result['total'] == 24


def test_unattributed_session_contributes_fleet_but_never_guesses_lane():
    cp = CP([cron(lane=None, title='repo-manager-alpha-suffix')])
    result = p.fetch(cp, Store())
    assert result['total'] == 12
    assert result['lanes'] == {'alpha': None, 'beta': None}
    cp.sessions[0]['title'] = 'repo-manager-alpha'
    assert p.fetch(cp, Store())['lanes']['alpha'] == 12
    cp.sessions[0]['source'] = 'worker'
    assert p.fetch(cp, Store())['lanes']['alpha'] is None


def test_saturated_and_overfull_pages_never_fan_out_or_paginate():
    for count in (observations.MAX_SESSIONS, observations.MAX_SESSIONS + 1):
        cp = CP([cron(str(i)) for i in range(count)])
        result = p.fetch(cp, Store())
        assert len(cp.calls) == 2
        assert all(params is None or 'offset' not in params for _, params in cp.calls)
        assert result['lanes']['beta'] is None
        assert result['total'] == (12 * count if count == observations.MAX_SESSIONS else None)


def test_read_rollover_expires_whole_snapshot(monkeypatch):
    times = iter([179, 180])
    monkeypatch.setattr(p.time, 'time', lambda: next(times))
    result = p.fetch(CP(), Store({'rows': [row()]}))
    assert result['total'] is None
    assert result['observed_total'] is None
    assert result['lanes'] == {}


def test_burn_tokens_rest_route_reads_cp_observations_without_spend_or_controls(monkeypatch):
    from pathlib import Path
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient
    from throughput_under_test import spend_api, store as store_mod

    cp, store = CP(), Store()
    monkeypatch.setattr(store_mod, 'Store', lambda _: store)

    class Sampler:
        def series_path(self, root):
            return root / 'not-a-local-read'

    namespace = {'_services': lambda: (Sampler(), object()),
                 '_control_plane': lambda *_: cp,
                 '_state': {'root': Path('/unused-fixture-root')}}
    router, app = APIRouter(), FastAPI()
    spend_api.register(router, namespace)
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get('/v1/burn-tokens')
    assert response.status_code == 200
    assert response.json()['total'] == 12
    assert response.json()['lanes'] == {'alpha': 12, 'beta': None}
    assert all(path != '/v1/usage/spend' for path, _ in cp.calls)
    assert all(method == 'GET' for method, _, _ in store.calls)