"""Prometheus metrics at the real loopback HTTP boundary, with fake upstream clients behind real rotation."""
import http.client
import http.server
import json
import re
import threading
from types import SimpleNamespace as NS

import pytest
from _load import load

pl = load('pool_llm')
tm = pl.telemetry
TOKEN = 'http-fixture-token'
MODEL = 'claude-test'


class Pool:
    def __init__(self, labels):
        self.accounts = [NS(id=f'id-{i}', label=label) for i, label in enumerate(labels)]
        self.exhausted = []

    def entries(self):
        return self.accounts

    def select(self, *, model=None):
        live = [a for a in self.accounts if a.id not in self.exhausted]
        return live[0] if live else None

    def mark_exhausted_and_rotate(self, **kw):
        self.exhausted.append(kw['credential_id'])

    def try_refresh_matching(self, **kw):
        return None


class UpstreamError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status_code = status


def answer(**_):
    body = {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': MODEL,
            'content': [{'type': 'text', 'text': 'hi'}], 'stop_reason': 'end_turn',
            'usage': {'input_tokens': 1, 'output_tokens': 1}}
    return NS(model_dump=lambda **kw: dict(body))


@pytest.fixture
def endpoint(monkeypatch):
    tm.REGISTRY.reset()
    ready = threading.Event()
    servers = []
    original = http.server.ThreadingHTTPServer

    def factory(address, handler):
        srv = original(('127.0.0.1', 0), handler)
        servers.append(srv)
        ready.set()
        return srv

    monkeypatch.setattr(http.server, 'ThreadingHTTPServer', factory)
    monkeypatch.setattr(pl, 'resolve_model', lambda *a: MODEL)
    pool = Pool(['secret-account-one', 'secret-account-two'])
    monkeypatch.setattr(pl, 'load_pool', lambda p: pool)
    plan = []  # per upstream attempt: None = success, int = upstream HTTP error status

    def client(entry):
        def create(**body):
            outcome = plan.pop(0)
            if isinstance(outcome, int):
                raise UpstreamError(outcome, f'upstream {outcome} for {entry.label}')
            if body.get('stream'):
                return iter([NS(model_dump=lambda **kw: {'type': 'message_start'}),
                             NS(model_dump=lambda **kw: {'type': 'message_stop'})])
            return answer()
        return NS(messages=NS(create=create), close=lambda: None)

    monkeypatch.setattr(pl, 'anthropic_client', client)
    thread = threading.Thread(target=pl.serve, daemon=True)
    thread.start()
    assert ready.wait(5)
    port = servers[0].server_port

    def request(method='POST', path='/v1/messages', *, token: str | None = TOKEN, host=None, body=None, headers=()):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True)
            conn.putheader('Host', host or f'127.0.0.1:{port}')
            if token:
                conn.putheader('x-api-key', token)
            for k, v in headers:
                conn.putheader(k, v)
            payload = b'' if method == 'GET' else json.dumps(
                body or {'model': MODEL, 'max_tokens': 8, 'messages': [{'role': 'user', 'content': 'x'}]}).encode()
            conn.putheader('Content-Length', str(len(payload)))
            conn.endheaders(payload)
            r = conn.getresponse()
            return r.status, r.read(), dict(r.getheaders())
        finally:
            conn.close()

    def metrics(**kw):
        status, data, headers = request('GET', '/metrics', token=None, **kw)
        assert status == 200
        return data.decode()

    yield NS(request=request, plan=plan, pool=pool, metrics=metrics, port=port)
    servers[0].shutdown()
    servers[0].server_close()
    thread.join(5)
    tm.REGISTRY.reset()


def sample(text, name, **labels):
    want = ','.join(f'{k}="{v}"' for k, v in labels.items())
    m = re.search(rf'^{name}\{{{re.escape(want)}\}} (\S+)$', text, re.M)
    return float(m.group(1)) if m else 0.0


def test_failover_counts_each_upstream_attempt_once(endpoint):
    endpoint.plan += [429, None]
    status, _, headers = endpoint.request()
    assert status == 200 and json.loads(headers['x-hermes-pool-route'])['account'] == 'secret-account-two'
    text = endpoint.metrics()
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='429') == 1
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='200') == 1
    # One client-visible response despite two upstream attempts: no double count.
    assert sample(text, 'hermes_llm_pool_http_responses_total', provider='anthropic', status='200') == 1
    assert sample(text, 'hermes_llm_pool_http_responses_total', provider='anthropic', status='429') == 0
    assert sample(text, 'hermes_llm_pool_request_duration_seconds_count', provider='anthropic') == 2
    assert sample(text, 'hermes_llm_pool_request_duration_seconds_bucket', provider='anthropic', le='+Inf') == 2
    assert 'secret-account' not in text and 'id-0' not in text and MODEL not in text


def test_all_accounts_rate_limited_is_one_http_429_and_n_attempts(endpoint):
    endpoint.plan += [429, 429]
    status, _, _ = endpoint.request()
    assert status == 429
    text = endpoint.metrics()
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='429') == 2
    assert sample(text, 'hermes_llm_pool_http_responses_total', provider='anthropic', status='429') == 1


def test_non_rotating_upstream_failure_passes_status_through_and_counts_once(endpoint):
    endpoint.plan += [400]
    status, _, _ = endpoint.request()
    assert status == 400
    text = endpoint.metrics()
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='400') == 1
    assert sample(text, 'hermes_llm_pool_http_responses_total', provider='anthropic', status='400') == 1


def test_stream_rotation_before_first_event_counts_429_then_200(endpoint):
    endpoint.plan += [429, None]
    status, data, _ = endpoint.request(body={'model': MODEL, 'max_tokens': 8, 'stream': True,
                                             'messages': [{'role': 'user', 'content': 'x'}]})
    assert status == 200 and b'message_stop' in data
    text = endpoint.metrics()
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='429') == 1
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='200') == 1
    assert sample(text, 'hermes_llm_pool_http_responses_total', provider='anthropic', status='200') == 1


def test_local_refusals_are_http_failures_but_not_upstream_attempts(endpoint):
    assert endpoint.request(token='wrong')[0] == 401
    assert endpoint.request(host='rebind.example')[0] == 403
    assert endpoint.request(path='/v1/nope')[0] == 404
    assert endpoint.request(body={'stream': True}, path='/v1/chat/completions')[0] == 400
    text = endpoint.metrics()
    for code, n in (('401', 1), ('403', 1), ('404', 1), ('400', 1)):
        assert sample(text, 'hermes_llm_pool_http_responses_total', provider='none', status=code) == n
    assert all(float(line.rsplit(' ', 1)[1]) == 0 for line in text.splitlines()
               if line.startswith('hermes_llm_pool_requests_total{'))
    assert 'hermes_llm_pool_request_duration_seconds_bucket' not in text


def test_metrics_is_the_only_unauthenticated_route(endpoint):
    status, data, headers = endpoint.request('GET', '/metrics', token=None)
    assert status == 200 and headers['content-type'].startswith('text/plain; version=0.0.4')
    assert b'# TYPE hermes_llm_pool_requests_total counter' in data
    assert endpoint.request('GET', '/metrics?x=1', token=None)[0] == 200
    for method, path in (('GET', '/health'), ('GET', '/status'), ('GET', '/metrics/'), ('GET', '/v1/router/status'),
                         ('POST', '/metrics'), ('POST', '/v1/messages')):
        assert endpoint.request(method, path, token=None)[0] == 401, (method, path)
    # Loopback boundary still applies to the metrics route.
    assert endpoint.request('GET', '/metrics', token=None, host='rebind.example')[0] == 403
    assert endpoint.request('GET', '/metrics', token=None, headers=[('Origin', 'null')])[0] == 403
    # Scrapes are not counted as served requests.
    assert 'status="200"' not in endpoint.metrics()


def test_embeddings_passthrough_counts_openrouter_attempt(monkeypatch):
    tm.REGISTRY.reset()
    out = {'data': [{'embedding': [0.1]}]}
    pl.embeddings({'model': 'm', 'input': 'x'}, get_key=lambda: 'k',
                  post=lambda *a: (200, json.dumps(out).encode()))
    with pytest.raises(pl.UpstreamError):
        pl.embeddings({'model': 'm', 'input': 'x'}, get_key=lambda: 'k', post=lambda *a: (429, b'slow down'))
    with pytest.raises(OSError):
        pl.embeddings({'model': 'm', 'input': 'x'}, get_key=lambda: 'k',
                      post=lambda *a: (_ for _ in ()).throw(OSError('network down')))
    text = tm.REGISTRY.render()
    assert sample(text, 'hermes_llm_pool_requests_total', provider='openrouter', status='200') == 1
    assert sample(text, 'hermes_llm_pool_requests_total', provider='openrouter', status='429') == 1
    assert sample(text, 'hermes_llm_pool_requests_total', provider='openrouter', status='error') == 1
    tm.REGISTRY.reset()


def test_labels_are_bounded_and_registry_is_thread_safe():
    reg = tm.Registry()
    for i in range(2000):
        reg.observe_upstream(f'account-{i}@example.invalid', 100 + i, 0.2)
    reg.observe_upstream('anthropic', 'boom', 0.2)
    reg.observe_upstream('anthropic', None, 0.2)
    reg.observe_upstream('anthropic', True, 0.2)
    series = re.findall(r'^hermes_llm_pool_requests_total\{(.*?)\}', reg.render(), re.M)
    providers = {re.search(r'provider="([^"]*)"', s).group(1) for s in series}
    assert providers == (set(tm.PROVIDER_LABELS) - {'none'}) | {'other'}
    assert len(series) <= len(tm.PROVIDER_LABELS) * (len(tm._EXACT_STATUS) + 6)
    assert all('@' not in s for s in series)

    reg = tm.Registry()
    workers, per = 16, 500

    def hammer(n):
        for i in range(per):
            reg.observe_upstream('anthropic', 429 if i % 2 else 200, 0.01 * (i % 7))
            reg.observe_http('anthropic', 200)
            if i % 50 == 0:
                reg.render()

    threads = [threading.Thread(target=hammer, args=(n,)) for n in range(workers)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    text = reg.render()
    total = workers * per
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='200') == total / 2
    assert sample(text, 'hermes_llm_pool_requests_total', provider='anthropic', status='429') == total / 2
    assert sample(text, 'hermes_llm_pool_request_duration_seconds_count', provider='anthropic') == total
    assert sample(text, 'hermes_llm_pool_request_duration_seconds_bucket', provider='anthropic', le='+Inf') == total
    assert sample(text, 'hermes_llm_pool_http_responses_total', provider='anthropic', status='200') == total


def test_histogram_buckets_are_cumulative_and_ordered():
    reg = tm.Registry()
    for seconds in (0.05, 0.3, 3.0, 1000.0):
        reg.observe_upstream('gemini', 200, seconds)
    text = reg.render()
    counts = [float(v) for v in re.findall(r'_bucket\{provider="gemini",le="[^"]+"\} (\S+)', text)]
    assert counts == sorted(counts) and counts[0] == 1 and counts[-1] == 4
    assert sample(text, 'hermes_llm_pool_request_duration_seconds_bucket', provider='gemini', le='0.5') == 2
    assert 'le="+Inf"' in text and 'provider="gemini"' in text


def test_policy_block_on_upstream_200_is_not_counted_as_400():
    tm.REGISTRY.reset()

    def blocked():
        raise pl.ContentPolicyBlocked('blocked', provider='openai-codex', status_code=400)

    with pytest.raises(pl.ContentPolicyBlocked):
        tm.timed_attempt('openai-codex', blocked)
    text = tm.REGISTRY.render()
    assert sample(text, 'hermes_llm_pool_requests_total', provider='openai-codex', status='200') == 1
    tm.REGISTRY.reset()
