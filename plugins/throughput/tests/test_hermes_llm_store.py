"""Tests for Store hermes-llm read support and plugin_api operator pacing mirroring."""
from __future__ import annotations

import importlib.util
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from throughput_under_test import series as SE
from throughput_under_test import store as store_mod

NOW = 1_800_000_030
END = NOW // 60 * 60
API_PATH = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


class _MockHermesLLM:
    def __init__(self):
        self.requests: list[tuple[str, str, dict | None, str]] = []
        self.pacing_calls: list[dict] = []
        self.reporters = [
            ["hub", "tokens_io"],
            ["hub", "tokens_cache"],
            ["worker-a2", "tokens_io"],
            ["worker-a2", "tokens_cache"],
        ]
        self.rows: list[list] = []
        self.kinds: dict = {
            "tokens_io": {
                "claude-opus-5-5": {str(END - 60): 40_000.0},
                "unreported": {str(END - 60): 0.0},
            },
            "tokens_cache": {
                "claude-opus-5-5": {str(END - 60): 300_000.0},
                "unreported": {str(END - 60): 0.0},
            },
        }

    def handle(self, method: str, full_path: str, body: dict | None, auth: str) -> tuple[int, dict]:
        self.requests.append((method, full_path, body, auth))
        parsed = urllib.parse.urlsplit(full_path)
        path = parsed.path
        if method == "GET" and path == "/healthz":
            return 200, {"ok": True, "postgres_connected": True, "total_accounts": 4, "active_accounts": 4}
        if method == "GET" and path == "/v1/stats/throughput-store/reporters":
            return 200, {"reporters": self.reporters}
        if method == "GET" and path == "/v1/stats/throughput-store/bucketed-sampled":
            qs = {k: int(v[0]) for k, v in urllib.parse.parse_qs(parsed.query).items()}
            n = (qs["until"] - qs["since"]) // qs["bucket_s"]
            rows = self.rows if self.rows else [
                ["hub", "tokens_io", n - 1, 50_000.0, 1],
                ["hub", "tokens_cache", n - 1, 200_000.0, 1],
                ["worker-a2", "tokens_io", n - 1, 250_000.0, 1],
                ["worker-a2", "tokens_cache", n - 1, 3_000_000.0, 1],
            ]
            return 200, {"rows": rows}
        if method == "GET" and path == "/v1/stats/throughput-store/model-minutes":
            return 200, {"kinds": self.kinds}
        if method == "PUT" and path == "/admin/v1/pacing":
            self.pacing_calls.append(body or {})
            return 200, {"mode": (body or {}).get("mode", "auto_budget"), **(body or {})}
        return 404, {"error": "not found"}


@pytest.fixture
def mock_hermes_llm():
    mock = _MockHermesLLM()

    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
            auth = self.headers.get("Authorization", "")
            status, payload = mock.handle(method, self.path, body, auth)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._dispatch("GET")

        def do_PUT(self):
            self._dispatch("PUT")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url, mock
    finally:
        server.shutdown()
        server.server_close()


def test_store_reads_hermes_llm_without_aurora_configured(tmp_path, monkeypatch, mock_hermes_llm):
    url, mock = mock_hermes_llm
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_LLM_URL", url)
    monkeypatch.setenv("HERMES_LLM_TOKEN", "hlm_test_tok")
    for key in ("HERMES_AURORA_CP_TOKEN", "HERMES_CP_API_TOKEN", "HERMES_CONTROL_PLANE_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    st = store_mod.Store(tmp_path / "cache" / "throughput" / "series.sqlite")
    assert st._aurora is None
    reps = st.reporters(END)
    assert ("worker-a2", "tokens_io") in reps
    assert ("hub", "tokens_cache") in reps
    assert all(r[3] == "Bearer hlm_test_tok" for r in mock.requests)

    p = SE.build(st, {}, ["hub", "worker-a2"], "hub", "6h", now=NOW, by="gateway")
    gw_set = set(p["gateways"])
    for container in (p["series"], p["recent"], p["sampled"]):
        for metric in ("tokens_io", "tokens_cache"):
            assert set(container[metric]).issubset(gw_set)
    assert p["recent"]["tokens_io"]["worker-a2"][-1] == 250_000.0

    pm = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="model")
    assert "claude-opus-5-5" in pm["models"]
    assert pm["series"]["tokens_io"]["claude-opus-5-5"][-1] == 40_000.0


def test_store_merges_cp_sessions_with_hermes_llm_tokens_and_honors_opt_out(
    tmp_path, monkeypatch, sqlite_stores, mock_hermes_llm
):
    url, _mock = mock_hermes_llm
    st = store_mod.Store(tmp_path / "s.sqlite")
    st.put("hub", "sess_in", [(END - 60, 4.0)])
    st.put("hub", "sess_out", [(END - 60, 2.0)])
    st.put("hub", "tokens_io", [(END - 60, 999.0)])  # overridden by hermes-llm when enabled

    monkeypatch.setenv("HERMES_LLM_URL", url)
    reps = st.reporters(END)
    assert ("hub", "sess_in") in reps and ("worker-a2", "tokens_io") in reps

    p = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="gateway")
    assert p["series"]["sess_in"]["hub"][-1] == 4.0
    assert p["series"]["sess_out"]["hub"][-1] == 2.0
    assert p["series"]["tokens_io"]["worker-a2"][-1] == 250_000.0
    assert p["series"]["tokens_io"]["hub"][-1] == 50_000.0

    monkeypatch.setenv("HERMES_THROUGHPUT_USE_HERMES_LLM", "0")
    p_cp = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="gateway")
    assert p_cp["series"]["tokens_io"]["hub"][-1] == 999.0
    assert p_cp["series"]["tokens_io"]["worker-a2"] is None


def test_operator_throttle_mutations_mirror_to_hermes_llm_pacing(
    tmp_path, monkeypatch, local_api_stores, mock_hermes_llm
):
    pytest.importorskip("fastapi")
    import importlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    url, mock = mock_hermes_llm
    spec = importlib.util.spec_from_file_location("throughput_api_hermes_llm", API_PATH)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    local_api_stores(api.pkg())

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_LLM_URL", url)
    monkeypatch.setattr(api, "_registry", lambda: {"me": "hub", "machines": {"hub": {}}})
    monkeypatch.setattr(api, "_known_machines", lambda: None)
    api._services()

    throttle = importlib.import_module(api.pkg().__name__ + ".throttle")
    throttle._reference_cache.clear()
    now = time.time()
    end = int(now // 60 * 60)
    api._state["store"].put("hub", "tokens_io", [(end - 60, 60_000.0)])

    app = FastAPI()
    app.include_router(api.router, prefix="/p")
    client = TestClient(app)

    assert client.put("/p/v1/throttle", json={"percent": 100}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "pause_background"}

    assert client.put("/p/v1/throttle", json={"percent": 0}).status_code == 200
    assert mock.pacing_calls[-1]["mode"] == "auto_budget"

    assert client.put("/p/v1/throttle", json={"cap_per_min": 120_000}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "manual_cap", "manual_tok_per_min": 120_000}

    assert client.put("/p/v1/throttle/pacing", json={"on": False}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "unlimited"}

    assert client.put("/p/v1/throttle/pacing", json={"on": True}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "auto_budget"}

    # Write a fresh auto-budget level so burst is admitted, then verify burst + clear_burst mirroring.
    level_file = api._state["root"] / "cache" / "throughput" / "throttle.json"
    level_file.parent.mkdir(parents=True, exist_ok=True)
    level_file.write_text(json.dumps({
        "mode": "auto", "percent": 0, "cap_per_s": 1000.0, "pool_caps": {"anthropic": 500.0},
        "budget_at": time.time(), "set_at": time.time(),
    }))
    assert client.put("/p/v1/throttle/burst", json={"factor": 2.5, "hours": 2}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "burst", "burst_multiplier": 2.5, "burst_duration_sec": 7200.0}

    assert client.delete("/p/v1/throttle/burst").status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "auto_budget"}

    # Best-effort: offline hermes-llm never fails PUT /v1/throttle.
    monkeypatch.setenv("HERMES_LLM_URL", "http://127.0.0.1:1")
    assert client.put("/p/v1/throttle", json={"percent": 25}).status_code == 200
