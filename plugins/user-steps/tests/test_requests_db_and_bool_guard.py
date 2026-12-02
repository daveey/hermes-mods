"""Tests for user-steps state/requests.db path isolation and presentation Mapping guards."""
from __future__ import annotations

import importlib.util
import json
import logging
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_requests_db_path_under_state_and_never_inside_plugin_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")
    core = _load("_us_test_core_path", "core.py")

    expected = tmp_path / "state" / "user-steps" / "requests.db"
    assert core.requests_db_path() == expected

    plugin_dir_target = Path(core.__file__).resolve().parent / "requests.db"
    assert not plugin_dir_target.exists(), "plugin source checkout must stay clean"

    # Passing relative 'requests.db' or plugin-dir path redirects to HERMES_HOME/state/user-steps/requests.db.
    st_rel = core.ActionStore("requests.db")
    assert st_rel.path == expected
    assert expected.is_file()
    assert not plugin_dir_target.exists()

    st_plugin = core.ActionStore(plugin_dir_target)
    assert st_plugin.path == expected
    assert not plugin_dir_target.exists()


def test_legacy_requests_db_migration_and_readonly_fallback(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_plugin = tmp_path / "fake_plugin_dir"
    fake_plugin.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(fake_home))
    monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")
    core = _load("_us_test_core_mig", "core.py")
    monkeypatch.setattr(core, "_PLUGIN_DIR", fake_plugin.resolve())

    legacy_db = fake_plugin / "requests.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute("CREATE TABLE marker (k TEXT)")
        conn.execute("INSERT INTO marker VALUES ('migrated')")

    # Read-only open before migration reads legacy read-only without creating state dir.
    ro_store = core.ActionStore(legacy_db, read_only=True)
    assert ro_store.path == legacy_db
    assert not (fake_home / "state" / "user-steps" / "requests.db").exists()

    # Writable open migrates into HERMES_HOME/state/user-steps/requests.db.
    rw_store = core.ActionStore(legacy_db, read_only=False)
    target = fake_home / "state" / "user-steps" / "requests.db"
    assert rw_store.path == target
    assert target.is_file()
    with sqlite3.connect(target) as conn:
        rows = conn.execute("SELECT k FROM marker").fetchall()
    assert rows == [("migrated",)]


def test_aurora_overdue_snapshot_and_legacy_bool_present_never_raise(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_USER_STEPS", "0")
    core = _load("_us_test_core_bool", "core.py")
    km = _load("_us_test_km_bool", "kanban_mirror.py")

    store = core.ActionStore(tmp_path / "actions.sqlite3")
    mirror = km.Mirror(core, store, boards=[])
    monkeypatch.setattr(mirror, "session_present", lambda sid: True)
    monkeypatch.setattr(mirror, "tip", lambda sid: sid)

    owner = {
        "gatewayId": "install:0123456789abcdef0123456789abcdef",
        "profile": "default",
        "storedSessionId": "sess-1",
    }

    # 1. New _aurora_overdue_snapshot produces Mapping `overdue` metadata, not a bare bool.
    snap = mirror._aurora_overdue_snapshot(
        {
            "id": "t_overdue_1",
            "title": "Stuck deploy card",
            "status": "triage",
            "owning_session_id": "sess-1",
            "updated_at": "2020-01-01T00:00:00Z",
            "last_error": "worker lease expired",
        },
        owner,
    )
    assert isinstance(snap, dict)
    assert isinstance(snap["overdue"], dict)
    assert snap["overdue"]["route"] == "release"

    # 2. Legacy frozen projection row with `"overdue": True` (bool) presents cleanly with zero warnings!
    legacy_snap = dict(snap, overdue=True)
    req = mirror._request(owner, "default", legacy_snap)
    frozen = dict(req)
    frozen.pop("resolution", None)
    binding = {
        "namespace": store._ns(owner),
        "session": "sess-1",
        "request_id": req["requestId"],
        "board": "default",
        "task": "t_overdue_1",
        "request": km.encoded(frozen),
        "snapshot": json.dumps(legacy_snap),
    }
    captured = {
        "binding": binding,
        "frozen": frozen,
        "display_available": False,
        "display": None,
        "operation": None,
    }
    with caplog.at_level(logging.WARNING, logger="user-steps"):
        presented = mirror.present(req, captured=captured)
    assert "Card presentation unavailable" not in caplog.text
    assert presented["presentation"]["kind"] == "kanban-overdue"
    assert presented["presentation"]["overdue"]["route"] == "release"

    # 3. Corrupt/boolean `ask` or `brief` or `remote` on snapshot never raises TypeError `'bool' object is not subscriptable`.
    corrupt_snap = {"task": "t_bad", "session": "sess-1", "ask": True, "remote": True, "title": "Bad"}
    corrupt_binding = dict(binding, snapshot=json.dumps(corrupt_snap))
    corrupt_captured = dict(captured, binding=corrupt_binding, frozen={**frozen, "brief": True})
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="user-steps"):
        fallback = mirror.present(req, captured=corrupt_captured)
    assert "Card presentation unavailable" not in caplog.text
    assert fallback["requestId"] == req["requestId"]
