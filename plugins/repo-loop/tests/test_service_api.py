"""Registry discovery, bounded control-plane reads, the view cache and the REST routes."""
from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path

import pytest

from repo_loop_under_test import registry, service


def _repo(tmp_path, name, manifest):
    repo = tmp_path / name
    (repo / ".hermes").mkdir(parents=True)
    if manifest is not None:
        (repo / ".hermes" / "repo-loop.yaml").write_text(manifest)
    return str(repo)


def test_registry_cron_and_private_union(tmp_path):
    home = tmp_path / "h"
    (home / "cron").mkdir(parents=True)
    (home / "repo-loop").mkdir()
    a = _repo(tmp_path, "a", "lane: alpha\nmanager_session: s1\nmerge_mode: queue\n")
    b = _repo(tmp_path, "b", "lane: beta\n")
    bad = _repo(tmp_path, "bad", None)
    dup = _repo(tmp_path, "dup", "lane: alpha\n")
    jobs = [{"id": "j1", "skills": ["repo-manager"], "workdir": a, "schedule_display": "every 2h",
             "enabled": True},
            {"id": "j2", "skills": ["other"], "workdir": b},
            {"id": "j3", "skill": "repo-manager", "workdir": bad}]
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": jobs}))
    (home / "repo-loop" / "loops.yaml").write_text(
        f"- {{lane: alpha, repo_path: {dup}}}\n- {{repo_path: {b}}}\n- {{lane: gamma}}\n")
    loops = {x["lane"]: x for x in registry.discover(home)}
    assert set(loops) == {"alpha", "beta", "gamma"}
    assert loops["alpha"]["source"] == "cron" and loops["alpha"]["repo_path"] == a
    assert loops["alpha"]["pass"]["cron_job_id"] == "j1" and loops["alpha"]["manager_session_id"] == "s1"
    assert loops["beta"]["source"] == "registry" and loops["beta"]["manifest_ok"] is True
    assert loops["beta"]["pass"]["cron_job_id"] is None
    assert loops["gamma"]["manifest_ok"] is False


def test_registry_empty_home(tmp_path):
    assert registry.discover(tmp_path / "nothing") == []


class FakeCP:
    def __init__(self, snapshot, *, deps_error=None, pages=1):
        self.s, self.calls, self.deps_error, self.pages = snapshot, [], deps_error, pages

    def __call__(self, path, params=None):
        self.calls.append(path)
        if path == "/v1/lanes":
            return {"lanes": [self.s["lane"]]}
        if path.endswith("/situational-slug"):
            return self.s["slug"]
        if path == "/v1/cards":
            n = self.calls.count("/v1/cards")
            return {"cards": self.s["cards"] if n == 1 else [], "has_more": n < self.pages}
        if path.endswith("/dependencies"):
            if self.deps_error:
                raise self.deps_error
            return {"edges": self.s["edges"], "cursor": 42, "truncated": False}
        if path == "/v1/asks":
            assert params["lane"] == "alpha"
            return {"asks": self.s["asks"]}
        if path == "/v1/workers":
            return {"workers": self.s["workers"]}
        raise AssertionError(path)


def test_collect_uses_a_fixed_number_of_reads(snapshot):
    cp = FakeCP(snapshot)
    v = service.build(cp, "alpha", loop=None, now=0)
    assert len(cp.calls) == 6  # independent of card count: no per-card reads
    assert v["cursor"] == 42 and "degraded" not in v["source"]


def test_collect_caps_pages_and_flags_truncation(snapshot):
    cp = FakeCP(snapshot, pages=99)
    v = service.build(cp, "alpha", loop=None, now=0)
    assert cp.calls.count("/v1/cards") == service.MAX_PAGES
    assert "truncated" in {b["kind"] for b in v["header"]["banners"]}


def test_dependency_read_failure_degrades_to_flat(snapshot):
    v = service.build(FakeCP(snapshot, deps_error=RuntimeError("404")), "alpha", loop=None, now=0)
    assert v["source"]["degraded"] == [{"read": "dependencies", "error": "RuntimeError"}]
    assert all(r["depth"] == 0 for r in v["queue"]["waiting"])


def test_unknown_lane(snapshot):
    with pytest.raises(service.LaneNotFound):
        service.build(FakeCP(snapshot), "nope", loop=None, now=0)


def test_view_cache_ttl_and_single_flight():
    t = [0.0]
    c = service.ViewCache(ttl=10, clock=lambda: t[0])
    n = [0]
    gate = threading.Event()

    def compute():
        n[0] += 1
        gate.wait(1)
        return {"n": n[0]}

    threads = [threading.Thread(target=c.get, args=("alpha", compute)) for _ in range(5)]
    for th in threads:
        th.start()
    gate.set()
    for th in threads:
        th.join()
    assert n[0] == 1
    t[0] = 11
    assert c.get("alpha", compute) == {"n": 2}


# ── REST routes (FastAPI only) ──────────────────────────────────────────────

API = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"


@pytest.fixture
def api():
    pytest.importorskip("fastapi")
    spec = importlib.util.spec_from_file_location("repo_loop_api_under_test", API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def client(api):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    app = fastapi.FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_routes_without_control_plane(api, client):
    assert api.getter() is None
    v = client.get("/v1/view", params={"lane": "alpha"})
    assert v.status_code == 200 and v.json()["available"] is False
    lp = client.get("/v1/loops").json()
    assert lp["available"] is False and lp["loops"] == []


def test_routes_with_control_plane(api, client, snapshot, monkeypatch):
    cp = FakeCP(snapshot)
    monkeypatch.setattr(api, "getter", lambda: cp)
    api._cache.clear()
    v = client.get("/v1/view", params={"lane": "alpha"})
    assert v.status_code == 200, v.text
    body = v.json()
    assert body["version"] == 1 and body["lane"] == "alpha" and body["active"]
    calls = len(cp.calls)
    assert client.get("/v1/view", params={"lane": "alpha"}).status_code == 200
    assert len(cp.calls) == calls  # served from the 10 s cache
    assert client.get("/v1/view", params={"lane": "nope"}).status_code == 404
    assert client.get("/v1/view").status_code == 422
    lp = client.get("/v1/loops").json()
    assert lp["available"] is True and lp["lanes_without_loop"] == ["alpha"]
