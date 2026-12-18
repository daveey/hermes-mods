"""Tests for plugins/health/dashboard/plugin_api.py proxy and unreachable fallback."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import socket
import threading
import time
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

PLUGIN_API_PATH = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


def _load_api():
    spec = importlib.util.spec_from_file_location("health_plugin_api_test", PLUGIN_API_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _BridgeFixture:
    def __init__(self, handler_fn):
        self.requests = []
        self._handler_fn = handler_fn
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                parsed = urlparse(self.path)
                params = {k: v[0] if len(v) == 1 else v for k, v in parse_qs(parsed.query).items()}
                parent.requests.append((parsed.path, params))
                status, body = parent._handler_fn(parsed.path, params)
                raw = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format, *args):  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def make_client():
    api = _load_api()
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/health")
    return TestClient(app)


def test_ping(make_client):
    resp = make_client.get("/api/plugins/health/ping")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "api": 1}


def test_snapshot_proxies_query_params(make_client, monkeypatch):
    sample = {
        "schema_version": "hermes-health/v1",
        "status": "degraded",
        "score": 82,
        "window": "7d",
        "incidents": [],
        "domains": {},
    }
    bridge = _BridgeFixture(lambda path, params: (200, sample))
    try:
        monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", bridge.url)
        resp = make_client.get(
            "/api/plugins/health/snapshot",
            params={"window": "7d", "compact": "1", "domain": "aurora-cp", "include_sparklines": "0"},
        )
        assert resp.status_code == 200
        assert resp.json() == sample
        assert bridge.requests == [
            (
                "/v1/health/snapshot",
                {"window": "7d", "compact": "1", "domain": "aurora-cp", "include_sparklines": "0"},
            )
        ]
    finally:
        bridge.close()


def test_incidents_and_domain_proxy(make_client, monkeypatch):
    def handle(path, params):
        if path == "/v1/health/incidents":
            return 200, {"schema_version": "hermes-health/v1", "incidents": [{"id": "i1"}]}
        if path == "/v1/health/domain/worker-fleet":
            return 200, {"schema_version": "hermes-health/v1", "domain": {"id": "worker-fleet", "status": "healthy"}}
        return 404, {"error": "not found"}

    bridge = _BridgeFixture(handle)
    try:
        monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", bridge.url)
        inc = make_client.get("/api/plugins/health/incidents", params={"lens": "stuck", "severity": "critical"})
        assert inc.status_code == 200
        assert inc.json()["incidents"] == [{"id": "i1"}]

        dom = make_client.get("/api/plugins/health/domain/worker-fleet", params={"window": "1h"})
        assert dom.status_code == 200
        assert dom.json()["domain"]["id"] == "worker-fleet"

        assert bridge.requests == [
            ("/v1/health/incidents", {"lens": "stuck", "severity": "critical"}),
            ("/v1/health/domain/worker-fleet", {"window": "1h"}),
        ]
    finally:
        bridge.close()


def test_invalid_domain_id_rejected(make_client):
    resp = make_client.get("/api/plugins/health/domain/BAD$ID")
    assert resp.status_code == 400
    resp_nl = make_client.get("/api/plugins/health/domain/aurora-cp%0a")
    assert resp_nl.status_code == 400


def test_unreachable_bridge_returns_critical_fallback(make_client, monkeypatch):
    dead_url = f"http://127.0.0.1:{_unused_port()}"
    monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", dead_url)
    monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_TIMEOUT_S", "0.3")

    snap = make_client.get("/api/plugins/health/snapshot", params={"window": "1h"})
    assert snap.status_code == 200
    body = snap.json()
    assert body["schema_version"] == "hermes-health/v1"
    assert body["status"] == "critical"
    assert body["score"] == 0
    assert body["window"] == "1h"
    assert len(body["uptime_strip"]) == 24
    assert body["uptime_strip"][-1] == "critical"
    assert len(body["incidents"]) == 1
    assert body["incidents"][0]["component"] == "TelemetryBridgeUnreachable"
    assert body["incidents"][0]["severity"] == "critical"
    assert set(body["domains"].keys()) == {
        "aurora-cp",
        "worker-fleet",
        "hub-core",
        "kanban-lanes",
        "llm-pool",
        "mac-fleet",
        "e2e-ci",
        "telemetry-self",
    }
    assert body["domains"]["telemetry-self"]["status"] == "critical"

    inc = make_client.get("/api/plugins/health/incidents")
    assert inc.status_code == 200
    assert inc.json()["incidents"][0]["component"] == "TelemetryBridgeUnreachable"

    dom = make_client.get("/api/plugins/health/domain/aurora-cp", params={"window": "24h"})
    assert dom.status_code == 200
    assert dom.json()["status"] == "critical"
    assert dom.json()["domain"]["id"] == "aurora-cp"


def test_timeout_and_http_error_fallback(make_client, monkeypatch):
    def slow_or_err(path, params):
        if params.get("window") == "7d":
            time.sleep(0.35)
            return 200, {"status": "healthy"}
        return 503, {"error": "unavailable"}

    bridge = _BridgeFixture(slow_or_err)
    try:
        monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", bridge.url)
        monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_TIMEOUT_S", "0.1")

        r_timeout = make_client.get("/api/plugins/health/snapshot", params={"window": "7d"})
        assert r_timeout.status_code == 200
        assert r_timeout.json()["status"] == "critical"
        assert "timeout" in r_timeout.json()["incidents"][0]["detail"]

        r_503 = make_client.get("/api/plugins/health/snapshot", params={"window": "1h"})
        assert r_503.status_code == 200
        assert r_503.json()["status"] == "critical"
        assert "HTTP 503" in r_503.json()["incidents"][0]["detail"]
    finally:
        bridge.close()


def test_snapshot_swr_warm_stale_and_unreachable_expiry(monkeypatch):
    api = _load_api()
    assert api._CACHE_STALE_TTL_S >= 75.0, "must span 15s Desktop poll + 60s Chromium background timer coalescing"
    monkeypatch.setattr(api, "_SWR_ENABLED", True)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/health")

    seq = 0
    healthy = True

    def slow_bridge(path, params):
        nonlocal seq
        if not healthy:
            return 503, {"error": "down"}
        seq += 1
        cur = seq
        time.sleep(0.25)
        return 200, {
            "schema_version": "hermes-health/v1",
            "status": "healthy",
            "score": 100,
            "window": params.get("window", "24h"),
            "seq": cur,
            "incidents": [],
            "domains": {},
        }

    bridge = _BridgeFixture(slow_bridge)
    try:
        monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", bridge.url)
        with TestClient(app) as client:
            # 1. Cold miss populates cache
            r1 = client.get("/api/plugins/health/snapshot", params={"window": "24h"})
            assert r1.status_code == 200
            assert r1.json()["seq"] == 1
            assert len(bridge.requests) == 1

            # 2. Warm hit returns in <50ms with zero upstream requests
            t0 = time.monotonic()
            r2 = client.get("/api/plugins/health/snapshot", params={"window": "24h"})
            warm_dt = time.monotonic() - t0
            assert r2.status_code == 200
            assert r2.json()["seq"] == 1
            assert warm_dt < 0.050, f"warm hit took {warm_dt:.3f}s"
            assert len(bridge.requests) == 1

            # 3. Stale hit returns immediately (<50ms) and triggers background refresh
            assert len(api._PROXY_CACHE) == 1
            key = next(iter(api._PROXY_CACHE))
            ts, cached_payload = api._PROXY_CACHE[key]
            api._PROXY_CACHE[key] = (ts - (api._CACHE_TTL_S + 1.0), cached_payload)

            t0 = time.monotonic()
            r3 = client.get("/api/plugins/health/snapshot", params={"window": "24h"})
            stale_dt = time.monotonic() - t0
            assert r3.status_code == 200
            assert r3.json()["seq"] == 1
            assert stale_dt < 0.050, f"stale hit took {stale_dt:.3f}s"

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if api._PROXY_CACHE[key][1].get("seq") == 2:
                    break
                time.sleep(0.02)
            assert client.get("/api/plugins/health/snapshot", params={"window": "24h"}).json()["seq"] == 2

            # 4. Past _CACHE_STALE_TTL_S (<= 90s), unreachable bridge surfaces TelemetryBridgeUnreachable
            assert api._CACHE_STALE_TTL_S <= 90.0
            healthy = False
            ts2, cached_payload2 = api._PROXY_CACHE[key]
            api._PROXY_CACHE[key] = (ts2 - (api._CACHE_STALE_TTL_S + 1.0), cached_payload2)
            r4 = client.get("/api/plugins/health/snapshot", params={"window": "24h"})
            assert r4.status_code == 200
            assert r4.json()["status"] == "critical"
            assert r4.json()["incidents"][0]["component"] == "TelemetryBridgeUnreachable"
    finally:
        bridge.close()


def test_prewarm_refreshes_active_keys_stops_when_idle_and_collects_closed_loops(monkeypatch):
    import asyncio
    import gc
    import warnings

    api = _load_api()
    monkeypatch.setattr(api, "_SWR_ENABLED", True)
    monkeypatch.setattr(api, "_CACHE_TTL_S", 0.08)
    monkeypatch.setattr(api, "_PREWARM_IDLE_S", 0.22)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/health")

    counts = {"1h": 0, "24h": 0}

    def bridge_fn(path, params):
        win = params.get("window", "24h")
        if win not in counts:
            return 503, {"error": "bad"}
        counts[win] += 1
        return 200, {
            "schema_version": "hermes-health/v1",
            "status": "healthy",
            "score": 100,
            "window": win,
            "seq": counts[win],
            "incidents": [],
            "domains": {},
        }

    bridge = _BridgeFixture(bridge_fn)
    try:
        monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", bridge.url)

        async def exercise_prewarm():
            data1, err1, _ = await api._proxy_get("/v1/health/snapshot", {"window": "24h"})
            assert err1 is None and data1["seq"] == 1
            # Failed requests must never bloat _CACHE_LAST_ACCESS
            for i in range(10):
                await api._proxy_get("/v1/health/incidents", {"lens": f"bad-{i}", "window": "bad"})
            assert set(api._CACHE_LAST_ACCESS).issubset(set(api._PROXY_CACHE))

            # Prewarmer refreshes active key automatically without client requests
            await asyncio.sleep(0.20)
            key_24h = next(k for k in api._PROXY_CACHE if ("window", "24h") in k[2])
            assert api._PROXY_CACHE[key_24h][1]["seq"] >= 2

            # Once idle past _PREWARM_IDLE_S, prewarmer stops refreshing key_24h even if key_1h is active
            api._CACHE_LAST_ACCESS[key_24h] = time.monotonic() - 1.0
            seq_frozen = api._PROXY_CACHE[key_24h][1]["seq"]
            await api._proxy_get("/v1/health/snapshot", {"window": "1h"})
            await asyncio.sleep(0.18)
            assert api._PROXY_CACHE[key_24h][1]["seq"] == seq_frozen

            # Once all keys are idle, loop unregisters itself from _WARMED_LOOPS
            for k in list(api._CACHE_LAST_ACCESS):
                api._CACHE_LAST_ACCESS[k] = time.monotonic() - 1.0
            await asyncio.sleep(0.12)
            assert len(api._WARMED_LOOPS) == 0

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            asyncio.run(exercise_prewarm())

            def run_ephemeral_clients():
                for _ in range(3):
                    with TestClient(app) as client:
                        assert client.get("/api/plugins/health/snapshot", params={"window": "24h"}).status_code == 200
                loop = asyncio.new_event_loop()
                loop.run_until_complete(api._proxy_get("/v1/health/snapshot", {"window": "24h"}))
                loop.close()

            run_ephemeral_clients()
            gc.collect()
            gc.collect()

        pending_warnings = [w for w in caught if "Task was destroyed" in str(w.message) or "never retrieved" in str(w.message)]
        assert pending_warnings == []
        assert len(api._WARMED_LOOPS) == 0
        assert len(api._LOOP_CLIENTS) == 0
        assert len(api._LOOP_INFLIGHT) == 0
    finally:
        bridge.close()


def test_swr_invalid_url_and_sequential_loops_do_not_poison_inflight(monkeypatch):
    api = _load_api()
    monkeypatch.setattr(api, "_SWR_ENABLED", True)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/health")

    # Malformed URL (httpx.InvalidURL) must return 200 fallback, never 500 or NameError
    monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", "http://[::1")
    with TestClient(app) as client_bad:
        r_bad = client_bad.get("/api/plugins/health/snapshot")
        assert r_bad.status_code == 200
        assert r_bad.json()["status"] == "critical"

    # Separate TestClient instances (distinct event loops) must not collide on _LOOP_INFLIGHT
    bridge = _BridgeFixture(lambda path, params: (200, {"schema_version": "hermes-health/v1", "status": "healthy", "score": 100}))
    try:
        monkeypatch.setenv("HERMES_TELEMETRY_BRIDGE_URL", bridge.url)
        with TestClient(app) as c1:
            assert c1.get("/api/plugins/health/snapshot", params={"window": "1h"}).json()["score"] == 100
        key = next(k for k in api._PROXY_CACHE if k[0] == bridge.url)
        ts, payload = api._PROXY_CACHE[key]
        api._PROXY_CACHE[key] = (ts - (api._CACHE_TTL_S + 1.0), payload)
        with TestClient(app) as c2:
            assert c2.get("/api/plugins/health/snapshot", params={"window": "1h"}).json()["score"] == 100
    finally:
        bridge.close()
