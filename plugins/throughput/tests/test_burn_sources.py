"""Use real CP spend response shape for lane inventory, never invented samples."""
from throughput_under_test import pool_rates as p


class CP:
    def __init__(self, body):
        self.body, self.calls = body, []

    def __call__(self, path):
        self.calls.append(path)
        assert path == '/v1/usage/spend'
        return self.body


class Store:
    def _cp(self, method, path, *, params):
        assert method == 'GET'
        assert path == '/v1/stores/throughput/bucketed-sampled'
        return {'rows': []}


def test_live_spend_lanes_do_not_imply_token_reporting(monkeypatch):
    monkeypatch.setattr(p.time, 'time', lambda: 190)
    cp = CP({'source': 'cp_run_usage', 'at': '1970-01-01T00:03:10Z',
             'lanes': [{'lane': 'alpha', 'coverage': 'incomplete',
                        'usd_per_hour': None, 'known_usd_per_hour': 0.0},
                       {'lane': 'beta', 'coverage': 'complete', 'usd_per_hour': 0.0}],
             'total': {'coverage': 'incomplete', 'usd_per_hour': None}})
    result = p.fetch(cp, Store())
    assert cp.calls == ['/v1/usage/spend']
    assert result['lanes'] == {'alpha': None, 'beta': None}
    assert result['lane_coverage'] == {'alpha': 'unknown', 'beta': 'unknown'}
    assert result['total'] is None
    assert result['observed_total'] is None


def test_foreign_or_missing_spend_source_cannot_invent_lanes(monkeypatch):
    monkeypatch.setattr(p.time, 'time', lambda: 190)
    for body in ({}, {'source': 'pool', 'lanes': [{'lane': 'alpha'}]}, None):
        cp = CP(body)
        assert p.fetch(cp, Store())['lanes'] == {}
        assert cp.calls == ['/v1/usage/spend']
