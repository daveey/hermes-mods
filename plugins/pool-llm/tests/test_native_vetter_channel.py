"""Real socket service adversity. Requires the matching reviewed core channel API."""
import importlib.util
from pathlib import Path
import socket
import struct
import sys
import threading
import time

import pytest

pytest.importorskip('agent.class_routing.channel')
from agent.class_routing.channel import ChannelBinding, VetterChannelClient, encode, receive, send
from agent.class_routing.wire import VETTER_CHANNEL_ORIGIN

path = Path(__file__).parents[1]
sys.path.insert(0, str(path))
import native_vetter_channel as service


def binding(**kwargs):
    return ChannelBinding(**(dict(invocation_id='a' * 64, model='subscription-model',
                                  lifetime=5, requests=1) | kwargs))


def envelope(**kwargs):
    return dict(version=1, invocation_class='native-vetter', invocation_id='a' * 64,
                origin=VETTER_CHANNEL_ORIGIN, provider='openai-codex', billing='subscription',
                sequence=0, body={'model':'subscription-model', 'input':'test'}) | kwargs


def run_service(bound=None, responder=None):
    left, right = socket.socketpair()
    calls = []
    def answer(body, remaining):
        calls.append(body)
        assert remaining() > 0
        return {'output':[]} if responder is None else responder(body)
    thread = threading.Thread(target=service.serve,
                              args=(right, bound or binding()), kwargs={'responder':answer})
    thread.start()
    return left, thread, calls


def test_real_client_service_success_and_request_cap():
    left, thread, calls = run_service()
    client = VetterChannelClient(binding(), left.fileno())
    left.close()
    try:
        assert client.responses({'model':'subscription-model','input':'test'}) == {'output':[]}
        with pytest.raises(ValueError):
            client.responses({'model':'subscription-model','input':'second'})
    finally:
        client.close(); thread.join(timeout=3)
    assert not thread.is_alive()
    assert len(calls) == 1


@pytest.mark.parametrize('mutation', [
    {'billing':'metered'}, {'provider':'gemini'}, {'provider':'openrouter'},
    {'origin':'http://127.0.0.1:8765'}, {'origin':'https://example.com/responses'},
    {'invocation_id':'b' * 64}, {'sequence':1}, {'authorization':'do-not-leak'},
    {'body':{'model':'wrong-model','input':'test'}},
    {'body':{'model':'subscription-model','input':'test','headers':{'authorization':'x'}}},
])
def test_refused_before_upstream(mutation):
    left, thread, calls = run_service()
    try:
        send(left, encode(envelope(**mutation)), 4096, time.monotonic() + 2)
        with pytest.raises(EOFError):
            receive(left, 4096, time.monotonic() + 2)
    finally:
        left.close(); thread.join(timeout=3)
    assert not thread.is_alive()
    assert calls == []


@pytest.mark.parametrize('raw', [b'{"n":NaN}', b'{"n":1e999}', b'{"a":1,"a":2}'])
def test_malformed_framing_revokes(raw):
    left, thread, calls = run_service()
    try:
        left.sendall(struct.pack('!I', len(raw)) + raw)
        with pytest.raises(EOFError):
            receive(left, 4096, time.monotonic() + 2)
    finally:
        left.close(); thread.join(timeout=3)
    assert calls == []
    assert not thread.is_alive()


def test_aggregate_request_budget_and_replay():
    request = encode(envelope())
    left, thread, calls = run_service(binding(requests=2, input_bytes=len(request)))
    try:
        send(left, request, 4096, time.monotonic() + 2)
        receive(left, 4096, time.monotonic() + 2)
        # Budget consumed before dispatch. Header-only refusal, not another call.
        left.sendall(struct.pack('!I', 1))
        with pytest.raises(EOFError):
            receive(left, 4096, time.monotonic() + 2)
    finally:
        left.close(); thread.join(timeout=3)
    assert len(calls) == 1
    assert not thread.is_alive()


def test_exception_never_returns_secret_or_retry():
    def fail(body):
        raise RuntimeError('Bearer PRIVATE_FIXTURE')
    left, thread, calls = run_service(responder=fail)
    try:
        send(left, encode(envelope()), 4096, time.monotonic() + 2)
        assert left.recv(4096) == b''
    finally:
        left.close(); thread.join(timeout=3)
    assert len(calls) == 1
    assert not thread.is_alive()


def test_hard_process_deadline_and_join():
    def stuck(body, remaining):
        threading.Event().wait(10)
        raise AssertionError('deadline failed')
    channel = service.SubscriptionChannel(binding(lifetime=1), responder=stuck)
    client = VetterChannelClient(binding(lifetime=5), channel.payload.fileno())
    channel.release_payload()
    try:
        with pytest.raises(EOFError):
            client.responses({'model':'subscription-model','input':'test'})
        channel.process.join(timeout=3)
        assert not channel.process.is_alive()
        assert channel.process.exitcode < 0
    finally:
        client.close(); channel.revoke_and_join()


def test_explicit_revoke_joins_exact_owner():
    channel = service.SubscriptionChannel(binding())
    assert channel.process.pid
    channel.revoke_and_join()
    assert not channel.process.is_alive()
