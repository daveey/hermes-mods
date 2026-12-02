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

import threading
import time
from typing import Optional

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
        # provider -> [per-bucket (non-cumulative) counts + overflow, sum, count]
        self._hist: dict[str, list] = {}

    def reset(self) -> None:
        with self._lock:
            self._upstream.clear()
            self._http.clear()
            self._hist.clear()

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

    def render(self) -> str:
        with self._lock:
            # Publish a real zero baseline before the first 429 so rate() can show zero
            # rather than an empty panel, and the first incident has a prior sample.
            upstream_values = {(p, "429"): 0 for p in PROVIDER_LABELS if p != "none"}
            upstream_values.update(self._upstream)
            upstream = sorted(upstream_values.items())
            http = sorted(self._http.items())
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
        return "\n".join(out) + "\n"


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
