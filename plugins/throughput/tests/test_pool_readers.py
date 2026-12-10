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


@pytest.mark.parametrize('body', [None, {}, {'workers': None}, {'workers': []}])
def test_occupancy_without_any_known_membership_holds(tmp_path, monkeypatch, body):
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    def fail(*a, **k):
        raise OSError('CP unavailable')
    monkeypatch.setattr(store.Store, 'bucketed_sampled', fail)
    monkeypatch.setattr(store, '_cp_request', fail if body is None else lambda *a, **k: body)
    usage = throttle.usage_by_gateway(tmp_path / 'series.sqlite', 6180)
    assert usage is None
    assert throttle.local_share(usage, 'a') == throttle.local_share(usage, 'b') == 0
    monkeypatch.setattr(throttle, 'effective', lambda *a: {
        'mode': throttle.MANUAL, 'percent': 50, 'cap_per_s': 100,
        'set_at': 6000, 'budget_at': 6000, 'pool_caps': {'gemini': 100}})
    for name in ('a', 'b'):
        monkeypatch.setattr(throttle, 'local_name', lambda *a, name=name: name)
        gate = throttle.Gate(tmp_path / name, tmp_path / 'series.sqlite')
        assert gate.plan(6180) == ('hold',)
        assert gate.plan(6180, 'gemini') == ('hold',)


@pytest.mark.parametrize('failure', ['exception', 'malformed', 'empty', 'no_config'])
def test_historical_reporters_do_not_establish_current_membership(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(store.Store, 'bucketed_sampled', lambda *a: ({('a', 'slot_busy'): [1]}, {}))
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: None if failure == 'no_config' else ('unused', 'unused', 'fixture'))
    def request(*a, **k):
        if failure == 'exception':
            raise OSError('CP unavailable')
        return {} if failure == 'malformed' else {'workers': []}
    monkeypatch.setattr(store, '_cp_request', request)
    db = tmp_path / 'series.sqlite'
    usage = throttle.usage_by_gateway(db, 6180)
    assert usage is None
    assert throttle.local_share(usage, 'a') == 0
    monkeypatch.setattr(throttle, 'local_name', lambda *a: 'a')
    monkeypatch.setattr(throttle, 'effective', lambda *a: {
        'mode': throttle.MANUAL, 'percent': 50, 'cap_per_s': 100,
        'set_at': 6000, 'budget_at': 6000, 'pool_caps': {'gemini': 100}})
    gate = throttle.Gate(tmp_path, db)
    assert gate.plan(6180) == ('hold',)
    assert gate.plan(6180, 'gemini') == ('hold',)


def test_provider_history_keeps_disjoint_coverage_unknown(tmp_path, monkeypatch):
    from throughput_under_test import budget_view
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    rows = {('gemini', 'model', 'io'): {3600: 600},
            ('openai-codex', 'model', 'io'): {7200: 1200},
            ('anthropic', 'model', 'io'): {7200: 0}}
    monkeypatch.setattr(store.Store, 'pool_minutes', lambda *a: rows)
    providers = budget_view.history(tmp_path / 'series.sqlite', 10800, span_s=7200)['providers']
    assert providers['gemini']['rate'] == [pytest.approx(600 / 3600), None]
    assert providers['openai-codex']['rate'] == [None, pytest.approx(1200 / 3600)]
    assert providers['anthropic']['rate'] == [None, 0]
    assert providers['gemini']['cumulative'] == [600, 600]


def test_missing_pool_does_not_dilute_observed_pool_or_add_its_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(store, '_aurora_throughput_config', lambda _: ('unused', 'unused', 'fixture'))
    rows = {('anthropic', 'opaque', 'io'): {6120: 60000},
            ('gemini', 'opaque', 'io'): {6060: 0}}
    monkeypatch.setattr(store.Store, 'pool_minutes', lambda *a: rows)
    db = tmp_path / 'series.sqlite'
    assert throttle.provider_rates(db, 6180) == {'anthropic': 1000, 'gemini': 0}
    level = {'mode': throttle.AUTO, 'percent': 0, 'budget_at': 6000,
             'pool_caps': {'anthropic': 250, 'openai-codex': 1000}}
    assert throttle.governed_load(level, db, 6180) == (1000, 250)
    rows.clear()
    rows[('gemini', 'opaque', 'io')] = {6060: 0}
    assert throttle.governed_load(level, db, 6180) == (None, None)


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
    assert result == {'gemini': 5.0, 'openai-codex': 20.0}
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
