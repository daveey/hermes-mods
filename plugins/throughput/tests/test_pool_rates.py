"""CP stored minute observations: bounded reads and independent lane coverage."""
from datetime import datetime, timezone

import pytest
from throughput_under_test import pool_rates as p


def row(value=12, sampled=1, **changes):
    result = ['worker', 'tokens_io', 0, value, sampled]
    for key, value in changes.items():
        result[int(key)] = value
    return result


class Store:
    def __init__(self, body=None, error=False):
        self.body = body if body is not None else {'rows': []}
        self.error, self.calls = error, []

    def bucketed_sampled(self, since, until, bucket_s):
        self.calls.append((since, until, bucket_s))
        if self.error:
            raise RuntimeError('minute read unavailable')
        sums, sampled = {}, {}
        for g, m, _b, val, smp in self.body.get('rows', []):
            sums[(g, m)] = [val]
            sampled[(g, m)] = [smp]
        return sums, sampled


class CP:
    def __init__(self, error=False):
        self.calls, self.error = [], error

    def __call__(self, path):
        self.calls.append(path)
        assert path == '/v1/usage/spend'
        if self.error:
            raise RuntimeError('spend read unavailable')
        return {'source': 'cp_run_usage', 'lanes': [
            {'lane': 'alpha', 'coverage': 'complete', 'usd_per_hour': 0},
            {'lane': 'beta', 'coverage': 'incomplete', 'usd_per_hour': None}]}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(p.time, 'time', lambda: 190)


def test_cp_minutes_publish_observed_subtotal_and_explicit_zero():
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


@pytest.mark.parametrize('value', [0, 100])
def test_cp_minute_transport_and_unknown_lane_coverage(value):
    cp, store = CP(), Store({'rows': [row(value)]})
    result = p.fetch(cp, store)
    assert result['total'] == result['observed_total'] == value
    assert result['basis'] == 'cp_minutes'
    assert result['lanes'] == {'alpha': None, 'beta': None}
    assert result['lane_coverage'] == {'alpha': 'unknown', 'beta': 'unknown'}
    assert store.calls == [(120, 180, 60)]
    assert cp.calls == ['/v1/usage/spend']
    assert result['at'] == datetime.fromtimestamp(190, timezone.utc).isoformat().replace('+00:00', 'Z')


def test_cp_failure_does_not_erase_independent_minutes():
    assert p.fetch(CP(error=True), Store({'rows': [row(7)]}))['total'] == 7
    assert p.fetch(None, Store({'rows': [row(0)]}))['total'] == 0
    result = p.fetch(CP(), Store(error=True))
    assert result['total'] is None
    assert result['lanes'] == {'alpha': None, 'beta': None}


def test_read_rollover_expires_whole_snapshot(monkeypatch):
    times = iter([179, 180])
    monkeypatch.setattr(p.time, 'time', lambda: next(times))
    result = p.fetch(CP(), Store({'rows': [row()]}))
    assert result['total'] is None
    assert result['observed_total'] is None
    assert result['lanes'] == {}


def test_burn_tokens_rest_route_only_reads_cp_and_never_writes_controls(monkeypatch):
    from pathlib import Path
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient
    from throughput_under_test import spend_api, store as store_mod

    cp, store = CP(), Store({'rows': [row()]})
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
    assert response.json()['lanes'] == {'alpha': None, 'beta': None}
    assert cp.calls == ['/v1/usage/spend']
    assert store.calls == [(120, 180, 60)]


class RatedCP:
    def __init__(self, lanes):
        self.lanes = lanes

    def __call__(self, path):
        assert path == '/v1/usage/spend'
        return {'source': 'cp_run_usage', 'lanes': self.lanes}


def test_lane_rates_come_only_from_cp_complete_token_projection():
    lanes = [
        {'lane': 'alpha', 'tokens_per_min': 600.0, 'token_coverage': 'complete',
         'coverage': 'incomplete', 'usd_per_hour': None},
        {'lane': 'zero', 'tokens_per_min': 0, 'token_coverage': 'complete'},
        {'lane': 'beta', 'tokens_per_min': None, 'known_tokens_per_min': 50.0,
         'token_coverage': 'incomplete'},
        {'lane': 'old', 'coverage': 'complete', 'usd_per_hour': 0},  # older CP, no token fields
    ]
    result = p.fetch(RatedCP(lanes), Store())
    assert result['lanes'] == {'alpha': 600.0, 'zero': 0, 'beta': None, 'old': None}
    assert result['lane_coverage'] == {'alpha': 'complete', 'zero': 'complete',
                                       'beta': 'unknown', 'old': 'unknown'}


@pytest.mark.parametrize('rate', [True, -1, float('nan'), float('inf'), 10**400, '5', [1]])
def test_malformed_lane_rate_is_unknown(rate):
    lanes = [{'lane': 'alpha', 'tokens_per_min': rate, 'token_coverage': 'complete'}]
    result = p.fetch(RatedCP(lanes), Store())
    assert result['lanes'] == {'alpha': None}
    assert result['lane_coverage'] == {'alpha': 'unknown'}


def test_rate_without_complete_coverage_or_duplicate_lane_is_unknown():
    lanes = [{'lane': 'a', 'tokens_per_min': 5},
             {'lane': 'b', 'tokens_per_min': 5, 'token_coverage': 'incomplete'},
             {'lane': 'c', 'tokens_per_min': 5, 'token_coverage': 'complete'},
             {'lane': 'c', 'tokens_per_min': 7, 'token_coverage': 'complete'}]
    result = p.fetch(RatedCP(lanes), Store())
    assert result['lanes'] == {'a': None, 'b': None, 'c': None}
    assert set(result['lane_coverage'].values()) == {'unknown'}
