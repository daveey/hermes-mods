"""Pool tokens, not session counters or requested aliases, feed throughput readers."""
import json
import urllib.parse
from unittest.mock import Mock

import pytest

from throughput_under_test import store, throttle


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
