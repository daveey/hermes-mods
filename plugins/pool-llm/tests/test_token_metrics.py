"""Token accounting observes upstream data before translation, retries and SSE replay."""
import json
import threading
from types import SimpleNamespace as NS

import pytest
from test_metrics import endpoint, pl, tm, Pool, sample, UpstreamError

MODEL = 'claude-opus-5-5'


@pytest.fixture(autouse=True)
def registry():
    tm.REGISTRY.reset()
    yield
    tm.REGISTRY.reset()


def tokens(provider='anthropic', model=MODEL, kind='io', source='unknown'):
    return sample(tm.REGISTRY.render(), tm.TOKENS, provider=provider, model=model,
                  kind=kind, source_class=source)


@pytest.mark.parametrize('body,expected', [
    ({'usage': {'input_tokens': 10, 'output_tokens': 3, 'cache_read_input_tokens': 7,
                'cache_creation_input_tokens': 4}}, (13, 11)),
    ({'usage': {'input_tokens': 10, 'output_tokens': 3, 'input_tokens_details': {'cached_tokens': 7}}}, (13, 7)),
    ({'usage': {'prompt_tokens': 10, 'completion_tokens': 3, 'prompt_tokens_details': {'cached_tokens': 7}}}, (13, 7)),
    ({'usageMetadata': {'promptTokenCount': 10, 'candidatesTokenCount': 3, 'thoughtsTokenCount': 2,
                        'cachedContentTokenCount': 7}}, (15, 7)),
    ({'usage_metadata': {'prompt_token_count': 10, 'candidates_token_count': 3, 'thoughts_token_count': 2,
                         'cached_content_token_count': 7}}, (15, 7)),
    ({'usage': {'input_tokens': True, 'output_tokens': -1, 'cache_read_input_tokens': '5'}}, (0, 0)),
    ({}, None),
])
def test_provider_usage_formats(body, expected):
    assert tm.token_usage(body) == expected


def test_anthropic_raw_before_translation(monkeypatch):
    raw = {'model': MODEL, 'content': [], 'usage': {'input_tokens': 10, 'output_tokens': 3,
           'cache_read_input_tokens': 7, 'cache_creation_input_tokens': 4}}
    monkeypatch.setattr(pl, 'anthropic_client', lambda e: NS(messages=NS(create=lambda **kw:
                        NS(model_dump=lambda **kw: raw))))
    pl.anthropic_messages({'model': 'requested-alias', 'messages': []}, pool=Pool(['one']))
    assert tokens() == 13 and tokens(kind='cache') == 11
    assert tokens(model='other') == 0


@pytest.mark.parametrize('provider', ['openai-codex', 'xai-oauth'])
@pytest.mark.parametrize('blocked', [False, True])
def test_responses_sse_final_including_policy_block(monkeypatch, provider, blocked):
    model = 'gpt-6.1-sol' if provider == 'openai-codex' else 'grok-4.7'
    raw = {'model': model, 'status': 'incomplete' if blocked else 'completed',
           'incomplete_details': {'reason': 'content_filter'} if blocked else None,
           'usage': {'input_tokens': 19, 'output_tokens': 6, 'input_tokens_details': {'cached_tokens': 8}}}
    class Stream:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get_final_response(self): return NS(model_dump=lambda **kw: raw)
    client = lambda e: NS(responses=NS(stream=lambda **kw: Stream()))
    if blocked:
        with pytest.raises(pl.ContentPolicyBlocked):
            pl._responses_call(provider, client, {'model': 'requested-alias'}, pool=Pool(['one']))
    else:
        pl._responses_call(provider, client, {'model': 'requested-alias'}, pool=Pool(['one']))
    assert tokens(provider, model) == 25 and tokens(provider, model, 'cache') == 8


def test_gemini_normalized_chat(monkeypatch):
    model = 'gemini-3.8-flash'
    tracker = NS(check_and_reserve=lambda *a, **kw: None, commit=lambda *a, **kw: 0,
                 release=lambda *a: None)
    monkeypatch.setattr(pl, '_router_state', lambda: (None, tracker, None))
    raw = {'model': model, 'usage': {'prompt_tokens': 21, 'completion_tokens': 9,
           'prompt_tokens_details': {'cached_tokens': 10}}}
    monkeypatch.setattr(pl, 'gemini_client', lambda e: NS(chat=NS(completions=NS(create=lambda **kw: raw))))
    pl.gemini_chat({'model': model, 'messages': []}, pool=Pool(['one']))
    assert tokens('gemini', model) == 30 and tokens('gemini', model, 'cache') == 10


def test_retry_accounts_each_completed_attempt_once(monkeypatch):
    n = 0
    def client(entry):
        def create(**kw):
            nonlocal n
            n += 1
            if n == 1:
                raise UpstreamError(429, 'retry')
            return NS(model_dump=lambda **kw: {'model': MODEL, 'usage': {'input_tokens': 5, 'output_tokens': 2}})
        return NS(messages=NS(create=create))
    monkeypatch.setattr(pl, 'anthropic_client', client)
    pl.anthropic_messages({'model': MODEL, 'messages': []}, pool=Pool(['one', 'two']))
    assert n == 2 and tokens() == 7
    # A second actual upstream completion is another 7, not deduplicated by response ID.
    pl.anthropic_messages({'model': MODEL, 'messages': []}, pool=Pool(['one']))
    assert tokens() == 14


def test_failed_over_policy_attempt_not_lost(monkeypatch):
    # First provider's real consumed usage survives a downstream reroute/error.
    test_responses_sse_final_including_policy_block(monkeypatch, 'openai-codex', True)
    test_anthropic_raw_before_translation(monkeypatch)
    assert tokens('openai-codex', 'gpt-6.1-sol') == 25
    assert tokens() == 13


def test_stream_cumulative_usage_and_idempotent_finish():
    meter = tm.StreamUsage('anthropic')
    meter.feed({'type': 'message_start', 'message': {'model': MODEL, 'usage': {
        'input_tokens': 8, 'output_tokens': 1, 'cache_read_input_tokens': 5,
        'cache_creation_input_tokens': 2}}})
    meter.feed({'type': 'message_delta', 'usage': {'output_tokens': 4}})
    meter.feed({'type': 'message_delta', 'usage': {'output_tokens': 9}})
    meter.finish()
    meter.finish()
    assert tokens() == 17 and tokens(kind='cache') == 7


def test_stream_interrupted_counts_only_received_usage():
    meter = tm.StreamUsage('anthropic')
    meter.feed({'type': 'message_start', 'message': {'model': MODEL, 'usage': {'input_tokens': 8}}})
    meter.finish()
    assert tokens() == 8


def test_http_attribution_and_export_auth(endpoint):
    endpoint.plan += [None, None]
    assert endpoint.request(headers=[('X-Hermes-Host', 'worker'), ('X-Hermes-Source-Class', 'cron'),
                                    ('X-Hermes-Lane', 'hermes')])[0] == 200
    assert endpoint.request()[0] == 200
    assert tokens(model='other', source='cron') == 2
    assert tokens(model='other') == 2
    assert endpoint.request('GET', '/v1/usage/minutes', token=None)[0] == 401
    status, data, _ = endpoint.request('GET', '/v1/usage/minutes')
    assert status == 200
    rows = json.loads(data)['rows']
    assert any(r['host'] == 'worker' and r['lane'] == 'hermes' and r['tokens'] == 2 for r in rows)


def test_closed_labels_and_minute_retention(monkeypatch):
    now = [120]
    monkeypatch.setattr(tm.time, 'time', lambda: now[0])
    for i in range(1000):
        with tm.caller_attribution({'X-Hermes-Host': f'host-{i}', 'X-Hermes-Source-Class': f'session-{i}',
                                    'X-Hermes-Lane': f'card-{i}'}):
            tm.REGISTRY.observe_tokens(f'provider-{i}', f'model-{i}', 2, 1)
    rows = tm.REGISTRY.export_minutes()['rows']
    assert len(rows) == 2
    assert all(r['model'] == r['host'] == r['lane'] == r['source_class'] == 'other' for r in rows)
    assert not any(x in tm.REGISTRY.render() for x in ('host-', 'session-', 'card-', 'model-'))
    now[0] = 180
    tm.REGISTRY.observe_tokens('anthropic', None, 1, 0)
    assert len(tm.REGISTRY.export_minutes()['rows']) == 4
    now[0] = 300
    assert tm.REGISTRY.export_minutes()['rows'] == []
    assert tokens('other', 'other', source='other') == 2000


def test_http_live_sse_final_usage_is_not_replayed_twice(endpoint, monkeypatch):
    events = [
        {'type': 'message_start', 'message': {'model': MODEL, 'usage': {
            'input_tokens': 12, 'output_tokens': 1, 'cache_read_input_tokens': 6}}},
        {'type': 'message_delta', 'usage': {'output_tokens': 7}},
        {'type': 'message_stop'},
    ]
    class Stream:
        def __iter__(self):
            return iter([NS(model_dump=lambda e=e, **kw: e) for e in events])
        def close(self): pass
    monkeypatch.setattr(pl, 'anthropic_client', lambda e: NS(messages=NS(create=lambda **kw: Stream()), close=lambda: None))
    status, data, _ = endpoint.request(body={'model': MODEL, 'max_tokens': 8, 'stream': True,
                                            'messages': [{'role': 'user', 'content': 'x'}]})
    assert status == 200 and b'message_stop' in data
    assert tokens() == 19 and tokens(kind='cache') == 6
    endpoint.metrics()
    assert tokens() == 19


def test_sdk_error_with_real_usage_then_retry(monkeypatch):
    calls = [0]
    def call(entry):
        calls[0] += 1
        if calls[0] == 1:
            exc = UpstreamError(503, 'retry')
            exc.body = {'model': MODEL, 'usage': {'input_tokens': 2, 'output_tokens': 1}}
            raise exc
        tm.record_response('anthropic', {'model': MODEL, 'usage': {'input_tokens': 5, 'output_tokens': 1}})
        return 'ok'
    assert pl.with_rotation(call, Pool(['one']), provider='anthropic', allow_5xx_retry=True) == 'ok'
    assert tokens() == 9


def test_embedding_model_before_requested_alias_overwrite():
    out = {'model': 'openai/text-embedding-3-small', 'data': [{'embedding': [0.1]}],
           'usage': {'prompt_tokens': 7, 'total_tokens': 7}}
    pl.embeddings({'model': 'alias', 'input': 'x'}, get_key=lambda: 'fake',
                  post=lambda *a: (200, json.dumps(out).encode()))
    assert tokens('openrouter', 'openai/text-embedding-3-small') == 7
    assert tokens('openrouter', 'other') == 0


def test_concurrent_attribution_isolation():
    def run(source):
        with tm.caller_attribution({'X-Hermes-Source-Class': source}):
            for _ in range(100):
                tm.REGISTRY.observe_tokens('anthropic', MODEL, 1, 0)
    threads = [threading.Thread(target=run, args=(s,)) for s in ('cron', 'interactive')]
    for t in threads: t.start()
    for t in threads: t.join()
    assert tokens(source='cron') == tokens(source='interactive') == 100
    assert tokens() == 0
