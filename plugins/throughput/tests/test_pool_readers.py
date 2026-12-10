"""Pool tokens, not session counters or requested aliases, feed throughput readers."""
import json
import urllib.parse
from unittest.mock import Mock

import pytest

from throughput_under_test import store, throttle


@pytest.mark.parametrize('workers', [[{'worker_id': 'a', 'busy_s_window': 900}, {}],
                                    [None], [{'worker_id': ' '}],
                                    [{'worker_id': 'a'}, {'worker_id': 'a'}]])
def test_incomplete_membership_cannot_allocate_a_whole_cap(tmp_path, monkeypatch, workers):
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    monkeypatch.setattr(store.Store, 'bucketed_sampled', lambda *a: ({}, {}))
    monkeypatch.setattr(store, '_cp_request', lambda *a, **k: {'workers': workers})
    usage = throttle.usage_by_gateway(tmp_path / 'series.sqlite', 6180)
    assert usage is None
    assert throttle.local_share(usage, 'a') == 0.0
    assert throttle.local_share(usage, 'b') == 0.0
    monkeypatch.setattr(throttle, 'effective', lambda *a: {
        'mode': throttle.MANUAL, 'percent': 50, 'cap_per_s': 100,
        'set_at': 6000, 'budget_at': 6000, 'pool_caps': {'gemini': 100}})
    gate = throttle.Gate(tmp_path, tmp_path / 'series.sqlite')
    assert gate.plan(6180) == ('hold',)
    assert gate.plan(6180, 'gemini') == ('hold',)


def test_pool_query_and_resolved_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    monkeypatch.setattr(store, '_aurora_guard', lambda: {'pytest_live_aurora_blocked': lambda: False})
    monkeypatch.setenv('HERMES_VICTORIA_URL', 'http://vm.invalid')
    queries = []

    def fetch(request, timeout):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query)
        queries.append(query)
        assert timeout == 4.0
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps({'status': 'success', 'data': {
            'resultType': 'matrix', 'result': [
                {'metric': {'provider': 'gemini', 'model': 'other', 'kind': 'io'},
                 'values': [[6060, '600'], [6120, '0'], [6180, 'NaN']]},
                {'metric': {'provider': 'openai-codex', 'model': 'unknown', 'kind': 'io'},
                 'values': [[6060, '1200']]},
                {'metric': {'provider': 'gemini', 'model': 'other', 'kind': 'cache'},
                 'values': [[6060, '9000']]},
            ]}}).encode()
        return response

    monkeypatch.setattr(store.urllib.request, 'urlopen', fetch)
    result = throttle.provider_rates(tmp_path / 'series.sqlite', 6180)
    assert result == {'gemini': 5.0, 'openai-codex': 10.0}
    assert queries[0]['end'] == ['6180']
    assert queries[0]['step'] == ['60']
    assert queries[0]['query'] == [
        'sum by (provider, model, kind) (increase(hermes_llm_pool_tokens_total[60s]))']


def test_pool_unavailable_is_unknown_not_legacy(tmp_path, monkeypatch):
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    monkeypatch.setattr(store.Store, 'pool_minutes', lambda *a: {})
    monkeypatch.setattr(store.Store, 'model_minutes', lambda *a: pytest.fail('legacy token fallback'))
    assert throttle.provider_rates(tmp_path / 'series.sqlite', 6180) is None


def test_fleet_and_history_use_resolved_pool_only(tmp_path, monkeypatch):
    from throughput_under_test import budget_view
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    rows = {('gemini', 'other', 'io'): {3600: 600, 3660: 0},
            ('openai-codex', 'unknown', 'io'): {3600: 1200},
            ('gemini', 'other', 'cache'): {3600: 9000}}
    monkeypatch.setattr(store.Store, 'pool_minutes', lambda *a: rows)
    monkeypatch.setattr(store.Store, 'bucketed_sampled', lambda *a: pytest.fail('legacy tokens'))
    monkeypatch.setattr(store.Store, 'model_minutes', lambda *a: pytest.fail('legacy models'))
    db = tmp_path / 'series.sqlite'
    assert throttle._fleet_minutes(db, 3600, 7200) == {3600: 1800, 3660: 0}
    result = budget_view.history(db, 7200, span_s=3600)
    assert result['providers']['gemini']['cumulative'] == [600]
    assert result['providers']['openai-codex']['rate'] == [pytest.approx(1200 / 3600)]


def test_pool_missing_and_observed_zero_are_distinct(tmp_path, monkeypatch):
    from throughput_under_test import budget_view
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    monkeypatch.setattr(store.Store, 'pool_minutes', lambda *a: {})
    db = tmp_path / 'series.sqlite'
    assert throttle._fleet_minutes(db, 3600, 7200) == {}
    assert budget_view.history(db, 7200, span_s=3600)['providers'] == {}
    monkeypatch.setattr(store.Store, 'pool_minutes', lambda *a: {('gemini', 'model', 'io'): {3600: 0}})
    assert throttle.provider_rates(db, 7200) == {'gemini': 0}
