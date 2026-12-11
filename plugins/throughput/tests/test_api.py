"""plugin_api: route shape, single flight and the 15 s cache (FastAPI only; skipped where it isn't installed)."""
import importlib.util
import threading
import time
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
API = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


@pytest.fixture
def api(local_api_stores):
    spec = importlib.util.spec_from_file_location("throughput_api_under_test", API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    local_api_stores(mod.pkg())
    return mod


def test_known_machines_union_board_registry_and_aurora_workers_without_probes(api, monkeypatch):
    import sys
    from types import SimpleNamespace
    calls = []

    def workers():
        calls.append(1)
        return [{'worker_id': 'worker-a3', 'host_type': 'ec2-asg', 'capabilities': []},
                {'worker_id': 'f340-probe', 'host_type': 'probe'},
                {'worker_id': 'synthetic', 'capabilities': ['probe:smoke']},
                {'worker_id': 'canary-probe', 'capabilities': []}]
    fake = SimpleNamespace(is_primary=lambda: True, is_enabled=lambda: True,
                           AuroraKanbanClient=lambda: SimpleNamespace(list_workers=workers))
    try:
        import hermes_cli
    except ImportError:
        hermes_cli = SimpleNamespace()
        monkeypatch.setitem(sys.modules, 'hermes_cli', hermes_cli)
    monkeypatch.setattr(hermes_cli, 'aurora_kanban', fake, raising=False)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_kanban', fake)
    monkeypatch.setattr(api, 'pkg', lambda: SimpleNamespace(__name__='throughput_under_test'))
    reg = {'me': 'hub', 'machines': {'hub': {}, 'mini': {}, 'review-probe-wake': {}}}
    monkeypatch.setattr(api, '_registry', lambda: reg)
    monkeypatch.setattr(api, '_workers_cache', None)
    assert api._known_machines() == {'hub', 'mini', 'worker-a3'}
    assert api._known_machines() == {'hub', 'mini', 'worker-a3'} and len(calls) == 1  # cached 30 s
    # Aurora down: the Board registry still names the gateways.
    def down():
        raise OSError('unavailable')
    fake.AuroraKanbanClient = down
    monkeypatch.setattr(api, '_workers_cache', None)
    assert api._known_machines() == {'hub', 'mini'}
    # Both down: unknown, so nothing is hidden for lack of a registry.
    monkeypatch.setattr(api, '_registry', lambda: None)
    monkeypatch.setattr(api, '_workers_cache', None)
    assert api._known_machines() is None
    assert api._series_machines({'machines': {'x': {}}}) == ['x']


def test_api_lifespan_owns_advisory_refresh(api):
    import importlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    advisory = importlib.import_module(api.pkg().__name__ + ".advisory")
    advisory.stop()
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app):
        assert not advisory._stopped
    assert advisory._stopped and not advisory._owners


def test_single_flight_and_cache(api, monkeypatch):
    calls = []

    def slow(range_key):
        calls.append(range_key)
        time.sleep(0.2)
        return {"range": range_key, "n": len(calls)}

    monkeypatch.setattr(api, "build", slow)
    out = []
    threads = [threading.Thread(target=lambda: out.append(api.cached("6h"))) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["6h"] and all(o["n"] == 1 for o in out)
    api.cached("1h")
    assert calls == ["6h", "1h"]  # ranges are cached separately
    api._cache["6h"] = (time.monotonic() - 16, {"stale": True})
    assert api.cached("6h")["n"] == 3  # older than 15 s: rebuilt


def test_route_rejects_unknown_range(api, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setattr(api, "build", lambda r: {"range": r})
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/throughput")
    c = TestClient(app)
    assert c.get("/api/plugins/throughput/v1/series?range=24h").json() == {"range": "24h"}
    assert c.get("/api/plugins/throughput/v1/series?range=2d").status_code == 400
    assert c.get("/api/plugins/throughput/ping").json()["ok"] is True


def test_cache_is_keyed_by_range_and_by(api, monkeypatch):
    calls = []

    def build(range_key, by="gateway"):
        calls.append((range_key, by))
        return {"range": range_key, "by": by}

    monkeypatch.setattr(api, "build", build)
    assert api.cached("6h")["by"] == "gateway" and api.cached("6h", "gateway") == api.cached("6h")
    assert api.cached("6h", "model")["by"] == "model" and api.cached("6h", "model")["by"] == "model"
    assert api.cached("1h", "model")["range"] == "1h"
    assert calls == [("6h", "gateway"), ("6h", "model"), ("1h", "model")]  # one build per (range, by) within 15 s
    api._cache["6h|model"] = (time.monotonic() - 16, {"stale": True})
    assert api.cached("6h", "model") == {"range": "6h", "by": "model"} and calls[-1] == ("6h", "model")


def test_route_by_param_validation(api, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setattr(api, "build", lambda r, by="gateway": {"range": r, "by": by})
    app = FastAPI()
    app.include_router(api.router, prefix="/api/plugins/throughput")
    c = TestClient(app)
    base = "/api/plugins/throughput/v1/series"
    assert c.get(base + "?range=1h").json() == {"range": "1h", "by": "gateway"}
    assert c.get(base + "?range=1h&by=gateway").json() == {"range": "1h", "by": "gateway"}
    assert c.get(base + "?range=1h&by=model").json() == {"range": "1h", "by": "model"}
    for bad in ("user", "", "Model", "model,gateway"):
        assert c.get(base + f"?range=1h&by={bad}").status_code == 400
    assert c.get(base + "?range=2d&by=model").status_code == 400




@pytest.mark.parametrize("available", [True, False])
def test_efficiency_fields_on_real_value_and_series_routes(api, tmp_path, monkeypatch, available):
    import importlib
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(api, "_registry", lambda: {"me": "hub", "machines": {"hub": {}}})
    monkeypatch.setattr(api, "_known_machines", lambda: None)
    monkeypatch.setattr(api, "_concurrency_guidance", lambda **kw: None)
    api._services()
    scorer = importlib.import_module(api.pkg().__name__ + ".value_scorer")
    monkeypatch.setattr(scorer, "start", lambda *a, **kw: False)
    monkeypatch.setattr(api._state["cards"], "events", lambda: {"created": [], "done": []})
    vs = api._state["value_store"]
    spans = []
    def ledger(span, **kw):
        spans.append(span)
        if not available:
            return None
        return dict(cards_by_id={}, totals=dict(waste_token_share_pct=25, merged_prs_per_mtok=2),
                    by_lane=[dict(lane="hermes", total_tokens=500000, waste_token_share_pct=25, merged_pr_count=1)],
                    top_sinks=[dict(card_id="t_sink", lane="hermes", total_tokens=500000)])
    monkeypatch.setattr(vs, "efficiency_ledger", ledger)
    app = FastAPI()
    app.include_router(api.router, prefix="/p")
    client = TestClient(app)
    for route in ("value", "series"):
        response = client.get(f"/p/v1/{route}?range=24h")
        assert response.status_code == 200, response.text
        body = response.json()
        summary = body["summary" if route == "value" else "product_summary"]
        for obj in (body, summary):
            assert obj["waste_token_share_pct"] == (25 if available else None)
            assert obj["merged_prs_per_mtok"] == (2 if available else None)
            assert bool(obj["by_lane"]) is available
            assert bool(obj["top_token_sinks"]) is available
        if route == "series":
            assert body["value_summary"]["waste_token_share_pct"] == (25 if available else None)
    assert spans == [86400, 3600, 86400]






def test_throttle_routes_do_not_wait_for_stalled_cp_reader(api, tmp_path, monkeypatch):
    import concurrent.futures
    import importlib
    import sys
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_HUB_STATE", str(tmp_path / "hub"))
    monkeypatch.setattr(api, "_registry", lambda: {"me": "worker-1"})
    api._services()
    advisory = importlib.import_module(api.pkg().__name__ + ".advisory")
    entered, processes = threading.Event(), []
    real = advisory.subprocess.Popen
    def spawn(*args, **kwargs):
        # Substitute a stalled remote reader process, not a retired DB lock.
        process = real([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
        processes.append(process)
        entered.set()
        return process
    monkeypatch.setattr(advisory.subprocess, "Popen", spawn)
    app = FastAPI()
    app.include_router(api.router, prefix="/p")
    try:
        with TestClient(app) as client, concurrent.futures.ThreadPoolExecutor(2) as pool:
            assert client.get("/p/v1/throttle").json()["slots"] is None
            # setup, not the property: the slots reader process has started (a contended runner took over 1 s
            # to spawn it). The routes' own no-wait bound is the timed block below.
            assert entered.wait(15)
            started = time.monotonic()
            get = pool.submit(client.get, "/p/v1/throttle")
            put = pool.submit(client.put, "/p/v1/throttle", json={"percent": 42})
            assert get.result(timeout=0.8).json()["slots"] is None
            result = put.result(timeout=0.8).json()
            assert result["percent"] == 42 and result["slots"] is None
            assert time.monotonic() - started < 1
            assert len(processes) == 1 and processes[0].poll() is None
            assert client.get("/p/v1/throttle").json()["percent"] == 42
        assert processes[0].poll() is not None  # shutdown reaped the stalled CP reader
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


def _isolated(api, tmp_path, monkeypatch):
    import importlib
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(api, "_registry", lambda: {"me": "hub", "machines": {"hub": {}}})
    monkeypatch.setattr(api, "_known_machines", lambda: None)
    api._PACING_SHADOW.clear()
    api._THROTTLE_CACHE.clear()
    api._history_cache.clear()
    api._services()
    assert str(tmp_path) in str(api._state["store"].path), api._state["store"].path
    store_mod = importlib.import_module(api.pkg().__name__ + ".store")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(api.router, prefix="/p")
    return TestClient(app), store_mod, api._state["root"]


def test_throttle_routes_end_to_end(api, tmp_path, monkeypatch):
    """GET/PUT /v1/throttle on an isolated root backed by hermes-llm pacing, accounts, and stored peak."""
    import json
    c, store_mod, _root = _isolated(api, tmp_path, monkeypatch)
    fixture = store_mod._fixture_llm
    store = api._state["store"]
    now = time.time()
    end = int(now // 60 * 60)
    bucket = (end - 6 * 3600) // 900 * 900
    store.put("hub", "tokens_io", [(bucket, 900_000.0), (end - 60, 48_000.0)])  # peak 1000/s
    fixture.rate_tok_per_min = 48_000.0  # 800 tok/s
    fixture.accounts = [{
        "id": "codex-1", "provider": "openai-codex", "status": "active",
        "tok_per_min": 50_000.0,
        "quota_snapshot": {"remaining_7d_pct": 25.0, "resets_7d_at": now + 86400},
    }]

    got = c.get("/p/v1/throttle").json()
    assert got["percent"] == 0 and got["cap_per_s"] is None and got["holding"] is False and got["scope"] == "hub"
    assert got["fleet"] is True
    assert got["reference_per_s"] == pytest.approx(1000.0) and got["rate_per_s"] == pytest.approx(800.0)
    (pool,) = got["pools"]
    assert pool["provider"] == "openai-codex" and pool["remaining_pct"] == 25.0 and pool["runway_s"] == 15000
    assert "example.com" not in json.dumps(got)

    put = c.put("/p/v1/throttle", json={"percent": 30}).json()
    assert put["percent"] == 30 and put["cap_per_s"] == pytest.approx(700.0) and put["holding"] is True
    assert fixture.pacing["mode"] == "manual_cap" and fixture.pacing["manual_tok_per_min"] == 42_000
    assert put["gateways"] == [{"name": "hub", "seen": True}]
    store.put("hub", "tokens_io", [(bucket + 900, 1_800_000.0)])  # peak doubles later: stored cap stays 700/s
    api._THROTTLE_CACHE.clear()
    later = c.get("/p/v1/throttle").json()
    assert later["reference_per_s"] == pytest.approx(2000.0) and later["cap_per_s"] == pytest.approx(700.0)
    assert c.put("/p/v1/throttle", json={"percent": 100}).json()["cap_per_s"] == 0
    assert c.put("/p/v1/throttle", json={"percent": 0}).json()["holding"] is False
    for bad in ({"percent": 101}, {"percent": -1}, {"percent": "50"}, {"percent": True}, {"percent": None}, {}):
        assert c.put("/p/v1/throttle", json=bad).status_code == 400, bad
    for not_an_object in (50, [50]):
        assert c.put("/p/v1/throttle", json=not_an_object).status_code == 422, not_an_object
    assert c.get("/p/v1/throttle").json()["percent"] == 0


def test_burst_routes_set_end_and_refuse(api, tmp_path, monkeypatch):
    """PUT/DELETE /v1/throttle/burst: refused (409) on a manual/unlimited level, validated (400), active on auto_budget."""
    c, store_mod, _root = _isolated(api, tmp_path, monkeypatch)
    c.put("/p/v1/throttle", json={"percent": 30})
    manual = c.put("/p/v1/throttle/burst", json={"factor": 2, "hours": 1})
    assert manual.status_code == 409 and "manual" in manual.json()["detail"]
    c.put("/p/v1/throttle", json={"percent": 0})
    assert c.get("/p/v1/throttle").json()["burst"] is None
    for bad in ({"factor": 1, "hours": 1}, {"factor": 4.5, "hours": 1}, {"factor": 2, "hours": 0},
                {"factor": 2, "hours": 25}, {"factor": "2", "hours": 1}, {"factor": True, "hours": 1}, {"factor": 2}, {}):
        assert c.put("/p/v1/throttle/burst", json=bad).status_code == 400, bad
    got = c.put("/p/v1/throttle/burst", json={"factor": 2, "hours": 1}).json()
    assert store_mod._fixture_llm.pacing["mode"] == "burst"
    assert got["burst"]["active"] is True and got["burst"]["factor"] == 2.0
    assert got["burst"]["remaining_s"] == pytest.approx(3600, abs=5)
    ended = c.delete("/p/v1/throttle/burst").json()
    assert ended["burst"] is None and store_mod._fixture_llm.pacing["mode"] == "auto_budget"
    assert c.delete("/p/v1/throttle/burst").status_code == 200


def test_pacing_route_switches_budget_pacing_off_and_on(api, tmp_path, monkeypatch):
    """PUT /v1/throttle/pacing {on}: off sets unlimited (burst refused, slider keeps pacing off), on restores auto_budget."""
    c, store_mod, _root = _isolated(api, tmp_path, monkeypatch)
    assert c.get("/p/v1/throttle").json()["pacing"] == {"state": "on", "publisher": "hermes-llm", "budget_seen": True}
    for bad in ({}, {"on": "false"}, {"on": 1}, {"on": 0}, {"on": None}):
        got = c.put("/p/v1/throttle/pacing", json=bad)
        assert got.status_code == 400 and got.json()["detail"] == "on must be true or false", bad
    assert c.put("/p/v1/throttle/pacing", json=[False]).status_code == 422
    off = c.put("/p/v1/throttle/pacing", json={"on": False})
    assert off.status_code == 200
    off_body = off.json()
    assert store_mod._fixture_llm.pacing["mode"] == "unlimited"
    assert off_body["pacing"] == {"state": "off", "publisher": None, "budget_seen": True} and off_body["mode"] == "manual"
    assert off_body["burst"] is None and off_body["budget"] is None
    assert c.put("/p/v1/throttle/burst", json={"factor": 2, "hours": 1}).status_code == 409
    moved = c.put("/p/v1/throttle", json={"percent": 50}).json()
    assert moved["pacing"]["state"] == "off" and moved["mode"] == "manual"
    on = c.put("/p/v1/throttle/pacing", json={"on": True}).json()
    assert store_mod._fixture_llm.pacing["mode"] == "auto_budget"
    assert on["pacing"] == {"state": "on", "publisher": "hermes-llm", "budget_seen": True}


def test_budget_view_endpoint_shape(api, tmp_path, monkeypatch):
    """GET /v1/budget: subscription pool summary, 7d hourly spend per provider, burst state, and burst projection."""
    c, store_mod, _root = _isolated(api, tmp_path, monkeypatch)
    fixture = store_mod._fixture_llm
    now = time.time()
    until = int(now // 3600) * 3600
    store = api._state["store"]
    store.put("hub", "tokens_io:claude-opus-5-5", [(until - 120, 7200.0)])
    store.put("hub", "tokens_io:unreported", [(until - 120, 0.0)])
    fixture.rate_tok_per_min = 6_000.0
    fixture.accounts = [{
        "id": "anth-1", "provider": "anthropic", "status": "active",
        "tok_per_min": 6_000.0,
        "quota_snapshot": {"remaining_7d_pct": 2.0, "resets_7d_at": now + 10_000},
    }]
    c.put("/p/v1/throttle/burst", json={"factor": 2, "hours": 1})
    got = c.get("/p/v1/budget").json()
    assert set(got) == {"now", "computed_at", "margin_s", "global_rate_tokens_per_s", "pools", "events", "curve",
                        "history", "burst", "projection"}
    assert got["pools"]["anthropic"]["accounts"] == 1 and got["pools"]["anthropic"]["rate_tokens_per_s"] == pytest.approx(100.0)
    h = got["history"]
    assert h["bucket_s"] == 3600 and len(h["t"]) == len(h["providers"]["anthropic"]["rate"]) == 168
    assert h["providers"]["anthropic"]["cumulative"][-1] == 7200.0
    assert got["burst"]["factor"] == 2.0 and got["burst"]["active"] is True
    store.put("hub", "tokens_io:claude-opus-5-5", [(until - 60, 3600.0)])
    assert c.get("/p/v1/budget").json()["history"]["providers"]["anthropic"]["cumulative"][-1] == 7200.0
    api._history_cache.clear()
    assert c.get("/p/v1/budget").json()["history"]["providers"]["anthropic"]["cumulative"][-1] == 10800.0
    only = c.get("/p/v1/budget?factor=2&hours=1&projection_only=1").json()
    assert set(only) == {"now", "computed_at", "burst", "projection"}
    assert only["projection"]["pools"]["anthropic"]["extra_tokens"] == pytest.approx(360_000.0)
    assert c.get("/p/v1/budget?projection_only=1").status_code == 400
    proj = c.get("/p/v1/budget?factor=2&hours=1").json()["projection"]
    assert proj["factor"] == 2.0 and proj["hours"] == 1.0
    assert proj["pools"]["anthropic"]["extra_tokens"] == pytest.approx(360_000.0)
    assert proj["pools"]["anthropic"]["earlier_s"] == pytest.approx(3600.0)
    for bad in ("factor=2", "hours=1", "factor=1&hours=1", "factor=2&hours=30", "factor=x&hours=1"):
        assert c.get("/p/v1/budget?" + bad).status_code in (400, 422), bad
    fixture.accounts = []
    bare = c.get("/p/v1/budget?factor=2&hours=1").json()
    assert bare["pools"] == {} and bare["curve"] == {} and bare["projection"]["pools"] == {}


def test_put_cap_per_min_sets_a_persons_absolute_cap(api, tmp_path, monkeypatch):
    """PUT /v1/throttle {cap_per_min}: sets manual_cap in hermes-llm, null restores auto_budget, bad values refused."""
    c, store_mod, _root = _isolated(api, tmp_path, monkeypatch)
    put = c.put("/p/v1/throttle", json={"cap_per_min": 18_000}).json()  # 300 tokens/s
    assert store_mod._fixture_llm.pacing["mode"] == "manual_cap"
    assert store_mod._fixture_llm.pacing["manual_tok_per_min"] == 18_000
    assert put["cap_per_s"] == pytest.approx(300.0) and put["user_cap_per_s"] == pytest.approx(300.0)
    assert put["mode"] == "manual" and put["gateways"] == [{"name": "hub", "seen": True}]
    assert c.put("/p/v1/throttle", json={"cap_per_min": 0}).json()["cap_per_s"] == 0.0
    off = c.put("/p/v1/throttle", json={"cap_per_min": None}).json()
    assert off["cap_per_s"] is None and store_mod._fixture_llm.pacing["mode"] == "auto_budget"
    for bad in ({"cap_per_min": -5}, {"cap_per_min": "lots"}, {"cap_per_min": True}, {"cap_per_min": 1e13}):
        assert c.put("/p/v1/throttle", json=bad).status_code == 400, bad
    assert c.get("/p/v1/throttle").json()["cap_per_s"] is None


def test_get_throttle_swr_serves_stale_and_refreshes_in_background(api, tmp_path, monkeypatch):
    import threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(api, "_registry", lambda: {"me": "hub", "machines": {"hub": {}}})
    monkeypatch.setattr(api, "_known_machines", lambda: None)
    api._services()
    api._THROTTLE_CACHE.clear()

    calls = 0
    refreshed = threading.Event()

    def _fake_payload():
        nonlocal calls
        calls += 1
        out = {"percent": calls * 10, "seq": calls}
        if calls >= 2:
            refreshed.set()
        return out

    monkeypatch.setattr(api, "throttle_payload", _fake_payload)
    app = FastAPI()
    app.include_router(api.router, prefix="/p")
    c = TestClient(app)

    # Cold miss populates cache
    assert c.get("/p/v1/throttle").json()["seq"] == 1
    assert calls == 1
    # Fresh hit serves cached without calling throttle_payload
    assert c.get("/p/v1/throttle").json()["seq"] == 1
    assert calls == 1

    # Age entry past _THROTTLE_TTL_S (but within _THROTTLE_STALE_TTL_S): serves stale immediately + refreshes async
    key = api._throttle_cache_key()
    ts, payload, ref_present, hub_sig = api._THROTTLE_CACHE[key]
    api._THROTTLE_CACHE[key] = (ts - (api._THROTTLE_TTL_S + 5.0), payload, ref_present, hub_sig)
    assert c.get("/p/v1/throttle").json()["seq"] == 1
    assert refreshed.wait(timeout=3.0)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        with api._THROTTLE_CACHE_LOCK:
            if key not in api._THROTTLE_REFRESHING and api._THROTTLE_CACHE[key][1]["seq"] == 2:
                break
        time.sleep(0.01)
    assert c.get("/p/v1/throttle").json()["seq"] == 2
    api._THROTTLE_CACHE.clear()

# Consumer tests inject an explicit reference CP backend; production is Aurora-only.
import pytest as _pytest
pytestmark = _pytest.mark.usefixtures("sqlite_stores")

def test_spend_proxy_preserves_unknown_zero_and_unavailable(api, monkeypatch):
    from fastapi import HTTPException
    monkeypatch.setattr(api, '_services', lambda: (object(), object()))
    api._state['root'] = Path('/unused')
    payload = {'source': 'cp_run_usage', 'lanes': [], 'total': {'usd_per_hour': 0, 'coverage': 'complete'}}
    paths = []
    def cp(path):
        paths.append(path)
        return payload
    monkeypatch.setattr(api, '_control_plane', lambda *_: cp)
    result = api._spend_payload()
    assert result['total'] == payload['total']
    assert 'lane_token_estimates' not in result
    assert paths == ['/v1/usage/spend']
    payload['total']['usd_per_hour'] = None
    assert api._spend_payload()['total']['usd_per_hour'] is None
    monkeypatch.setattr(api, '_control_plane', lambda *_: None)
    with pytest.raises(HTTPException) as error:
        api._spend_payload()
    assert error.value.status_code == 503
    monkeypatch.setattr(api, '_control_plane', lambda *_: lambda path: {'source': 'legacy'})
    with pytest.raises(HTTPException):
        api._spend_payload()
