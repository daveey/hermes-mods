"""Regression tests for Aurora-primary session lookups in user-steps.

Under ``HERMES_AURORA_PRIMARY=1`` / ``HERMES_AURORA_SESSIONS=1``, the hub's
``~/.hermes/state.db`` no longer contains a ``sessions`` table (only
``hosted_room*`` tables).  ``_panel_owners_many``, ``_row``, ``_all_session_ids``,
``linked_release.requests``, and ``stale_watch.chat_facts`` must resolve
sessions from ``hermes_cli.aurora_sessions`` instead of crashing with
``sqlite3.OperationalError: no such table: sessions``.
"""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_ROOT / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_hosted_rooms_only_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE hosted_rooms (id TEXT PRIMARY KEY)")
    con.commit()
    con.close()


def _install_fake_aurora(monkeypatch, sessions: dict[str, dict], *, fail_on_list=False):
    fake_pkg = types.ModuleType("hermes_cli")
    fake_mod = types.ModuleType("hermes_cli.aurora_sessions")
    fake_mod.is_aurora_primary_enabled = lambda: True

    def profile_name_for_state_path(path):
        p = Path(path)
        if p.name == "state.db":
            p = p.parent
        if p.parent.name == "profiles":
            return p.name
        return "default"

    def get_session(sid):
        return sessions.get(sid)

    def list_sessions(*, limit=5000, archived="all", profile_name=None):
        if fail_on_list:
            raise RuntimeError("aurora unreachable")
        rows = [
            s for s in sessions.values()
            if not profile_name or (s.get("profile_name") or "default") == profile_name
        ]
        return {"sessions": rows[:limit], "total": len(rows)}

    fake_mod.profile_name_for_state_path = profile_name_for_state_path
    fake_mod.get_session = get_session
    fake_mod.list_sessions = list_sessions
    fake_pkg.aurora_sessions = fake_mod
    monkeypatch.setitem(sys.modules, "hermes_cli", fake_pkg)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", fake_mod)
    return fake_mod


def test_panel_owners_many_uses_aurora_when_state_db_lacks_sessions_table(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    _make_hosted_rooms_only_db(home / "state.db")
    monkeypatch.setenv("HERMES_HOME", str(home))
    _install_fake_aurora(
        monkeypatch,
        {
            "sess-1": {
                "id": "sess-1",
                "parent_session_id": None,
                "end_reason": None,
                "source": "desktop",
                "profile_name": "default",
                "title": "Ask Eve",
                "last_activity_at": 1796096000.0,
            },
            "sess-other-profile": {
                "id": "sess-other-profile",
                "parent_session_id": None,
                "end_reason": None,
                "source": "desktop",
                "profile_name": "other",
                "title": "Other profile",
                "last_activity_at": 1796096000.0,
            },
        },
    )

    core = _load("_us_test_core_aurora", "core.py")
    api = _load("_us_test_api_aurora", "dashboard/plugin_api.py")
    monkeypatch.setattr(
        api,
        "_server_owner",
        lambda _core, sid, install_id=None, profile=None: {
            "gatewayId": "install:test-gw",
            "profile": profile or "default",
            "storedSessionId": sid,
        },
    )

    res = api._panel_owners_many(
        core,
        {
            "sess-1": ["sess-1"],
            "sess-missing": ["sess-missing"],
            "sess-other-profile": ["sess-other-profile"],
        },
        home=home,
    )
    assert isinstance(res["sess-1"], list)
    assert res["sess-1"][0]["storedSessionId"] == "sess-1"
    assert isinstance(res["sess-missing"], core.ActionError)
    assert res["sess-missing"].status == 404
    assert isinstance(res["sess-other-profile"], core.ActionError)
    assert res["sess-other-profile"].status == 404

    assert core._row(home / "state.db", "sess-1") == ("sess-1", None, None, "desktop")
    assert core._row(home / "state.db", "sess-other-profile") is None
    assert core._all_session_ids(home / "state.db") == ["sess-1"]


def test_present_session_ids_fails_closed_when_aurora_errors(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    _make_hosted_rooms_only_db(home / "state.db")
    monkeypatch.setenv("HERMES_HOME", str(home))
    _install_fake_aurora(monkeypatch, {}, fail_on_list=True)

    core = _load("_us_test_core_aurora_err", "core.py")
    with pytest.raises(RuntimeError, match="aurora unreachable"):
        core._present_session_ids([f"sess-{i}" for i in range(10)], home=home)


def test_isolated_tmp_state_db_stays_on_sqlite_even_when_aurora_primary_enabled(tmp_path, monkeypatch):
    live_home = tmp_path / "live-home"
    live_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(live_home))
    _install_fake_aurora(monkeypatch, {}, fail_on_list=True)

    isolated = tmp_path / "isolated-fixture"
    isolated.mkdir()
    con = sqlite3.connect(isolated / "state.db")
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT, end_reason TEXT, source TEXT)")
    con.execute("INSERT INTO sessions VALUES ('local-1', NULL, NULL, 'cli')")
    con.commit()
    con.close()

    core = _load("_us_test_core_isolated", "core.py")
    assert core._present_session_ids(["local-1", "missing"], home=isolated) == {"local-1"}
    assert core._row(isolated / "state.db", "local-1") == ("local-1", None, None, "cli")


def test_stale_watch_chat_facts_uses_aurora(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    _make_hosted_rooms_only_db(home / "state.db")
    monkeypatch.setenv("HERMES_HOME", str(home))
    _install_fake_aurora(
        monkeypatch,
        {
            "sess-1": {
                "id": "sess-1",
                "profile_name": "default",
                "title": "Rename project references",
                "last_activity_at": 1796096123.5,
            }
        },
    )

    core = _load("_us_test_core_sw", "core.py")
    sw = _load("_us_test_stale_watch", "stale_watch.py")
    owner = {"gatewayId": "install:gw", "profile": "default", "storedSessionId": "sess-1"}
    facts = sw.chat_facts(core, owner, local_gateway="install:gw", owner_db=lambda _o: home / "state.db")
    assert facts == {
        "status": "found",
        "title": "Rename project references",
        "lastTurnAt": 1796096123.5,
    }


def test_present_session_ids_uses_batch_when_available(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    _make_hosted_rooms_only_db(home / "state.db")
    monkeypatch.setenv("HERMES_HOME", str(home))
    sessions = {
        "sess-1": {"id": "sess-1", "profile_name": "default"},
        "sess-2": {"id": "sess-2", "profile_name": "default"},
        "sess-other": {"id": "sess-other", "profile_name": "other"},
    }
    fake_mod = _install_fake_aurora(monkeypatch, sessions)
    batch_calls = []

    def get_sessions_batch(ids, *, profile_name=None):
        batch_calls.append((list(ids), profile_name))
        return {
            sid: sessions[sid]
            for sid in ids
            if sid in sessions and (not profile_name or sessions[sid]["profile_name"] == profile_name)
        }

    fake_mod.get_sessions_batch = get_sessions_batch
    fake_mod.get_session = lambda sid: pytest.fail("must use get_sessions_batch when available")
    fake_mod.list_sessions = lambda **kw: pytest.fail("must not scan list_sessions when batch is available")

    core = _load("_us_test_core_batch_present", "core.py")
    assert core._present_session_ids(["sess-1", "sess-missing", "sess-2", "sess-other"], home=home) == {
        "sess-1",
        "sess-2",
    }
    assert batch_calls == [(["sess-1", "sess-missing", "sess-2", "sess-other"], "default")]

    # Fail closed on exception or malformed non-dict batch return.
    fake_mod.get_sessions_batch = lambda ids, *, profile_name=None: (_ for _ in ()).throw(RuntimeError("boom"))
    with pytest.raises(RuntimeError, match="boom"):
        core._present_session_ids(["sess-1"], home=home)
    fake_mod.get_sessions_batch = lambda ids, *, profile_name=None: None
    with pytest.raises(TypeError, match="expected dict"):
        core._present_session_ids(["sess-1"], home=home)


def test_absent_owner_sessions_batch_fail_closed_and_fallback(tmp_path, monkeypatch):
    home = tmp_path / "hermes-home"
    _make_hosted_rooms_only_db(home / "state.db")
    monkeypatch.setenv("HERMES_HOME", str(home))
    sessions = {
        "s1": {"id": "s1", "profile_name": "default"},
        "s_other": {"id": "s_other", "profile_name": "other"},
    }
    fake_mod = _install_fake_aurora(monkeypatch, sessions)
    fake_profiles = types.ModuleType("hermes_cli.profiles")
    fake_profiles.get_profile_dir = lambda p: str(home)
    fake_profiles.profile_exists = lambda p: p == "default"
    monkeypatch.setitem(sys.modules, "hermes_cli.profiles", fake_profiles)

    core = _load("_us_test_core_absent_batch", "core.py")
    monkeypatch.setattr(core, "_aurora_sessions_active", lambda: True)
    monkeypatch.setattr(
        core,
        "server_owner",
        lambda sid: {"gatewayId": "install:gw", "profile": "default", "storedSessionId": sid},
    )
    owner = {"gatewayId": "install:gw", "profile": "default", "storedSessionId": "s1"}

    # 1. Batch path: s1 present, s_none/s_missing/s_other absent for profile "default".
    batch_calls = []
    def fake_batch(ids, *, profile_name=None):
        batch_calls.append((list(ids), profile_name))
        return {"s1": sessions["s1"], "s_none": None, "s_other": sessions["s_other"]}
    fake_mod.get_sessions_batch = fake_batch
    fake_mod.get_session = lambda sid, **kw: pytest.fail("must use get_sessions_batch when available")
    assert core._absent_owner_sessions(owner, ["s1", "s_missing", "s_none", "s_other"]) == {
        "s_missing",
        "s_none",
        "s_other",
    }
    assert batch_calls == [(["s1", "s_missing", "s_none", "s_other"], "default")]

    # 2. Fail closed (return set()) on exception AND on malformed non-dict return.
    fake_mod.get_sessions_batch = lambda ids, *, profile_name=None: (_ for _ in ()).throw(RuntimeError("cp down"))
    assert core._absent_owner_sessions(owner, ["s1", "s_missing"]) == set()
    fake_mod.get_sessions_batch = lambda ids, *, profile_name=None: None
    assert core._absent_owner_sessions(owner, ["s1", "s_missing"]) == set()

    # 3. Fallback to per-ID get_session when get_sessions_batch is absent.
    delattr(fake_mod, "get_sessions_batch")
    per_id = []
    def fake_one(sid, *, profile_name=None):
        per_id.append((sid, profile_name))
        row = sessions.get(sid)
        return row if row and row["profile_name"] == profile_name else None
    fake_mod.get_session = fake_one
    assert core._absent_owner_sessions(owner, ["s1", "s_missing"]) == {"s_missing"}
    assert per_id == [("s1", "default"), ("s_missing", "default")]
