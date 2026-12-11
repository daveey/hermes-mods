"""CP observed minutes never imply complete fleet/lane coverage."""
from throughput_under_test import pool_rates as p
import pytest


def row(value=12, sampled=1, **changes):
    result = ['worker', 'tokens_io', 0, value, sampled]
    for key, value in changes.items():
        result[int(key)] = value
    return result


def test_cp_observations_preserve_unknown_and_explicit_zero():
    for rows, observed in [([], None), ([row(None, 0)], None),
                           ([row(0)], 0), ([row()], 12)]:
        result = p.rates({'rows': rows}, 190)
        assert result['source'] == 'cp_minutes'
        assert result['total'] is None
        assert result['coverage'] == 'unknown'
        assert result['observed_total'] == observed
        assert result['lanes'] == {}
    assert p.rates({'rows': [row(), ['worker', 'tokens_cache', 0, 999, 1]]}, 190)['observed_total'] == 12


@pytest.mark.parametrize('body', [None, {}, {'rows': [None]},
    {'rows': [row(), row()]}, {'rows': [row(True)]},
    {'rows': [row(-1)]}, {'rows': [row(float('nan'))]},
    {'rows': [row(1, -1)]}, {'rows': [row()] * 4097}])
def test_invalid_reads_do_not_publish_a_subtotal(body):
    result = p.rates(body, 190)
    assert result['total'] is None
    assert result['observed_total'] is None


def test_existing_cp_transport_namespace_and_no_pool_access(monkeypatch):
    monkeypatch.setattr(p.time, 'time', lambda: 190)
    calls = []
    class Store:
        def _cp(self, method, path, *, params):
            calls.append((method, path, params))
            return {'rows': [row(0)]}
    def cp(path):
        assert path == '/v1/lanes'
        return {'lanes': [{'name': 'hermes', 'live_tokens_per_min': 999}]}
    result = p.fetch(cp, Store())
    assert result['total'] is None
    assert result['observed_total'] == 0
    assert result['lanes'] == {'hermes': None}
    assert calls == [('GET', '/v1/stores/throughput/bucketed-sampled',
                      {'since': 120, 'until': 180, 'bucket_s': 60})]
    assert p.fetch(None, Store())['observed_total'] is None


def test_read_rollover_expires_snapshot(monkeypatch):
    times = iter([179, 180])
    monkeypatch.setattr(p.time, 'time', lambda: next(times))
    class Store:
        def _cp(self, *a, **kw):
            return {'rows': [row()]}
    result = p.fetch(lambda _: {'lanes': []}, Store())
    assert result['observed_total'] is None
