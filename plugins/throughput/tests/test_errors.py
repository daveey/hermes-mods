"""Rate-limit counting (errors.py), the sampler's err:429 step, and plugin_api's /v1/churn proxy and pool burn."""
import importlib.util
import json
import threading
from pathlib import Path

import pytest

from throughput_under_test import errors

NOW = 1_800_000_000.0


def test_classification():
    assert errors.is_rate_limit(429)
    assert errors.is_rate_limit(None, "rate_limit")
    assert errors.is_rate_limit(None, "upstream_rate_limit")
    assert errors.is_rate_limit(None, None, {"message": "HTTP 429 Too Many Requests"})
    assert not errors.is_rate_limit(500, "server_error", {"message": "boom"})
    assert not errors.is_rate_limit(True)  # a bool is not a status code
    assert not errors.is_rate_limit(None, "billing")


def test_note_counts_per_minute_across_threads_and_forgets_old(tmp_path):
    threads = [threading.Thread(target=errors.note, args=(tmp_path, NOW)) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    errors.note(tmp_path, NOW + 60)
    assert errors.count(tmp_path, int(NOW) // 60 * 60) == 20
    assert errors.count(tmp_path, int(NOW + 60) // 60 * 60) == 1
    errors.note(tmp_path, NOW + errors.KEEP_S + 120)  # the first minutes fall out of the window
    assert errors.count(tmp_path, int(NOW) // 60 * 60) == 0
    assert set(json.loads(errors.errors_path(tmp_path).read_text())) == {"rate_limits"}  # counts only


def test_hook_counts_rate_limits_and_never_raises(tmp_path, monkeypatch):
    on_error = errors.hook(tmp_path)
    on_error(status_code=429, reason="rate_limit", error={"type": "RateLimitError", "message": "x"}, model="m")
    on_error(status_code=500, reason="server_error", error={"message": "boom"})
    assert sum(json.loads(errors.errors_path(tmp_path).read_text())["rate_limits"].values()) == 1
    monkeypatch.setattr(errors, "note", lambda *_: (_ for _ in ()).throw(OSError("disk full")))
    on_error(status_code=429)  # swallowed


class FakeStore:
    def __init__(self):
        self.puts = []

    def put(self, gateway, metric, rows, **_):
        self.puts.append((gateway, metric, list(rows)))


def test_sample_rewrites_the_last_complete_minutes(tmp_path):
    errors.note(tmp_path, NOW - 120)
    errors.note(tmp_path, NOW - 120)
    errors.note(tmp_path, NOW)  # the current minute is not complete: not stored yet
    store = FakeStore()
    errors.sample(tmp_path, store, "hub", NOW)
    (gw, metric, rows), = store.puts
    assert (gw, metric) == ("hub", "err:429") and len(rows) == errors.BACKFILL_MIN
    by = dict(rows)
    minute = int(NOW) // 60 * 60
    assert by[int(NOW - 120) // 60 * 60] == 2 and minute not in by


def test_sampler_tick_runs_the_error_step(tmp_path):
    from throughput_under_test import sampler
    s = sampler.Sampler.__new__(sampler.Sampler)
    calls = []
    s.sample_errors = lambda me, now: calls.append(me)
    for name in ("sample_local_tokens", "sample_local_sessions", "sample_slots"):
        setattr(s, name, lambda *a: None)
    s.sample_registry = lambda *a: None
    s.write_fleet_limit = lambda now: None
    s.clock, s.registry, s.me = (lambda: NOW), (lambda: None), (lambda reg: "hub")
    s._last_prune = NOW
    s.tick()
    assert calls == ["hub"]


def test_register_installs_the_api_error_hook():
    import throughput_under_test as pkg
    hooks = {}

    class Ctx:
        def register_hook(self, name, fn):
            hooks[name] = fn

    pkg._register_error_counter(Ctx())
    assert callable(hooks["api_request_error"])


# ── plugin_api ───────────────────────────────────────────────────────────────

fastapi = pytest.importorskip("fastapi")
API = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


@pytest.fixture
def api():
    spec = importlib.util.spec_from_file_location("throughput_api_errors_test", API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_churn_proxies_the_control_plane(api, monkeypatch, tmp_path):
    aurora = api._sibling("_throughput_aurora_cp", "aurora_cp.py")
    monkeypatch.setattr(aurora, "config", lambda root: ("http://cp", "tok"))
    seen = []

    def getter(base, token, path, params, timeout):
        seen.append((base, path, params))
        return {"spike": True, "rates_per_min": {"lease_failures": 0.4}}

    out = api.churn_payload(60, getter=getter, now=1.0)
    assert out["available"] is True and out["spike"] is True
    assert seen == [("http://cp", "/v1/churn", {"minutes": 60})]

    def down(*a, **k):
        raise OSError("refused")

    bad = api.churn_payload(60, getter=down, now=2.0)
    assert bad == {"available": False, "reason": "control plane unreachable: OSError"}
    monkeypatch.setattr(aurora, "config", lambda root: None)
    api._churn_cache.clear()
    assert api.churn_payload(15)["available"] is False


def test_churn_route_validates_minutes(api):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as c:
        assert c.get("/v1/churn", params={"minutes": 5}).status_code == 422


def test_pool_burn_reads_account_usage_history(api, tmp_path):
    (tmp_path / "state").mkdir()
    rows = [{"ts": NOW - 10 * 3600, "p": "anthropic", "a": "h1", "u": 20.0, "r": None},
            {"ts": NOW - 60, "p": "anthropic", "a": "h1", "u": 40.0, "r": None}]
    (tmp_path / "state" / "account-usage-history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    out = api.pool_burn(tmp_path, NOW)
    assert out["pools"]["anthropic"]["runway_h"] == pytest.approx(30.0, abs=0.1)
    assert out["fleet"]["tightest"] == "anthropic"
    assert api.pool_burn(tmp_path / "missing", NOW)["pools"] == {}
