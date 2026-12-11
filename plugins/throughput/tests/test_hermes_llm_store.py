"""Tests for pure hermes-llm Store read support, dense coverage, gateway normalization, and pacing controls."""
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
    """Realistic sparse-ledger mock: stores only minutes with >0 tokens, just like hermes-llm."""

    def __init__(self):
        self.requests: list[tuple[str, str, dict | None, str]] = []
        self.pacing_calls: list[dict] = []
        self.pacing_state: dict = {"mode": "auto_budget", "manual_tok_per_min": 0}
        self.redirect_to: str | None = None
        self.ledger: dict[tuple[str, str, int], float] = {
            ("hermes-hub", "tokens_io", END - 60): 50_000.0,
            ("hermes-hub", "tokens_cache", END - 60): 200_000.0,
            ("hermes-worker-a2.tail1234.ts.net", "tokens_io", END - 60): 250_000.0,
            ("hermes-worker-a2.tail1234.ts.net", "tokens_cache", END - 60): 3_000_000.0,
        }
        self.model_ledger: dict[str, dict[str, dict[int, float]]] = {
            "tokens_io": {"claude-opus-5-5": {END - 60: 300_000.0}},
            "tokens_cache": {"claude-opus-5-5": {END - 60: 3_200_000.0}},
        }

    def handle(self, method: str, full_path: str, body: dict | None, auth: str) -> tuple[int, dict, dict[str, str]]:
        self.requests.append((method, full_path, body, auth))
        if self.redirect_to:
            return 302, {"redirect": True}, {"Location": self.redirect_to}
        parsed = urllib.parse.urlsplit(full_path)
        path = parsed.path
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if method == "GET" and path == "/healthz":
            return 200, {"ok": True, "postgres_connected": True, "total_accounts": 4, "active_accounts": 4}, {}
        if method == "GET" and path == "/v1/router/status":
            return 200, {"ok": True, "service": "hermes-llm", "providers": {}, "pacing": dict(self.pacing_state),
                         "summary": {"rates": {"io_tok_per_min_1m": 6_000.0}}}, {}
        if method == "GET" and path == "/admin/v1/accounts":
            return 200, {"accounts": []}, {}
        if method == "GET" and path == "/admin/v1/pacing":
            return 200, dict(self.pacing_state), {}
        if method == "GET" and path == "/v1/stats/throughput-store/reporters":
            cutoff = int(qs.get("cutoff", "0"))
            reps = sorted({(g, m) for (g, m, minute), v in self.ledger.items() if minute >= cutoff and v > 0})
            return 200, {"reporters": [list(r) for r in reps]}, {}
        if method == "GET" and path == "/v1/stats/throughput-store/bucketed-sampled":
            since, until, bucket_s = int(qs["since"]), int(qs["until"]), int(qs["bucket_s"])
            buckets: dict[tuple[str, str, int], tuple[float, set[int]]] = {}
            for (g, m, minute), val in self.ledger.items():
                if since <= minute < until and val > 0:
                    b = (minute - since) // bucket_s
                    tot, mins = buckets.get((g, m, b), (0.0, set()))
                    mins.add(minute)
                    buckets[(g, m, b)] = (tot + val, mins)
            rows = [[g, m, b, tot, len(mins)] for (g, m, b), (tot, mins) in sorted(buckets.items())]
            return 200, {"rows": rows}, {}
        if method == "GET" and path == "/v1/stats/throughput-store/model-minutes":
            since, until = int(qs["since"]), int(qs["until"])
            kinds: dict[str, dict[str, dict[str, float]]] = {"tokens_io": {}, "tokens_cache": {}}
            for kind, models in self.model_ledger.items():
                for model, per_min in models.items():
                    filt = {str(m): v for m, v in per_min.items() if since <= m < until and v > 0}
                    if filt:
                        kinds[kind][model] = filt
            return 200, {"kinds": kinds}, {}
        if method == "PUT" and path == "/admin/v1/pacing":
            self.pacing_calls.append(body or {})
            now = time.time()
            nxt = {"mode": (body or {}).get("mode", "auto_budget"), **(body or {}),
                   "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))}
            if nxt["mode"] == "burst":
                dur = float((body or {}).get("burst_duration_sec") or 3600.0)
                nxt["burst_until"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + dur))
            self.pacing_state = nxt
            return 200, dict(nxt), {}
        return 404, {"error": "not found"}, {}


@pytest.fixture
def mock_hermes_llm():
    mock = _MockHermesLLM()

    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
            auth = self.headers.get("Authorization", "")
            status, payload, extra_headers = mock.handle(method, self.path, body, auth)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for hk, hv in extra_headers.items():
                self.send_header(hk, hv)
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
        store_mod._clear_llm_caches(url)
        yield url, mock
    finally:
        store_mod._clear_llm_caches(url)
        server.shutdown()
        server.server_close()


def test_store_reads_hermes_llm_with_v1_suffix_and_without_aurora(tmp_path, monkeypatch, mock_hermes_llm):
    url, mock = mock_hermes_llm
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_LLM_URL", f"{url}/v1")  # trailing /v1 must normalize cleanly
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
    assert p["recent"]["tokens_io"]["hub"][-1] == 50_000.0
    assert p["series"]["sess_in"]["hub"] is None and p["series"]["sess_out"]["hub"] is None


def test_worker_pool_generic_hosts_map_to_unattributed_over_http(tmp_path, monkeypatch, mock_hermes_llm):
    """Generic pool tokens ('worker-pool', 'worker', 'unknown', '') and unlisted hosts roll into
    'unattributed' so 100% of hermes-llm tokens appear in `by='gateway'` and match `by='model'`."""
    url, mock = mock_hermes_llm
    mock.ledger = {
        ("hermes-hub", "tokens_io", END - 60): 40_000.0,
        ("worker-pool", "tokens_io", END - 60): 90_000.0,
        ("worker", "tokens_io", END - 60): 35_000.0,
        ("unknown", "tokens_io", END - 60): 15_000.0,
        ("rogue-runner", "tokens_io", END - 60): 20_000.0,
    }
    mock.model_ledger = {
        "tokens_io": {"gpt-5.4": {END - 60: 200_000.0}},
        "tokens_cache": {},
    }
    store_mod._clear_llm_caches(url)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_LLM_URL", url)
    for key in ("HERMES_AURORA_CP_TOKEN", "HERMES_CP_API_TOKEN", "HERMES_CONTROL_PLANE_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    st = store_mod.Store(tmp_path / "cache" / "throughput" / "series.sqlite")
    by_gw = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="gateway")
    by_mod = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="model")

    assert by_gw["recent"]["tokens_io"]["hub"][-1] == pytest.approx(40_000.0)
    assert by_gw["recent"]["tokens_io"]["unattributed"][-1] == pytest.approx(160_000.0)
    assert (
        by_gw["recent"]["tokens_io"]["hub"][-1] + by_gw["recent"]["tokens_io"]["unattributed"][-1]
        == pytest.approx(by_mod["recent"]["tokens_io"]["gpt-5.4"][-1])
    )


def test_gateway_hostname_aliases_accumulate_and_sparse_minutes_are_densified(
    tmp_path, monkeypatch, mock_hermes_llm
):
    url, mock = mock_hermes_llm
    active_min = END - 15 * 60
    mock.ledger = {
        ("hermes-hub", "tokens_io", active_min): 25_000.0,
        ("hub", "tokens_io", active_min): 20_000.0,
        ("hub:gw:hermes-hub.tailnet.ts.net", "tokens_io", active_min): 15_000.0,
        ("hermes-worker-a2", "tokens_io", active_min): 60_000.0,
    }
    mock.model_ledger = {
        "tokens_io": {"claude-sonnet-5-5": {active_min: 120_000.0}},
        "tokens_cache": {},
    }
    store_mod._clear_llm_caches(url)

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_LLM_URL", url)
    for key in ("HERMES_AURORA_CP_TOKEN", "HERMES_CP_API_TOKEN", "HERMES_CONTROL_PLANE_TOKEN"):
        monkeypatch.delenv(key, raising=False)

    st = store_mod.Store(tmp_path / "cache" / "throughput" / "series.sqlite")
    p = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="gateway")

    recent_hub = p["recent"]["tokens_io"]["hub"]
    assert len(recent_hub) == 15
    assert recent_hub[0] == pytest.approx(60_000.0)
    assert recent_hub[1:] == [0.0] * 14
    sampled_recent = [v for v in recent_hub if v is not None]
    assert len(sampled_recent) == 15
    assert sum(sampled_recent) / len(sampled_recent) == pytest.approx(4_000.0)

    series_1h = p["series"]["tokens_io"]["worker-a2"]
    sampled_1h = p["sampled"]["tokens_io"]["worker-a2"]
    assert series_1h[:45] == [None] * 45
    assert sampled_1h[:45] == [0] * 45
    assert series_1h[45] == pytest.approx(60_000.0)
    assert series_1h[46:] == [0.0] * 14
    assert sampled_1h[45:] == [1] * 15

    pm = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="model")
    m_recent = pm["recent"]["tokens_io"]["claude-sonnet-5-5"]
    assert m_recent[0] == pytest.approx(120_000.0)
    assert m_recent[1:] == [0.0] * 14
    assert pm["series"]["tokens_io"]["claude-sonnet-5-5"][:45] == [None] * 45


def test_graceful_empty_on_redirect_or_offline_and_url_security(tmp_path, monkeypatch, sqlite_stores, mock_hermes_llm):
    url, mock = mock_hermes_llm

    assert store_mod._normalize_hermes_llm_url("http://127.0.0.1:8765/v1/") == "http://127.0.0.1:8765"
    for bad in ("ftp://127.0.0.1:8765", "http://user:pass@127.0.0.1:8765", "http://127.0.0.1:8765?x=1", "http://127.0.0.1:8765#frag"):
        with pytest.raises(ValueError):
            store_mod._normalize_hermes_llm_url(bad)

    st = store_mod.Store(tmp_path / "s.sqlite")
    monkeypatch.setenv("HERMES_LLM_URL", url)
    p = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="gateway")
    assert p["series"]["sess_in"]["hub"] is None
    assert p["series"]["tokens_io"]["worker-a2"][-1] == 250_000.0

    # Redirects are refused (never followed with Bearer token) and degrade cleanly to empty series.
    mock.redirect_to = f"{url}/healthz"
    p_redir = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="gateway")
    assert p_redir["series"]["tokens_io"]["hub"] is None
    mock.redirect_to = None

    monkeypatch.setenv("HERMES_LLM_URL", "http://127.0.0.1:1")
    p_offline = SE.build(st, {}, ["hub", "worker-a2"], "hub", "1h", now=NOW, by="gateway")
    assert p_offline["series"]["tokens_io"]["hub"] is None


def test_store_offline_without_aurora_returns_empty_not_exception(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_LLM_URL", "http://127.0.0.1:1")
    for key in ("HERMES_AURORA_CP_TOKEN", "HERMES_CP_API_TOKEN", "HERMES_CONTROL_PLANE_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    st = store_mod.Store(tmp_path / "cache" / "throughput" / "series.sqlite")
    assert st.reporters(END) == set()
    assert st.bucketed_sampled(END - 3600, END, 60) == ({}, {})
    assert st.model_minutes(END - 3600, END) == {"tokens_io": {}, "tokens_cache": {}}


def test_operator_throttle_mutations_mirror_without_compounding(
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
    pkg_store = importlib.import_module(api.pkg().__name__ + ".store")
    monkeypatch.setattr(pkg_store, "reference_rate_per_s", lambda *_a, **_kw: 1000.0)
    api._services()

    app = FastAPI()
    app.include_router(api.router, prefix="/p")
    client = TestClient(app)

    # Moving slider to 50% twice must NOT compound (both send 30_000 tok/min, never 15_000).
    assert client.put("/p/v1/throttle", json={"percent": 50}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "manual_cap", "manual_tok_per_min": 30_000}
    assert client.put("/p/v1/throttle", json={"percent": 50}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "manual_cap", "manual_tok_per_min": 30_000}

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

    assert client.put("/p/v1/throttle/burst", json={"factor": 2.5, "hours": 2}).status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "burst", "burst_multiplier": 2.5, "burst_duration_sec": 7200.0}

    assert client.delete("/p/v1/throttle/burst").status_code == 200
    assert mock.pacing_calls[-1] == {"mode": "auto_budget"}

    # Best-effort: offline hermes-llm never fails PUT /v1/throttle.
    monkeypatch.setenv("HERMES_LLM_URL", "http://127.0.0.1:1")
    assert client.put("/p/v1/throttle", json={"percent": 25}).status_code == 200
