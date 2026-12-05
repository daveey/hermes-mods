"""Subscription-only credential-owner service for an inherited vetter capability.

No listener and no environment/argv-selected endpoint. The serving process stays
outside the native payload cgroup; its supervisor must join it as auxiliary work.
"""
from __future__ import annotations

import os
import resource
import select
import signal
import socket
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

from agent.class_routing.channel import ChannelBinding, encode, receive, send
from agent.class_routing.wire import fence_sdk_client, verify_vetter_channel_request


_maintenance_scope_active = False


@contextmanager
def _maintenance_http_policy(remaining):
    """Fence Codex maintenance before load/select, not just SDK inference.

    This process-local adapter is confined to the dedicated single-thread owner.
    Never install it in a gateway worker or mutate the generic core defaults.
    """
    global _maintenance_scope_active
    if (threading.current_thread() is not threading.main_thread()
            or threading.active_count() != 1 or _maintenance_scope_active):
        raise ValueError('Maintenance policy requires an exclusive single-threaded owner')
    from hermes_cli import auth_codex
    import httpx

    original = auth_codex._codex_http_client
    allowed = frozenset({
        ('GET', 'https://chatgpt.com/backend-api/wham/usage'),
        ('POST', 'https://auth.openai.com/oauth/token'),
    })

    def check(request):
        if remaining() <= 0:
            raise TimeoutError('Subscription channel deadline')
        if (request.method, str(request.url)) not in allowed:
            raise ValueError('Noncanonical subscription maintenance request')

    def client_factory(**kwargs):
        # Current core callers supply only these; unknown new routing options
        # must fail closed rather than creating an unchecked client/transport.
        if set(kwargs) - {'timeout', 'headers'}:
            raise ValueError('Unsupported maintenance client options')
        timeout = remaining()
        if timeout <= 0:
            raise TimeoutError('Subscription channel deadline')
        kwargs['timeout'] = httpx.Timeout(min(timeout, 20.0))
        client = original(trust_env=False, follow_redirects=False, **kwargs)
        # Keep the core's 1 MiB response cap. httpx request hooks execute before
        # transport selection/send, including credential-bearing refresh POSTs.
        client.event_hooks['request'].insert(0, check)
        return client

    _maintenance_scope_active = True
    auth_codex._codex_http_client = client_factory
    try:
        yield
    finally:
        auth_codex._codex_http_client = original
        _maintenance_scope_active = False


def subscription_response(body, remaining):
    """Use the existing shared Codex pool and rotation; never the paid router."""
    with _maintenance_http_policy(remaining):
        return _subscription_response(body, remaining)


def _subscription_response(body, remaining):
    from agent.credential_pool import load_pool
    import pool_llm

    pool = load_pool('openai-codex', allowed_auth_types={'oauth'})
    model = body['model']

    def call(entry):
        if entry.auth_type != 'oauth':
            raise ValueError('Subscription OAuth required')
        client = pool_llm.codex_client(entry)
        import httpx
        http = httpx.Client(trust_env=False, follow_redirects=False,
                            timeout=max(.1, remaining()))
        bounded = client.with_options(http_client=http, timeout=max(.1, remaining()), max_retries=0)
        metadata = dict(billing_group='subscription', selected_provider='openai-codex',
                        selected_model=model)
        agent = SimpleNamespace(provider='openai-codex', model=model,
                                api_key=entry.runtime_api_key, base_url=str(client.base_url),
                                api_mode='codex_responses', _credential_pool=pool,
                                _subscription_class_route={'metadata': metadata})
        try:
            fence_sdk_client(agent, bounded)
            with bounded.responses.stream(**pool_llm.codex_responses_body(body)) as stream:
                result = stream.get_final_response().model_dump(exclude_none=True)
            # No provider exception/header/credential/cooldown object crosses.
            allowed = {'id', 'object', 'created_at', 'status', 'model', 'output', 'usage',
                       'incomplete_details'}
            return {key: value for key, value in result.items() if key in allowed}
        finally:
            bounded.close()
            client.close()

    return pool_llm.with_rotation(call, pool, model=model, provider='openai-codex',
                                  allow_5xx_retry=False, reroute_on_policy_block=True)


def serve(conn, binding, *, responder=subscription_response):
    """Run in the owner process. Any failure revokes, without detailed error reply."""
    deadline = time.monotonic() + binding.lifetime
    input_left, output_left = binding.input_bytes, binding.output_bytes
    try:
        for sequence in range(binding.requests):
            value, size = receive(conn, input_left, deadline)
            input_left -= size  # count even refused/ambiguous requests
            verify_vetter_channel_request(value, invocation_id=binding.invocation_id,
                                          model=binding.model, sequence=sequence)
            response = responder(value['body'], lambda: deadline - time.monotonic())
            raw = encode({'sequence': sequence, 'response': response})
            send(conn, raw, output_left, deadline)
            output_left -= len(raw)
    except Exception:
        # Never return upstream exceptions: they may carry URLs/auth headers.
        return False
    finally:
        conn.close()
    return True


def _owner(server, payload, binding, responder, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, [])
    signal.setitimer(signal.ITIMER_REAL, remaining)
    resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024 * 1024, 1024 * 1024 * 1024))
    payload.close()
    # Do not keep supervisor locks/channels alive in the credential owner.
    # Fork is restricted to the dedicated single-threaded supervisor above.
    for name in os.listdir('/proc/self/fd'):
        fd = int(name)
        if fd > 2 and fd != server.fileno():
            try:
                os.close(fd)
            except OSError:
                pass  # listdir's own descriptor is already closed
    # Hard process lifetime also bounds stuck refresh/stream/backoff paths, not
    # merely socket inactivity. Parent still must join this exact process.
    return serve(server, binding, responder=responder)


class _OwnerProcess:
    """Owned fork + retained pidfd; no multiprocessing sentinel can be forged by EOF."""
    def __init__(self, server, payload, binding, responder, deadline):
        self._exitcode = None
        self.pid = os.fork()
        if self.pid == 0:
            status = 125
            try:
                status = 0 if _owner(server, payload, binding, responder, deadline) else 1
            finally:
                os._exit(status)
        try:
            self.pidfd = os.pidfd_open(self.pid)
        except BaseException:
            # Still our unreaped child: its PID cannot have been reused.
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
            raise

    @property
    def exitcode(self):
        if self._exitcode is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self._exitcode = os.waitstatus_to_exitcode(status)
                os.close(self.pidfd)
        return self._exitcode

    def is_alive(self):
        return self.exitcode is None

    def join(self, timeout=None):
        if self.exitcode is None:
            ready, _, _ = select.select([self.pidfd], [], [], timeout)
            if ready:
                _, status = os.waitpid(self.pid, 0)
                self._exitcode = os.waitstatus_to_exitcode(status)
                os.close(self.pidfd)

    def _signal(self, number):
        if self.exitcode is None:
            try:
                signal.pidfd_send_signal(self.pidfd, number)
            except ProcessLookupError:
                pass  # exact child exited between observation and signal

    def terminate(self):
        self._signal(signal.SIGTERM)

    def kill(self):
        self._signal(signal.SIGKILL)


class SubscriptionChannel:
    """One invocation capability, owned until explicit revoke_and_join().

    Create in a dedicated trusted owner process before native launch. Fork only
    from that single-threaded supervisor, not an arbitrary gateway worker thread.
    No daemonization or automatic respawn. The normal account/profile context is
    inherited only by the credential owner, never by the sandbox payload.
    """
    def __init__(self, binding: ChannelBinding, *, responder=subscription_response):
        if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
            raise ValueError('Subscription channel requires a dedicated single-threaded supervisor')
        if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
            raise ValueError('Subscription channel requires exclusive child reaping custody')
        self.binding = binding
        server, self.payload = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.process = _OwnerProcess(server, self.payload, binding, responder,
                                         time.monotonic() + binding.lifetime)
        except BaseException:
            server.close()
            self.payload.close()
            raise
        server.close()

    def release_payload(self):
        """Close supervisor copy immediately after native launch duplicated fd 0."""
        self.payload.close()

    def revoke_and_join(self):
        self.payload.close()
        if self.process.is_alive():
            self.process.terminate()
        self.process.join(timeout=5)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(timeout=5)
        if self.process.is_alive():
            raise RuntimeError('Credential-owner closure remains unknown')
        return self.process.exitcode
