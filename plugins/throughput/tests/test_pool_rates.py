"""One producer/window for total and lane tokens; explicit partial lower bounds."""
from datetime import datetime, timezone

import pytest
from throughput_under_test import pool_rates as p


def snapshot(*, complete=True, known=12, at: float = 190, truncated=False):
    row = dict(tokens_per_min=known if complete else None,
               known_tokens_per_min=known,
               token_coverage='complete' if complete else 'incomplete')
    return dict(source='cp_run_usage', at=datetime.fromtimestamp(at, timezone.utc).isoformat(),
                window_seconds=300, truncated=truncated, total=dict(row),
                lanes=[dict(lane='alpha', **row)])


@pytest.mark.parametrize('complete,known,expected,coverage', [
    (True, 0, 0, 'complete'), (True, 12, 12, 'complete'),
    (False, 12, 12, 'partial'), (False, 0, None, 'unknown')])
def test_complete_and_partial(complete, known, expected, coverage):
    result = p.rates(snapshot(complete=complete, known=known), 190)
    assert result['source'] == 'cp_run_usage'
    assert result['total'] == result['lanes']['alpha'] == expected
    assert result['coverage'] == result['lane_coverage']['alpha'] == coverage
    assert result['window_seconds'] == 300
    assert result['since'] == -110 and result['until'] == 190
    assert result['freshness'] == 'fresh'
    assert result['unattributed_tokens_per_min'] == (0 if complete else None)


@pytest.mark.parametrize('body', [None, {}, {'source': 'pool_llm'},
    dict(snapshot(), lanes=[None]), dict(snapshot(), lanes=[{'lane': 'a'}, {'lane': 'a'}]),
    dict(snapshot(), window_seconds=True), dict(snapshot(), at='invalid')])
def test_invalid_snapshot_does_not_publish(body):
    result = p.rates(body, 190)
    assert result['total'] is None
    assert result['lanes'] == {}


@pytest.mark.parametrize('age', [91, -1])
def test_stale_or_future_source_time_never_refreshed(age):
    result = p.rates(snapshot(at=190-age), 190)
    assert result['total'] is None and result['lanes'] == {}
    assert result['at'] != datetime.fromtimestamp(190, timezone.utc).isoformat()
    assert result['freshness'] != 'fresh'


def test_complete_total_reconciles_or_has_explicit_unattributed():
    body = snapshot()
    body['total']['tokens_per_min'] = 20
    result = p.rates(body, 190)
    assert result['coverage'] == 'complete'
    assert result['unattributed_tokens_per_min'] == 8
    body['total']['tokens_per_min'] = 5
    assert p.rates(body, 190)['coverage'] == 'partial'
    body['lanes'][0]['token_coverage'] = 'incomplete'
    assert p.rates(body, 190)['coverage'] == 'partial'


def test_truncated_never_complete():
    result = p.rates(snapshot(truncated=True), 190)
    assert result['coverage'] == result['lane_coverage']['alpha'] == 'partial'


@pytest.mark.parametrize('rate', [True, -1, float('nan'), float('inf'), 10**400, '5', [1]])
def test_malformed_rate_is_unknown(rate):
    body = snapshot(known=rate)
    result = p.rates(body, 190)
    assert result['lanes'] == {'alpha': None}
    assert result['total'] is None


def test_one_read_no_independent_minute_fallback(monkeypatch):
    monkeypatch.setattr(p.time, 'time', lambda: 190)
    calls = []
    def cp(path):
        calls.append(path)
        return snapshot()
    class Store:
        def bucketed_sampled(self, *args):
            pytest.fail('different source/window must not be mixed')
    result = p.fetch(cp, Store())
    assert result['total'] == 12
    assert calls == ['/v1/usage/spend']
    assert p.fetch(None, Store())['total'] is None
    def broken(path):
        raise RuntimeError('unavailable')
    assert p.fetch(broken, Store())['total'] is None


def test_fetch_validates_after_request_finishes(monkeypatch):
    clock = [190.0]
    monkeypatch.setattr(p.time, 'time', lambda: clock[0])
    def cp(path):
        clock[0] = 190.1
        return snapshot(at=190.05)
    result = p.fetch(cp)
    assert result['freshness'] == 'fresh'
    assert result['total'] == 12


def test_burn_tokens_rest_route_only_reads_cp(monkeypatch):
    from pathlib import Path
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient
    from throughput_under_test import spend_api
    monkeypatch.setattr(p.time, 'time', lambda: 190)
    calls = []
    def cp(path):
        calls.append(path)
        return snapshot()
    namespace = {'_services': lambda: (object(), object()),
                 '_control_plane': lambda *_: cp,
                 '_state': {'root': Path('/unused-fixture-root')}}
    router, app = APIRouter(), FastAPI()
    spend_api.register(router, namespace)
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get('/v1/burn-tokens')
    assert response.status_code == 200
    assert response.json()['total'] == 12
    assert calls == ['/v1/usage/spend']
