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


@pytest.mark.parametrize('provider', ['openai-codex', 'xai-oauth'])
@pytest.mark.parametrize('status,reason', [
    ('completed', None), ('incomplete', 'content_filter'),
    ('incomplete', 'max_output_tokens'), ('failed', None),
])
def test_responses_real_sdk_terminal_usage(provider, status, reason):
    """The actual SDK raises at finalization unless response.completed was seen."""
    openai = pytest.importorskip('openai')
    httpx = pytest.importorskip('httpx')
    model = 'gpt-6.1-sol' if provider == 'openai-codex' else 'grok-4.7'
    raw = {'id': 'resp_usage', 'object': 'response', 'created_at': 1,
           'model': model, 'status': status, 'output': [], 'tools': [],
           'parallel_tool_calls': True, 'tool_choice': 'auto',
           'error': {'code': 'server_error', 'message': 'failed'} if status == 'failed' else None,
           'incomplete_details': {'reason': reason} if reason else None,
           'usage': {'input_tokens': 19, 'output_tokens': 6, 'total_tokens': 25,
                     'input_tokens_details': {'cached_tokens': 8},
                     'output_tokens_details': {'reasoning_tokens': 2}}}
    created = {**raw, 'status': 'in_progress', 'usage': None, 'error': None, 'incomplete_details': None}
    events = [{'type': 'response.created', 'sequence_number': 0, 'response': created},
              {'type': f'response.{status}', 'sequence_number': 1, 'response': raw}]
    sse = ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events)
    with openai.OpenAI(api_key='fixture', base_url='https://example.com/v1',
                       http_client=httpx.Client(transport=httpx.MockTransport(
                           lambda request: httpx.Response(200, text=sse,
                               headers={'content-type': 'text/event-stream'})))) as client:
        if status != 'completed':
            # Guard against replacing this regression with a fake final-response API.
            with client.responses.stream(model='requested-alias', input='x') as stream:
                with pytest.raises(RuntimeError, match='response.completed'):
                    stream.get_final_response()
        invoke = lambda: pl._responses_call(provider, lambda e: client,
                    {'model': 'requested-alias', 'input': 'x'}, pool=Pool(['one']))
        if reason == 'content_filter':
            with pytest.raises(pl.ContentPolicyBlocked):
                invoke()
        elif status != 'completed':
            with pytest.raises(RuntimeError, match='response.completed'):
                invoke()
        else:
            assert invoke()['status'] == 'completed'
    assert tokens(provider, model) == 25
    assert tokens(provider, model, 'cache') == 8
    assert tokens(provider, 'other') == 0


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


@pytest.fixture
def gemini_spend_stub(monkeypatch):
    tracker = NS(check_and_reserve=lambda *a, **kw: None, commit=lambda *a, **kw: 0,
                 release=lambda *a: None)
    monkeypatch.setattr(pl, '_router_state', lambda: (None, tracker, None))
    return tracker


@pytest.mark.parametrize('translate_fails', [False, True])
def test_gemini_raw_native_usage_before_lossy_translation(monkeypatch, gemini_spend_stub, translate_fails):
    model = 'gemini-3.8-flash'
    payloads = [
        {'modelVersion': model, 'usageMetadata': {'promptTokenCount': 21, 'candidatesTokenCount': 9,
            'thoughtsTokenCount': 7, 'cachedContentTokenCount': 10}},
        {'modelVersion': model, 'usageMetadata': {'promptTokenCount': 5, 'candidatesTokenCount': 2,
            'thoughtsTokenCount': 3, 'cachedContentTokenCount': 2}},
    ]
    class NativeClient:
        def __init__(self):
            self.chat = NS(completions=NS(create=self.create))
        def _generate(self, *args):
            return payloads.pop(0)
        def create(self, **kw):
            self._generate('url', {}, None)
            self._generate('url', {}, None)
            if translate_fails:
                raise RuntimeError('translation failed after real usage')
            # A requested model alias and incomplete normalization must not win
            # over Google's actual modelVersion and thoughtsTokenCount.
            return {'model': kw['model'], 'usage': {'prompt_tokens': 26, 'completion_tokens': 11}}
    client = pl._meter_gemini_native_client(NativeClient())
    assert pl._meter_gemini_native_client(client) is client  # no double wrapping
    monkeypatch.setattr(pl, 'gemini_client', lambda e: client)
    invoke = lambda: pl.gemini_chat({'model': 'gemini-3.1-pro-preview', 'messages': []}, pool=Pool(['one']))
    if translate_fails:
        with pytest.raises(RuntimeError, match='translation failed'):
            invoke()
    else:
        invoke()
    assert tokens('gemini', model) == 47
    assert tokens('gemini', model, 'cache') == 12
    assert tokens('gemini', 'gemini-3.1-pro-preview') == 0


def test_gemini_native_missing_raw_usage_never_falls_back_to_alias_estimates(monkeypatch, gemini_spend_stub):
    class NativeClient:
        def __init__(self):
            self.chat = NS(completions=NS(create=self.create))
        def _generate(self, *args):
            return {'modelVersion': 'gemini-3.8-flash'}
        def create(self, **kw):
            self._generate('url', {}, None)
            return {'model': kw['model'], 'usage': {'prompt_tokens': 100, 'completion_tokens': 100}}
    monkeypatch.setattr(pl, 'gemini_client', lambda e: pl._meter_gemini_native_client(NativeClient()))
    pl.gemini_chat({'model': 'gemini-3.8-flash', 'messages': []}, pool=Pool(['one']))
    assert tokens('gemini', 'gemini-3.8-flash') == 0


def test_gemini_real_native_adapter_preserves_raw_model_and_thought_usage(monkeypatch, gemini_spend_stub):
    providers = pytest.importorskip('providers', reason='requires Hermes core Google provider')
    httpx = pytest.importorskip('httpx')
    profile = providers.get_provider_profile('gemini')
    if profile is None:
        pytest.skip('Hermes core Google provider not installed')
    assert profile is not None
    actual = 'gemini-3.8-flash'
    raw = {'modelVersion': actual, 'candidates': [{'content': {'parts': [{'text': 'answer'}]},
                'finishReason': 'STOP'}],
           'usageMetadata': {'promptTokenCount': 21, 'candidatesTokenCount': 9,
               'thoughtsTokenCount': 7, 'cachedContentTokenCount': 10, 'totalTokenCount': 37}}
    # Exercise the production factory as well as the actual native transport and translator.
    create_client = profile.create_client
    http = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=raw)))
    monkeypatch.setattr(profile, 'create_client', lambda **kw: create_client(**kw, http_client=http))
    client = pl.gemini_client(NS(runtime_api_key='fixture', runtime_base_url=None))
    monkeypatch.setattr(pl, 'gemini_client', lambda e: client)
    try:
        out = pl.gemini_chat({'model': 'gemini-3.1-pro-preview', 'messages': []}, pool=Pool(['one']))
        # The core translator reports the requested model, not Google's resolved one.
        assert out['model'] == 'gemini-3.1-pro-preview'
        assert tokens('gemini', actual) == 37
        assert tokens('gemini', actual, 'cache') == 10
        assert tokens('gemini', 'gemini-3.1-pro-preview') == 0
    finally:
        client.close()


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
