"""Aurora-only per-minute throughput series (the path identifies the home/namespace).

One row per (gateway, metric, minute). ``value`` is the count in that minute; NULL means the minute was
not sampled (gateway offline, sampler down, a gap too long to spread). A gateway "reports" a metric when it
has any row for it inside the retention window; one that never reported has no rows, and the API returns
``null`` for its whole series rather than zeros.

Counter baselines (``counters``) survive a restart so a short sampler outage is spread over the minutes it
covered instead of being lost.
"""
from __future__ import annotations

import json
import math
import os
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

_AURORA_GUARD: Optional[dict[str, Any]] = None


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


def _aurora_guard() -> dict[str, Any]:
    global _AURORA_GUARD
    if _AURORA_GUARD is None:
        _AURORA_GUARD = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "aurora_cp.py"))
    return _AURORA_GUARD


_B5_CONFIG_HELPER: Optional[dict[str, Any]] = None


def _aurora_throughput_config(path: Path) -> Optional[tuple[str, str, str]]:
    # Permanent cutover admission is shared with the other B5 stores; the
    # shared Aurora helper still owns env parsing and the HTTP transport.
    import os
    global _B5_CONFIG_HELPER
    if _B5_CONFIG_HELPER is None:
        _B5_CONFIG_HELPER = _load_helper_vars(Path(__file__).with_name("sqlite_cp.py"))
    relative = "cache/throughput/series.sqlite"
    cfg = _B5_CONFIG_HELPER["config"](path, relative, "HERMES_AURORA_THROUGHPUT", require_token=True)
    if cfg is None:
        raise RuntimeError("Aurora throughput configuration required")
    namespace = os.environ.get("HERMES_AURORA_STORE_NAMESPACE", "").strip() or _B5_CONFIG_HELPER["namespace"](path, relative)
    return cfg[0], cfg[1], namespace

def _cp_request(base_url: str, token: str, method: str, endpoint: str, payload=None, params=None, timeout: float = 15.0):
    return _aurora_guard()["request_json"](
        base_url,
        token,
        method,
        endpoint,
        params=params,
        body=payload,
        timeout=timeout,
    )

def pool_provider_rates(rows: dict) -> Optional[dict[str, float]]:
    """Resolved-provider IO rates over each provider's observed wall minutes.

    Other pools' observations are not evidence of zero usage in this pool.
    Models within a pool share its denominator so their parallel rates add.
    """
    totals: dict[str, float] = {}
    minutes: dict[str, set] = {}
    for (provider, _model, kind), per in rows.items():
        if kind == "io" and per:
            totals[provider] = totals.get(provider, 0.0) + sum(float(v) for v in per.values())
            minutes.setdefault(provider, set()).update(per)
    return {p: total / (len(minutes[p]) * 60.0) for p, total in totals.items()} or None


def gateway_usage(series_db: Path, now: float, window_s: int) -> Optional[dict[str, Optional[float]]]:
    """CP worker busy-seconds used only as cap-allocation weights, never tokens.

    Require current CP membership; historical reporters cannot prove the fleet.
    Keep known series reporters and workers with missing occupancy as unknown
    (None) only after a successful membership read.
    The retired slot_busy producer is not an occupancy source.
    """
    until = int(now) // 60 * 60
    usage: dict[str, Optional[float]] = {}
    try:
        sums, _ = Store(Path(series_db)).bucketed_sampled(until - window_s, until, window_s)
        usage = {str(gw): None for gw, _ in sums}
    except Exception:
        pass
    try:
        cfg = _aurora_throughput_config(Path(series_db))
        if cfg is None:
            return None
        url, token, _namespace = cfg
        body = _cp_request(url, token, "GET", "/v1/workers/usage",
                                     params={"window_s": window_s})
        workers = body.get("workers") if isinstance(body, dict) else None
        if not isinstance(workers, list) or not workers:
            return None
        seen = set()
        for worker in workers:
            if not isinstance(worker, dict):
                return None
            name = worker.get("worker_id")
            if not isinstance(name, str) or not name.strip() or name in seen:
                return None
            seen.add(name)
            raw = worker.get("busy_s_window")
            value = (float(raw) if not isinstance(raw, bool) and isinstance(raw, (int, float))
                     and math.isfinite(raw) else None)
            usage[name] = value if value is not None and value >= 0 else None
    except Exception:
        return None
    return usage or None


RETENTION_S = 8 * 24 * 3600
SPREAD_MAX_MIN = 5  # a gap of up to this many minutes is spread evenly; longer gaps are stored as missing

def minute_of(t: float) -> int:
    return int(t // 60) * 60


def spread(m_prev: int, m_now: int, delta: Optional[float]) -> list[tuple[int, Optional[float]]]:
    """Rows for the minutes ``[m_prev, m_now)`` that a delta measured between two samples covers.

    One minute: the whole delta. Up to SPREAD_MAX_MIN minutes: split evenly. Longer, or no delta: every
    minute is missing (None), never 0."""
    n = (m_now - m_prev) // 60
    if n <= 0:
        return []
    if delta is None or n > SPREAD_MAX_MIN:
        first = max(m_prev, m_now - RETENTION_S)  # never write gap rows older than the retention window
        return [(m, None) for m in range(first, m_now, 60)]
    return [(m_prev + 60 * i, delta / n) for i in range(n)]


RESERVED_MODELS = ("other", "unreported")
MODEL_KINDS = ("tokens_io", "tokens_cache")
MAX_MODELS = 64  # per reading: a hostile or buggy registry map cannot create unbounded series



def model_name(model) -> str:
    """Normalize blank names; retain the wire's reserved overflow bucket ``other``.

    ``unreported`` is also reserved by the API. Normalization is idempotent because registry
    baselines and stored deltas pass through this helper independently.
    """
    return str(model).strip()[:128] or "unknown"


def apportion(scalar: float, models: Optional[dict]) -> tuple[dict, float]:
    """Split one scalar delta into per-model deltas plus ``unreported``, always summing to ``scalar``.

    The scalar counter is the authority. Models short of it leave the rest as ``unreported``; models above it
    (per-model cumulative churn: a deleted session removes more model tokens than scalar tokens, a reset in
    one counter) are scaled down proportionally, ``unreported`` 0. Missing/empty ``models`` -> all unreported."""
    scalar = max(0.0, float(scalar))
    parts = {m: float(v) for m, v in (models or {}).items() if v and v > 0}
    total = sum(parts.values())
    if total > scalar:
        f = scalar / total if total else 0.0
        return {m: v * f for m, v in parts.items()}, 0.0
    return parts, scalar - total


def counter_delta(prev: float, cur: float) -> float:
    """A monotonic counter's increase; a decrease means the counter was reset (or rows were deleted): 0."""
    d = cur - prev
    return d if d > 0 else 0.0


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._aurora = _aurora_throughput_config(self.path)
        if self._aurora is None:
            raise RuntimeError("Aurora throughput configuration required")



    def _cp(self, method: str, endpoint: str, *, payload: Optional[dict[str, Any]] = None,
            params: Optional[dict[str, Any]] = None):
        assert self._aurora is not None
        base_url, token, ns = self._aurora
        return _cp_request(
            base_url,
            token,
            method,
            endpoint,
            payload={"namespace": ns, **payload} if payload is not None else None,
            params={"namespace": ns, **params} if params is not None else None,
        )

    # --- writes -------------------------------------------------------------------------------------
    def put(self, gateway: str, metric: str, rows: Iterable[tuple[int, Optional[float]]], *, replace: bool = True):
        """Write minute rows. ``replace=False`` keeps an existing non-NULL value (a gap fill never erases data)."""
        rows = list(rows)
        if not rows:
            return
        self._cp("POST", "/v1/stores/throughput/put", payload={
            "gateway": gateway,
            "metric": metric,
            "rows": [[int(m), v] for m, v in rows],
            "replace": bool(replace),
        })
        return

    def record_delta(self, gateway: str, metric: str, m_prev: int, m_now: int, delta: Optional[float]):
        rows = spread(m_prev, m_now, delta)
        self.put(gateway, metric, [r for r in rows if r[1] is not None])
        self.put(gateway, metric, [r for r in rows if r[1] is None], replace=False)

    def record_models(self, gateway: str, kind: str, m_prev: int, m_now: int, scalar: Optional[float],
                      models: Optional[dict]):
        """Per-model rows for ``[m_prev, m_now)`` next to a scalar delta: ``<kind>:<model>`` rows (non-zero only)
        plus ``<kind>:unreported``, written for every sampled minute (0 included) as the sampled-minute marker of
        the model view. ``scalar`` None (long gap): only missing ``unreported`` rows, never 0. Minutes before
        deployment get no rows: model history starts at deployment."""
        if scalar is None:
            self.record_delta(gateway, f"{kind}:unreported", m_prev, m_now, None)
            return
        normalized = {}
        for key, value in (models or {}).items():
            name = model_name(key)
            normalized[name] = normalized.get(name, 0.0) + value
        parts, unreported = apportion(scalar, normalized)
        unreported += parts.pop("unreported", 0.0)
        for model, v in parts.items():
            self.record_delta(gateway, f"{kind}:{model}", m_prev, m_now, v)
        self.record_delta(gateway, f"{kind}:unreported", m_prev, m_now, unreported)

    def observe_token_counter(self, gateway: str, kind: str, minute: int, value: float, at: Optional[float],
                              models: Optional[dict]):
        """``observe_counter`` for a token scalar plus its per-model cumulative counters (``models`` {model: value};
        None/empty when the machine reports no model map). A model baseline is used only when taken at the scalar's
        previous baseline minute, so a model that is new, came back after being absent, or follows a period without
        a map starts from a baseline (its tokens stay in ``unreported``) instead of a stale cumulative."""
        self._cp("POST", "/v1/stores/throughput/observe-token-counter", payload={
            "gateway": gateway,
            "kind": kind,
            "minute": int(minute),
            "value": float(value),
            "at": at,
            "models": dict(models) if models else None,
        })
        return

    def observe_counter(self, gateway: str, metric: str, minute: int, value: float, at: Optional[float] = None):
        """Feed one cumulative counter reading. The first reading is only a baseline (no row). A reading whose
        report time ``at`` equals the baseline's is stale (the machine stopped reporting): nothing is written now,
        and the gap logic decides on the next fresh reading."""
        self._cp("POST", "/v1/stores/throughput/observe-counter", payload={
            "gateway": gateway,
            "metric": metric,
            "minute": int(minute),
            "value": float(value),
            "at": at,
        })
        return

    def get_meta(self, key: str) -> Optional[str]:
        res = self._cp("GET", f"/v1/stores/throughput/meta/{urllib.parse.quote(key, safe='')}", params={})
        return res.get("value")

    def set_meta(self, key: str, value: str):
        self._cp("PUT", f"/v1/stores/throughput/meta/{urllib.parse.quote(key, safe='')}",
                 payload={"value": str(value)})
        return

    def prune(self, now: float):
        self._cp("POST", "/v1/stores/throughput/prune", payload={"cutoff": int(now) - RETENTION_S})
        return

    # --- reads --------------------------------------------------------------------------------------
    def pool_minutes(self, since: int, until: int) -> dict:
        """Provider-resolved pool counts, keyed by (provider, model, kind), then UTC minute.

        Reset-aware increases are computed per counter before summing replicas/source classes.
        No legacy token fallback: an empty result is missing telemetry, not measured zero.
        Scraper host labels are deliberately not caller/gateway attribution.
        """
        if _aurora_guard()["pytest_live_aurora_blocked"]():
            return {}
        url = os.environ.get("HERMES_VICTORIA_URL", "http://127.0.0.1:8428").rstrip("/")
        query = "sum by (provider, model, kind) (increase(hermes_llm_pool_tokens_total[60s]))"
        qs = urllib.parse.urlencode({"query": query, "start": since + 60, "end": until, "step": 60})
        request = urllib.request.Request(url + "/api/v1/query_range?" + qs,
                                         headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=4.0) as response:
            body = json.loads(response.read().decode("utf-8"))
        if body.get("status") != "success" or body.get("data", {}).get("resultType") != "matrix":
            raise ValueError("invalid pool token query response")
        out = {}
        for row in body["data"]["result"]:
            labels = row["metric"]
            kind = labels.get("kind")
            if kind not in ("io", "cache"):
                continue
            key = (labels.get("provider") or "unknown", labels.get("model") or "unknown", kind)
            per = out.setdefault(key, {})
            for timestamp, raw in row.get("values", []):
                minute, value = int(float(timestamp)) - 60, float(raw)
                if since <= minute < until and minute % 60 == 0 and math.isfinite(value) and value >= 0:
                    per[minute] = per.get(minute, 0.0) + value
        return out

    def reporters(self, now: float) -> set[tuple[str, str]]:
        """(gateway, metric) pairs with any row in the retention window."""
        res = self._cp("GET", "/v1/stores/throughput/reporters", params={"cutoff": int(now) - RETENTION_S})
        return {(g, m) for g, m in res.get("reporters", [])}

    def bucketed(self, since: int, until: int, bucket_s: int) -> dict[tuple[str, str], list[Optional[float]]]:
        """``{(gateway, metric): [sum per bucket]}`` over ``[since, until)``; a bucket with no sampled minute is
        None (missing), a bucket with some sampled minutes sums those."""
        return self.bucketed_sampled(since, until, bucket_s)[0]

    def bucketed_sampled(self, since: int, until: int, bucket_s: int):
        """``(sums, sampled)``: ``bucketed`` plus ``{(gateway, metric): [sampled minutes per bucket]}``, so a
        partly sampled bucket's rate can be its sum over the sampled minutes, not over the whole bucket.

        Aggregation is performed by the control plane, not a local SQL reader."""
        n = (until - since) // bucket_s
        out: dict[tuple[str, str], list[Optional[float]]] = {}
        cover: dict[tuple[str, str], list[int]] = {}
        res = self._cp("GET", "/v1/stores/throughput/bucketed-sampled",
                       params={"since": int(since), "until": int(until), "bucket_s": int(bucket_s)})
        rows = res.get("rows", [])
        for g, m, b, total, sampled in rows:
            arr = out.setdefault((g, m), [None] * n)
            cov = cover.setdefault((g, m), [0] * n)
            if 0 <= b < n and sampled:
                arr[b] = float(total)
                cov[b] = int(sampled)
        return out, cover

    def model_minutes(self, since: int, until: int) -> dict:
        """``{kind: {model: {minute: tokens summed over gateways}}}`` over ``[since, until)`` for the model rows
        (``unreported`` included: it marks the sampled minutes). Minutes where every gateway's row is NULL are
        absent."""
        res = self._cp("GET", "/v1/stores/throughput/model-minutes",
                       params={"since": int(since), "until": int(until)})
        kinds = res.get("kinds", {})
        return {
            k: {
                model: {int(minute): float(total) for minute, total in mins.items()}
                for model, mins in kinds.get(k, {}).items()
            }
            for k in MODEL_KINDS
        }
