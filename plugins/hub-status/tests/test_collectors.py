"""hub-status collector health: hub-only rows, the control-plane report, the merged read and its fallback."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import threading
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("hub_status_collectors_test", Path(__file__).resolve().parents[1] / "collectors.py")
col = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(col)

NOW = 1_800_000_000.0


def _hub_db(path: Path, **meta) -> Path:
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        c.executemany("INSERT INTO meta VALUES (?, ?)", [(k, str(v)) for k, v in meta.items()])
    return path


def _history(home: Path, rows) -> None:
    (home / "state").mkdir(parents=True, exist_ok=True)
    (home / "state" / "account-usage-history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_sampler_row():
    assert col.sampler_row(NOW - 10, NOW)["status"] == "ok"
    stale = col.sampler_row(NOW - 3600, NOW)
    assert stale["status"] == "stale" and stale["detail"] == "heartbeat 1h 0m ago" and stale["age_s"] == 3600
    assert col.sampler_row(None, NOW)["status"] == "stale"


def test_hub_sync_row(tmp_path):
    assert col.hub_sync_row(NOW, _hub_db(tmp_path / "a.db", last_ok=NOW - 30))["status"] == "ok"
    lagging = col.hub_sync_row(NOW, _hub_db(tmp_path / "b.db", last_ok=NOW - 3600, last_error=""))
    assert lagging["status"] == "stale" and lagging["metrics"]["lag_s"] == 3600 and lagging["last_good_at"] == NOW - 3600
    failing = col.hub_sync_row(NOW, _hub_db(tmp_path / "c.db", last_ok=NOW - 3600, last_error="pull: 502"))
    assert failing["status"] == "error" and "pull: 502" in failing["detail"]
    missing = col.hub_sync_row(NOW, tmp_path / "none.db")
    assert missing["status"] == "ok" and missing["critical"] is False


def test_oauth_row_uses_account_usage_history(tmp_path):
    _history(tmp_path, [
        {"ts": NOW - 10 * 3600, "p": "anthropic", "a": "h1", "u": 20.0, "r": None},
        {"ts": NOW - 60, "p": "anthropic", "a": "h1", "u": 40.0, "r": None},
    ])
    r = col.oauth_row(tmp_path, NOW)
    assert r["status"] == "ok" and r["critical"] is False
    pool = r["metrics"]["pools"]["anthropic"]
    assert pool["burn_pct_per_h"] == pytest.approx(2.0, abs=0.01) and pool["runway_h"] == pytest.approx(30.0, abs=0.1)
    assert "anthropic read 1m ago, 2.00%/h, 30h runway" in r["detail"]
    old = col.oauth_row(tmp_path, NOW + 7200)
    assert old["status"] == "stale" and old["detail"].startswith("stale: ")
    assert col.oauth_row(tmp_path / "empty", NOW)["status"] == "stale"


def test_report_posts_hub_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(col, "cp_config", lambda home: ("http://cp", "tok"))
    monkeypatch.setattr(col, "hub_db_path", lambda: _hub_db(tmp_path / "h.db", last_ok=NOW - 5))
    sent = []
    assert col.report(tmp_path, NOW, NOW - 3, poster=lambda *a, **k: sent.append((a, k))) is True
    (base, token, path, body), kw = sent[0]
    assert (base, token, path, kw["timeout"]) == ("http://cp", "tok", "/v1/collector-health/report", col.CP_TIMEOUT_S)
    names = [c["name"] for c in body["collectors"]]
    assert names == ["hub_status_sampler", "hub_sync", "oauth_usage"]
    assert all(set(c) >= {"status", "last_good_at", "detail", "critical", "stale_after_s"} for c in body["collectors"])
    monkeypatch.setattr(col, "cp_config", lambda home: None)
    assert col.report(tmp_path, NOW, NOW, poster=lambda *a, **k: pytest.fail("must not post")) is False


def test_health_prefers_control_plane_and_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(col, "cp_config", lambda home: ("http://cp", "tok"))
    monkeypatch.setattr(col, "hub_db_path", lambda: tmp_path / "none.db")
    cp = {"api": 1, "status": "ok", "warn": False, "collectors": [{"name": "aurora", "status": "ok"}]}
    got = col.health(tmp_path, NOW, NOW, getter=lambda *a, **k: dict(cp))
    assert got["source"] == "aurora" and got["collectors"] == cp["collectors"]

    def down(*a, **k):
        raise OSError("connection refused")

    local = col.health(tmp_path, NOW, NOW - 5, getter=down)
    by = {c["name"]: c for c in local["collectors"]}
    assert local["source"] == "local" and local["warn"] is True and local["attention"] == ["aurora"]
    assert by["aurora"]["status"] == "error" and "connection refused" in by["aurora"]["detail"]
    assert by["hub_status_sampler"]["status"] == "ok"
    monkeypatch.setattr(col, "cp_config", lambda home: None)
    unconfigured = col.health(tmp_path, NOW, NOW - 5)
    assert unconfigured["warn"] is False  # a host without the control plane is not a stall


def test_reporter_throttles_and_never_overlaps(tmp_path, monkeypatch):
    gate = threading.Event()
    calls = []

    def slow(home, now, beat):
        calls.append(now)
        gate.wait(5)

    monkeypatch.setattr(col, "report", slow)
    r = col.Reporter(tmp_path, every=60)
    assert r.maybe(NOW, NOW) is True
    assert r.maybe(NOW + 61, NOW) is False  # previous report still in flight
    gate.set()
    for _ in range(100):
        if not r.busy.locked():
            break
        threading.Event().wait(0.01)
    assert r.maybe(NOW + 30, NOW) is False  # inside the interval
    assert r.maybe(NOW + 120, NOW) is True
    gate.set()
    assert len(calls) >= 1
