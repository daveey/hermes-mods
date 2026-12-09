"""Process-local Prometheus metrics for pool-llm (stdlib only, no account data).

Series (all label values come from closed sets, so cardinality is bounded):

- ``hermes_llm_pool_requests_total{provider,status}``: one increment per actual upstream
  attempt, recorded in exactly one place per call path (``with_rotation`` and the embeddings
  passthrough). A 429 that is then rotated/failed over counts, and so does the retry that
  succeeds. Local refusals that never reach an upstream (bad JSON, 401/403, spend caps,
  no account available) are not upstream attempts.
- ``hermes_llm_pool_request_duration_seconds{provider}``: histogram of the same attempts.
- ``hermes_llm_pool_http_responses_total{provider,status}``: one increment per HTTP response the
  local server sends for a request it served (including 400/401/403/404/429/5xx). ``provider``
  is the last provider the request reached, or ``none``. It is a different quantity from the
  upstream counter (a failed-over request is 1 response but 2+ attempts), so the two are never
  summed.

Not counted: ``GET /metrics`` itself, and failures after a streaming response has started.
"""
from __future__ import annotations

import contextvars
import os
import re
import threading
import time
from contextlib import contextmanager
from typing import Optional

TOKENS = "hermes_llm_pool_tokens_total"
SOURCE_LABELS = frozenset({"interactive", "product", "background", "cron", "triage", "summary", "self_work", "worker", "unknown", "other"})
HOST_LABELS = frozenset({"hub", "worker", "desktop", "unknown", "other"})
LANE_LABELS = frozenset({"hermes", "product", "research", "ops", "unknown", "other"})
# Exact provider model IDs only: aliases are never substituted for a missing upstream model.
# Operators may add at most 128 explicit IDs at process startup; arbitrary wire values collapse to other.
_DEFAULT_MODELS = frozenset({
    "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
    "claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5-20251001",
    "gpt-6-astra", "gpt-6.1-sol", "gpt-6-luna", "gpt-5.4", "gpt-5.3-codex",
    "gpt-5.2", "gpt-5.1-codex-mini", "grok-4.7", "grok-4.6",
    "gemini-4-carbon", "gemini-3.1-pro-preview", "gemini-3.8-flash",
    "text-embedding-3-small", "text-embedding-3-large",
    "openai/text-embedding-3-small", "openai/text-embedding-3-large",
})

def _configured_models():
    extra = os.environ.get("HERMES_POOL_TOKEN_MODELS", "").split(",")
    extra = {x.strip() for x in extra if x.strip()}
    if len(extra) > 128 or any(not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,128}", x) for x in extra):
        raise ValueError("HERMES_POOL_TOKEN_MODELS needs at most 128 explicit model IDs")
    return _DEFAULT_MODELS | extra | {"unknown", "other"}

MODEL_LABELS = frozenset(_configured_models())
_ATTRIBUTION = contextvars.ContextVar("pool_token_attribution", default=("unknown", "unknown", "unknown"))

def _bounded(value, allowed):
    if value is None or value == "":
        return "unknown"
    return value if isinstance(value, str) and value in allowed else "other"

@contextmanager
def caller_attribution(headers=None):
    # No inference from raw card/session IDs; headers are advisory, not authorization.
    h = {str(k).lower(): v for k, v in (headers.items() if headers else [])}
    token = _ATTRIBUTION.set((
        _bounded(h.get("x-hermes-host"), HOST_LABELS),
        _bounded(h.get("x-hermes-source-class"), SOURCE_LABELS),
        _bounded(h.get("x-hermes-lane"), LANE_LABELS),
    ))
    try:
        yield
    finally:
        _ATTRIBUTION.reset(token)


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def token_usage(response):
    """Raw provider usage, before any caller-protocol translation. Never estimate tokens."""
    if not isinstance(response, dict):
        return None
    u = response.get("usage")
    if isinstance(u, dict):
        def detail(key):
            d = u.get(key)
            return _count(d.get("cached_tokens")) if isinstance(d, dict) else 0
        inp = _count(u.get("input_tokens", u.get("prompt_tokens")))
        out = _count(u.get("output_tokens", u.get("completion_tokens")))
        cache = (_count(u.get("cache_read_input_tokens")) + _count(u.get("cache_creation_input_tokens"))
                 + (detail("input_tokens_details") if "input_tokens_details" in u else detail("prompt_tokens_details")))
        return inp + out, cache
    u = response.get("usageMetadata") or response.get("usage_metadata")
    if isinstance(u, dict):
        return (_count(u.get("promptTokenCount", u.get("prompt_token_count")))
                + _count(u.get("candidatesTokenCount", u.get("candidates_token_count")))
                + _count(u.get("thoughtsTokenCount", u.get("thoughts_token_count"))),
                _count(u.get("cachedContentTokenCount", u.get("cached_content_token_count"))))
    return None


def record_response(provider, response):
    usage = token_usage(response)
    if usage is not None:
        model = response.get("model") or response.get("modelVersion") or response.get("model_version")
        REGISTRY.observe_tokens(provider, model, *usage)


class StreamUsage:
    """One upstream Anthropic SSE attempt: merge cumulative snapshots, never sum deltas.

    Finalize even on interruption, counting only usage actually received, and only once.
    """
    def __init__(self, provider):
        self.provider = provider
        self.response = {}
        self.done = False

    def feed(self, event):
        if event.get("type") == "message_start":
            message = event.get("message") or {}
            self.response.update({k: v for k, v in message.items() if k != "usage"})
            self.response.setdefault("usage", {}).update(message.get("usage") or {})
        elif event.get("type") == "message_delta" and isinstance(event.get("usage"), dict):
            self.response.setdefault("usage", {}).update(event["usage"])

    def finish(self):
        if not self.done:
            self.done = True
            record_response(self.provider, self.response)

PROVIDER_LABELS = frozenset({"anthropic", "openai-codex", "xai-oauth", "gemini", "openrouter", "none"})
OTHER = "other"
ERROR = "error"
# Exact codes worth keeping; any other valid code collapses to its class ("4xx"), so a hostile or
# buggy upstream cannot grow the series set.
_EXACT_STATUS = frozenset({
    200, 201, 202, 204, 400, 401, 402, 403, 404, 408, 409, 413, 422, 429, 500, 502, 503, 504, 529,
})
BUCKETS = (0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 320.0)

REQUESTS = "hermes_llm_pool_requests_total"
DURATION = "hermes_llm_pool_request_duration_seconds"
HTTP = "hermes_llm_pool_http_responses_total"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def provider_label(provider: Optional[str]) -> str:
    p = str(provider or "").strip().lower()
    return p if p in PROVIDER_LABELS else OTHER


def status_label(status: object) -> str:
    if isinstance(status, bool) or not isinstance(status, int):
        return ERROR
    if status in _EXACT_STATUS:
        return str(status)
    if 100 <= status <= 599:
        return f"{status // 100}xx"
    return ERROR


class Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._upstream: dict[tuple[str, str], int] = {}
        self._http: dict[tuple[str, str], int] = {}
        self._tokens = {}
        self._minutes = {}
        # provider -> [per-bucket (non-cumulative) counts + overflow, sum, count]
        self._hist: dict[str, list] = {}

    def reset(self) -> None:
        with self._lock:
            self._upstream.clear()
            self._http.clear()
            self._hist.clear()
            self._tokens.clear()
            self._minutes.clear()

    def observe_upstream(self, provider: Optional[str], status: object, seconds: float) -> None:
        prov, stat = provider_label(provider), status_label(status)
        seconds = max(0.0, float(seconds))
        idx = len(BUCKETS)
        for i, bound in enumerate(BUCKETS):
            if seconds <= bound:
                idx = i
                break
        with self._lock:
            self._upstream[(prov, stat)] = self._upstream.get((prov, stat), 0) + 1
            h = self._hist.get(prov)
            if h is None:
                h = self._hist[prov] = [[0] * (len(BUCKETS) + 1), 0.0, 0]
            h[0][idx] += 1
            h[1] += seconds
            h[2] += 1

    def observe_http(self, provider: Optional[str], status: object) -> None:
        key = (provider_label(provider) if provider else "none", status_label(status))
        with self._lock:
            self._http[key] = self._http.get(key, 0) + 1

    def observe_tokens(self, provider, model, io, cache):
        host, source, lane = _ATTRIBUTION.get()
        p, m = provider_label(provider), _bounded(model, MODEL_LABELS)
        minute = int(time.time() // 60) * 60
        with self._lock:
            for kind, amount in (("io", _count(io)), ("cache", _count(cache))):
                key = (p, m, kind, source)
                self._tokens[key] = self._tokens.get(key, 0) + amount
                detail = (p, m, kind, source, host, lane)
                bucket = self._minutes.setdefault(minute, {})
                bucket[detail] = bucket.get(detail, 0) + amount
            self._prune_minutes(minute)

    def _prune_minutes(self, minute):
        # Retain current + previous minute, including when traffic stops. No timer or IO on the hot path.
        for old in list(self._minutes):
            if old < minute - 60:
                del self._minutes[old]

    def export_minutes(self):
        """Non-destructive bounded snapshot for Slice 2; completion-time UTC buckets.

        Consumers deduplicate/upsert by process_started_at, minute and labels; not additive on each poll.
        Process restart resets counters; this is not a durable billing ledger.
        """
        with self._lock:
            self._prune_minutes(int(time.time() // 60) * 60)
            rows = [dict(minute=minute, provider=p, model=m, kind=k, source_class=s,
                         host=h, lane=l, tokens=n)
                    for minute, bucket in sorted(self._minutes.items())
                    for (p, m, k, s, h, l), n in sorted(bucket.items())]
        return {"version": 1, "process_started_at": PROCESS_STARTED_AT, "rows": rows}

    def render(self) -> str:
        with self._lock:
            # Publish a real zero baseline before the first 429 so rate() can show zero
            # rather than an empty panel, and the first incident has a prior sample.
            upstream_values = {(p, "429"): 0 for p in PROVIDER_LABELS if p != "none"}
            upstream_values.update(self._upstream)
            upstream = sorted(upstream_values.items())
            http = sorted(self._http.items())
            tokens = sorted(self._tokens.items())
            hist = sorted((p, (list(h[0]), h[1], h[2])) for p, h in self._hist.items())
        out = [
            f"# HELP {REQUESTS} Upstream provider attempts by provider and HTTP status (429s included).",
            f"# TYPE {REQUESTS} counter",
        ]
        out += [f'{REQUESTS}{{provider="{p}",status="{s}"}} {n}' for (p, s), n in upstream]
        out += [
            f"# HELP {DURATION} Upstream attempt latency in seconds by provider.",
            f"# TYPE {DURATION} histogram",
        ]
        for prov, (counts, total, n) in hist:
            running = 0
            for bound, c in zip(BUCKETS, counts):
                running += c
                out.append(f'{DURATION}_bucket{{provider="{prov}",le="{bound:g}"}} {running}')
            out.append(f'{DURATION}_bucket{{provider="{prov}",le="+Inf"}} {n}')
            out.append(f'{DURATION}_sum{{provider="{prov}"}} {total:.6f}')
            out.append(f'{DURATION}_count{{provider="{prov}"}} {n}')
        out += [
            f"# HELP {HTTP} HTTP responses sent by the local pool-llm server by last provider and status.",
            f"# TYPE {HTTP} counter",
        ]
        out += [f'{HTTP}{{provider="{p}",status="{s}"}} {n}' for (p, s), n in http]
        out += [f"# HELP {TOKENS} Provider-reported input plus output (io) and cached read/write (cache) tokens.",
                f"# TYPE {TOKENS} counter"]
        out += [f'{TOKENS}{{provider="{p}",model="{m}",kind="{k}",source_class="{s}"}} {n}'
                for (p, m, k, s), n in tokens]
        return "\n".join(out) + "\n"


PROCESS_STARTED_AT = time.time_ns()
REGISTRY = Registry()


def timed_attempt(provider: Optional[str], call, *args, **kwargs):
    """Run one upstream attempt, recording its status and latency exactly once."""
    start = time.monotonic()
    status: object = ERROR
    try:
        result = call(*args, **kwargs)
        status = 200
        return result
    except BaseException as exc:
        # SDK HTTP failures can also carry a provider usage envelope. No estimates or synthetic usage.
        record_response(provider, getattr(exc, "body", None))
        status = _exception_status(exc)
        raise
    finally:
        REGISTRY.observe_upstream(provider, status, time.monotonic() - start)


def _exception_status(exc: BaseException) -> object:
    # A synthetic policy block (e.g. Codex "incomplete: content_filter") arrives on an upstream 200.
    if type(exc).__name__ == "ContentPolicyBlocked" and not _has_response(exc):
        return 200
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None) if resp is not None else None
    return code if isinstance(code, int) else ERROR


def _has_response(exc: BaseException) -> bool:
    return getattr(exc, "response", None) is not None
