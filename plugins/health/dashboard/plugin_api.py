"""GET /api/plugins/health/{ping,snapshot,incidents,domain/{domain_id}}.

Thin async proxy to the local hermes-telemetry-bridge (default http://127.0.0.1:9464,
overridable via HERMES_TELEMETRY_BRIDGE_URL). Returns a valid hermes-health/v1 critical
envelope with a TelemetryBridgeUnreachable incident whenever the bridge cannot be reached,
so Hermes Desktop always renders an explicit diagnostic state rather than a blank error.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
import re
import time
from typing import Any, Dict, Optional, Tuple
import weakref

from fastapi import APIRouter, HTTPException, Query
import httpx

router = APIRouter()

DEFAULT_BRIDGE_URL = "http://127.0.0.1:9464"
DEFAULT_TIMEOUT_S = 1.5
VALID_WINDOWS = ("1h", "24h", "7d")
DOMAIN_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{0,63}\Z")

_CACHE_TTL_S = 5.0
# Span Desktop's 15s foreground poll plus Chromium's 60s background-tab timer coalescing
# while surfacing a dead bridge within <=90s of the last successful upstream refresh.
# Active keys (accessed within _PREWARM_IDLE_S) are prewarmed every _CACHE_TTL_S via a
# zero-pending-task call_later timer so backgrounded/resumed tabs never hit a synchronous
# ~750ms cold fetch while open.
_CACHE_STALE_TTL_S = 90.0
_PREWARM_IDLE_S = 900.0
_CACHE_MAX = 32
_SWR_ENABLED: Optional[bool] = None  # None = auto (enabled outside pytest)
CacheKey = Tuple[str, str, Tuple[Tuple[str, str], ...]]
_PROXY_CACHE: Dict[CacheKey, Tuple[float, Dict[str, Any]]] = {}
_CACHE_LAST_ACCESS: Dict[CacheKey, float] = {}
InflightTask = "asyncio.Task[tuple[Optional[Dict[str, Any]], Optional[str], str]]"
_LOOP_INFLIGHT: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[CacheKey, InflightTask]]" = weakref.WeakKeyDictionary()
_LOOP_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = weakref.WeakKeyDictionary()
_WARMED_LOOPS: "weakref.WeakSet[asyncio.AbstractEventLoop]" = weakref.WeakSet()

CANONICAL_DOMAINS = (
    ("aurora-cp", "Aurora CP & Postgres RDS"),
    ("worker-fleet", "Worker Fleet & Autoscaler"),
    ("hub-core", "Hub Core & Always-On"),
    ("kanban-lanes", "Kanban Lanes & Vetter"),
    ("llm-pool", "LLM Pool & Quota Runway"),
    ("mac-fleet", "Mac Fleet & Agy Sweeper"),
    ("e2e-ci", "E2E Canaries & CI"),
    ("telemetry-self", "Telemetry & Observability"),
)


def _bridge_base_url() -> str:
    raw = os.environ.get("HERMES_TELEMETRY_BRIDGE_URL", DEFAULT_BRIDGE_URL).strip()
    return (raw or DEFAULT_BRIDGE_URL).rstrip("/")


def _bridge_timeout() -> float:
    raw = os.environ.get("HERMES_TELEMETRY_BRIDGE_TIMEOUT_S", "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_TIMEOUT_S


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_window(window: Optional[str]) -> str:
    w = (window or "24h").strip().lower()
    return w if w in VALID_WINDOWS else "24h"


def _unreachable_incident(base_url: str, reason: str, now_iso: str) -> Dict[str, Any]:
    return {
        "id": "telemetry-bridge-unreachable",
        "severity": "critical",
        "lens": "crashes",
        "domain": "telemetry-self",
        "component": "TelemetryBridgeUnreachable",
        "host": "hermes-hub",
        "title": "TelemetryBridgeUnreachable",
        "detail": f"Cannot reach hermes-telemetry-bridge at {base_url}: {reason}",
        "since": now_iso,
        "repair_card_id": None,
        "source": "plugins/health/dashboard/plugin_api.py",
    }


def _fallback_domain(domain_id: str, name: str, base_url: str, reason: str) -> Dict[str, Any]:
    is_self = domain_id == "telemetry-self"
    return {
        "id": domain_id,
        "name": name,
        "status": "critical" if is_self else "unknown",
        "score": 0 if is_self else None,
        "unhealthy_checks": 1 if is_self else 0,
        "total_checks": 1 if is_self else 0,
        "headline": {
            "label": "Bridge Status" if is_self else "Telemetry",
            "value": "Unreachable" if is_self else "Offline",
            "delta": "bridge down",
        },
        "sparkline": {
            "label": "Bridge Reachability" if is_self else "Availability",
            "unit": "",
            "warn_threshold": None,
            "crit_threshold": None,
            "points": [],
            "timestamps": [],
        },
        "sub_chips": [
            {
                "label": "Bridge unreachable" if is_self else "No telemetry",
                "tone": "crit" if is_self else "neutral",
            }
        ],
        "checks": (
            [
                {
                    "name": "TelemetryBridgeUnreachable",
                    "status": "critical",
                    "value": "unreachable",
                    "threshold": "HTTP 200 < 1.5s",
                    "detail": f"GET {base_url}/v1/health/snapshot failed: {reason}",
                    "source": f"{base_url}/v1/health/snapshot",
                }
            ]
            if is_self
            else []
        ),
    }


def build_unreachable_snapshot(
    base_url: str,
    reason: str,
    window: str = "24h",
    domain: Optional[str] = None,
) -> Dict[str, Any]:
    now_iso = _now_iso()
    win = _normalize_window(window)
    incident = _unreachable_incident(base_url, reason, now_iso)
    domains = {
        did: _fallback_domain(did, label, base_url, reason)
        for did, label in CANONICAL_DOMAINS
        if not domain or did == domain
    }
    return {
        "schema_version": "hermes-health/v1",
        "status": "critical",
        "score": 0,
        "generated_at": now_iso,
        "cache_age_ms": 0,
        "window": win,
        "sources": {
            "telemetry_bridge": {
                "ok": False,
                "url": base_url,
                "error": reason,
            }
        },
        "uptime_strip": ["unknown"] * 23 + ["critical"],
        "lenses": {
            "crashes": {
                "status": "critical",
                "count": 1,
                "headline": "Telemetry bridge unreachable",
                "items": [f"TelemetryBridgeUnreachable ({base_url})"],
            },
            "stuck": {
                "status": "unknown",
                "count": 0,
                "headline": "Telemetry offline",
                "items": [],
            },
            "slow": {
                "status": "unknown",
                "count": 0,
                "headline": "Telemetry offline",
                "items": [],
            },
        },
        "incidents": [incident],
        "domains": domains,
    }


def build_unreachable_incidents(
    base_url: str,
    reason: str,
    lens: Optional[str] = None,
    severity: Optional[str] = None,
) -> Dict[str, Any]:
    now_iso = _now_iso()
    incident = _unreachable_incident(base_url, reason, now_iso)
    include = True
    if lens and lens.strip().lower() not in ("", "all", "crashes", "crash"):
        include = False
    if severity and severity.strip().lower() not in ("", "all", "critical", "crit"):
        include = False
    return {
        "schema_version": "hermes-health/v1",
        "status": "critical",
        "generated_at": now_iso,
        "sources": {
            "telemetry_bridge": {"ok": False, "url": base_url, "error": reason},
        },
        "incidents": [incident] if include else [],
    }


def build_unreachable_domain(
    domain_id: str,
    base_url: str,
    reason: str,
    window: str = "24h",
) -> Dict[str, Any]:
    now_iso = _now_iso()
    win = _normalize_window(window)
    name = dict(CANONICAL_DOMAINS).get(domain_id, domain_id)
    dom = _fallback_domain(domain_id, name, base_url, reason)
    if domain_id != "telemetry-self":
        dom["status"] = "critical"
        dom["checks"] = [
            {
                "name": "TelemetryBridgeUnreachable",
                "status": "critical",
                "value": "unreachable",
                "threshold": "HTTP 200 < 1.5s",
                "detail": f"Cannot reach hermes-telemetry-bridge at {base_url}: {reason}",
                "source": f"{base_url}/v1/health/domain/{domain_id}",
            }
        ]
        dom["unhealthy_checks"] = 1
        dom["total_checks"] = 1
    return {
        "schema_version": "hermes-health/v1",
        "status": "critical",
        "generated_at": now_iso,
        "window": win,
        "sources": {
            "telemetry_bridge": {"ok": False, "url": base_url, "error": reason},
        },
        "incidents": [_unreachable_incident(base_url, reason, now_iso)],
        "domain": dom,
    }


def _swr_enabled() -> bool:
    if _SWR_ENABLED is not None:
        return bool(_SWR_ENABLED)
    return not bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _get_loop_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _LOOP_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(max_keepalive_connections=8, max_connections=16),
        )
        _LOOP_CLIENTS[loop] = client
    return client


def _store_cache_entry(key: CacheKey, data: Dict[str, Any]) -> None:
    now = time.monotonic()
    _PROXY_CACHE[key] = (now, data)
    _CACHE_LAST_ACCESS.setdefault(key, now)
    while len(_PROXY_CACHE) > _CACHE_MAX:
        oldest = min(_PROXY_CACHE, key=lambda k: _PROXY_CACHE[k][0])
        _PROXY_CACHE.pop(oldest, None)
        _CACHE_LAST_ACCESS.pop(oldest, None)
    if len(_CACHE_LAST_ACCESS) > len(_PROXY_CACHE):
        for stale_key in [k for k in _CACHE_LAST_ACCESS if k not in _PROXY_CACHE]:
            _CACHE_LAST_ACCESS.pop(stale_key, None)


def _consume_task_exc(task: "asyncio.Task[Any]") -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except Exception:
        pass


async def _fetch_bridge_once(
    base_url: str,
    path: str,
    clean_params: Dict[str, Any],
    timeout: float,
) -> tuple[Optional[Dict[str, Any]], Optional[str], str]:
    url = f"{base_url}{path}"
    try:
        client = _get_loop_client()
        resp = await client.get(url, params=clean_params, timeout=timeout)
        if resp.status_code != 200:
            return None, f"HTTP {resp.status_code}", base_url
        data = resp.json()
        if not isinstance(data, dict):
            return None, "invalid JSON payload", base_url
        return data, None, base_url
    except httpx.TimeoutException:
        return None, f"timeout after {timeout:.1f}s", base_url
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return None, str(exc) or exc.__class__.__name__, base_url
    except ValueError as exc:
        return None, f"invalid JSON: {exc}", base_url


def _start_inflight_refresh(
    key: CacheKey,
    base_url: str,
    path: str,
    clean_params: Dict[str, Any],
    timeout: float,
) -> "asyncio.Task[tuple[Optional[Dict[str, Any]], Optional[str], str]]":
    loop = asyncio.get_running_loop()
    loop_inflight = _LOOP_INFLIGHT.get(loop)
    if loop_inflight is None:
        loop_inflight = {}
        _LOOP_INFLIGHT[loop] = loop_inflight
    existing = loop_inflight.get(key)
    if existing is not None and not existing.done():
        return existing

    async def _runner() -> tuple[Optional[Dict[str, Any]], Optional[str], str]:
        cur = asyncio.current_task()
        try:
            data, err, resolved_base = await _fetch_bridge_once(base_url, path, clean_params, timeout)
            if data is not None:
                _store_cache_entry(key, data)
            return data, err, resolved_base
        finally:
            if cur is not None and loop_inflight.get(key) is cur:
                loop_inflight.pop(key, None)

    task = asyncio.create_task(_runner())
    task.add_done_callback(_consume_task_exc)
    if not task.done():
        loop_inflight[key] = task
    return task


def _ensure_prewarm_loop() -> None:
    loop = asyncio.get_running_loop()
    if loop in _WARMED_LOOPS or loop.is_closed():
        return
    _WARMED_LOOPS.add(loop)
    loop_ref = weakref.ref(loop)

    def _tick() -> None:
        lp = loop_ref()
        if lp is None or lp.is_closed() or not _swr_enabled():
            if lp is not None:
                _WARMED_LOOPS.discard(lp)
            return
        now = time.monotonic()
        timeout = _bridge_timeout()
        has_active = False
        for key, (ts, _payload) in list(_PROXY_CACHE.items()):
            last_access = _CACHE_LAST_ACCESS.get(key)
            if last_access is None or (now - last_access) > _PREWARM_IDLE_S:
                continue
            has_active = True
            if (now - ts) >= (_CACHE_TTL_S * 0.8):
                base_url, path, param_pairs = key
                _start_inflight_refresh(key, base_url, path, dict(param_pairs), timeout)
        if has_active:
            lp.call_later(_CACHE_TTL_S, _tick)
        else:
            _WARMED_LOOPS.discard(lp)

    loop.call_later(_CACHE_TTL_S, _tick)


async def _proxy_get(path: str, params: Dict[str, Any]) -> tuple[Optional[Dict[str, Any]], Optional[str], str]:
    base_url = _bridge_base_url()
    timeout = _bridge_timeout()
    clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
    if not _swr_enabled():
        return await _fetch_bridge_once(base_url, path, clean_params, timeout)

    key: CacheKey = (
        base_url,
        path,
        tuple(sorted((str(k), str(v)) for k, v in clean_params.items())),
    )
    now = time.monotonic()
    hit = _PROXY_CACHE.get(key)
    if hit is not None:
        _CACHE_LAST_ACCESS[key] = now
        _ensure_prewarm_loop()
        age = now - hit[0]
        if age < _CACHE_TTL_S:
            return hit[1], None, base_url
        if age < _CACHE_STALE_TTL_S:
            _start_inflight_refresh(key, base_url, path, clean_params, timeout)
            return hit[1], None, base_url

    task = _start_inflight_refresh(key, base_url, path, clean_params, timeout)
    data, err, resolved_base = await asyncio.shield(task)
    if data is not None:
        _CACHE_LAST_ACCESS[key] = time.monotonic()
        _ensure_prewarm_loop()
    return data, err, resolved_base


@router.get("/ping")
async def ping() -> Dict[str, Any]:
    return {"ok": True, "api": 1}


@router.get("/snapshot")
async def snapshot(
    window: str = Query(default="24h"),
    compact: Optional[str] = Query(default=None),
    domain: Optional[str] = Query(default=None),
    include_sparklines: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    win = _normalize_window(window)
    params = {
        "window": win,
        "compact": compact,
        "domain": domain,
        "include_sparklines": include_sparklines,
    }
    data, err, base_url = await _proxy_get("/v1/health/snapshot", params)
    if data is not None:
        return data
    return build_unreachable_snapshot(base_url, err or "unreachable", window=win, domain=domain)


@router.get("/incidents")
async def incidents(
    lens: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    domain: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    params = {"lens": lens, "severity": severity, "domain": domain}
    data, err, base_url = await _proxy_get("/v1/health/incidents", params)
    if data is not None:
        return data
    return build_unreachable_incidents(base_url, err or "unreachable", lens=lens, severity=severity)


@router.get("/domain/{domain_id}")
async def domain_detail(
    domain_id: str,
    window: str = Query(default="24h"),
    include_sparklines: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    if not DOMAIN_ID_RE.match(domain_id):
        raise HTTPException(status_code=400, detail="invalid domain_id")
    win = _normalize_window(window)
    params = {"window": win, "include_sparklines": include_sparklines}
    data, err, base_url = await _proxy_get(f"/v1/health/domain/{domain_id}", params)
    if data is not None:
        return data
    return build_unreachable_domain(domain_id, base_url, err or "unreachable", window=win)
