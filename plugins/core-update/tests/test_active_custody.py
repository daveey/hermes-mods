"""Active plugin boundary only; no runner/reexec/parser/helper approval claim."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest

BASE = Path(__file__).resolve().parents[1]


def load(filename):
    spec = importlib.util.spec_from_file_location("active_" + filename[:-3], BASE / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = load("core.py")
waiter = load("waiter.py")
PIN = "HERMES_CORE_UPDATE_SNAPSHOT_SHA256"


@pytest.fixture
def state(tmp_path, monkeypatch):
    home = tmp_path / "home"
    cu = home / "cache/core-update"
    app = cu / "stage/Hermes.app"
    app.mkdir(parents=True)
    path = cu / "state.json"
    path.write_text(json.dumps({"status": "ready", "sha": "b" * 40, "app_path": str(app)}))
    monkeypatch.setattr(core, "_waiter_available", lambda: True)
    def git(root, *args):
        return "a" * 40 if args == ("rev-parse", "HEAD") else "1" if args[0] == "rev-list" else ""
    return home, cu, app, path, git


def view(state):
    home, _, _, _, git = state
    return core.status(home, checkout=home, git=git)


@pytest.mark.parametrize("mode", [0o775, 0o777, 0o1777])
def test_state_under_writable_owned_parent_refused(state, mode):
    state[1].chmod(mode)
    assert view(state)["state"] == "idle"


@pytest.mark.parametrize("relative", ["stage/Hermes.app", "stage", "builds/" + "a" * 40,
                                     "builds/" + "a" * 40 + "/Hermes.app"])
def test_contained_app_controls(state, relative):
    home, cu, _, path, _ = state
    app = cu / relative
    app.mkdir(parents=True, exist_ok=True)
    body = json.loads(path.read_text())
    body["app_path"] = str(app)
    path.write_text(json.dumps(body))
    assert view(state)["state"] == "ready"


@pytest.mark.parametrize("kind", ["outside", "symlink", "writable", "badsha", "deep"])
def test_app_admission_refuses_escapes(state, kind):
    home, cu, app, path, _ = state
    if kind == "outside":
        app = home / "other.app"
        app.mkdir()
    elif kind == "symlink":
        other = home / "other.app"
        other.mkdir()
        app.rmdir()
        app.symlink_to(other)
    elif kind == "writable":
        app.chmod(0o775)
    else:
        app = cu / ("builds/not-a-sha/App" if kind == "badsha" else "stage/one/two")
        app.mkdir(parents=True)
    body = json.loads(path.read_text())
    body["app_path"] = str(app)
    path.write_text(json.dumps(body))
    calls = []
    assert view(state)["state"] == "idle"
    assert not core.restart(home, checkout=home, git=state[-1], popen=lambda *a, **kw: calls.append(a))["ok"]
    assert calls == []


@pytest.mark.parametrize("mode", [0o700, 0o775, 0o777, 0o1777])
def test_app_alias_checks_original_ancestry_before_restart(state, tmp_path, monkeypatch, mode):
    home, cu, app, path, git = state
    alias = tmp_path / "app-alias-parent"
    alias.mkdir()
    (alias / "stage-link").symlink_to(app.parent, target_is_directory=True)
    body = json.loads(path.read_text())
    body["app_path"] = str(alias / "stage-link" / app.name)
    path.write_text(json.dumps(body))
    alias.chmod(mode)
    if mode == 0o700:
        assert view(state)["state"] == "ready"
        assert view(state)["can_restart"] is True
    else:
        calls = []
        monkeypatch.setattr(core, "_write_restart_force_request",
                            lambda *a, **kw: calls.append(("intent", a)))
        assert view(state)["state"] == "idle"
        assert view(state)["can_restart"] is False
        assert not core.restart(home, checkout=home, git=git,
                                popen=lambda *a, **kw: calls.append(a))["ok"]
        assert calls == []
        assert not (home / "core-update/restart-request").exists()


def test_profile_root_stage_control(state):
    home, _, app, path, git = state
    profile = home / "profiles/one"
    profile_cu = core.state_dir(profile)
    profile_cu.mkdir(parents=True)
    (profile_cu / "state.json").write_bytes(path.read_bytes())
    assert core.status(profile, checkout=home, git=git)["state"] == "ready"


@pytest.mark.parametrize("pin", ["", "bad", "A" * 64, "0" * 64])
def test_main_pin_malformed_or_mismatch_refuses_before_exec(tmp_path, monkeypatch, pin):
    output = tmp_path / "receipt"
    runner = tmp_path / "runner"
    runner.write_text(f"open({str(output)!r}, 'w').write('unsafe')\n")
    monkeypatch.setattr(waiter, "updater_path", lambda: runner)
    monkeypatch.setenv(PIN, pin)
    with pytest.raises(ValueError, match="SHA-256"):
        waiter.main()
    assert not output.exists()


def test_checked_snapshot_not_path_reopen_and_environment(tmp_path, monkeypatch):
    runner = tmp_path / "runner"
    output = tmp_path / "receipt"
    source = ("import os,json,sys\n" + f"open({str(output)!r}, 'w').write(json.dumps([os.environ.get('{PIN}'),"
              "os.environ.get('HERMES_SYNC_YAML_PATH'),os.environ.get('HERMES_SYNC_REPO'),sys.argv]))\n").encode()
    runner.write_bytes(source)
    monkeypatch.setattr(waiter, "updater_path", lambda: runner)
    original = waiter.attested_source
    def replace_after_read():
        data = original()
        runner.write_text("raise AssertionError('reopened path')")
        return data
    monkeypatch.setattr(waiter, "attested_source", replace_after_read)
    monkeypatch.setenv(PIN, hashlib.sha256(source).hexdigest())
    monkeypatch.setenv("HERMES_SYNC_YAML_PATH", "/untrusted")
    monkeypatch.setenv("HERMES_SYNC_REPO", "/untrusted")
    monkeypatch.setattr(sys, "argv", ["waiter.py", "--update"])
    waiter.main()
    assert json.loads(output.read_text()) == [hashlib.sha256(source).hexdigest(), None, None, [str(runner), "core"]]


def test_runner_parent_chain_refusal(tmp_path, monkeypatch):
    parent = tmp_path / "runner-dir"
    parent.mkdir()
    runner = parent / "runner"
    runner.write_bytes(b"pass\n")
    parent.chmod(0o775)
    monkeypatch.setattr(waiter, "updater_path", lambda: runner)
    with pytest.raises(ValueError, match="permissions"):
        waiter.attested_source()


def test_state_parent_replaced_during_open_keeps_checked_bytes(tmp_path, monkeypatch):
    parent = tmp_path / "safe"
    parent.mkdir()
    path = parent / "state.json"
    path.write_text('{"safe": true}')
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "state.json").write_text('{"unsafe": true}')
    original = os.open
    swapped = []
    def racing(name, flags, *args, **kwargs):
        if Path(name).name == "state.json" and not swapped:
            parent.rename(tmp_path / "old-safe")
            parent.symlink_to(bad, target_is_directory=True)
            swapped.append(True)
        return original(name, flags, *args, **kwargs)
    monkeypatch.setattr(os, "open", racing)
    assert core._read_state(path) == {"safe": True}
    assert swapped, "must exercise descriptor-relative final open"


def test_lexical_alias_cannot_hide_writable_parent(tmp_path, monkeypatch):
    safe = tmp_path / "safe-target"
    safe.mkdir()
    (safe / "runner").write_bytes(b"pass\n")
    alias = tmp_path / "writable-alias"
    alias.mkdir()
    (alias / "link").symlink_to(safe, target_is_directory=True)
    alias.chmod(0o775)
    monkeypatch.setattr(waiter, "updater_path", lambda: alias / "link/runner")
    with pytest.raises(ValueError, match="permissions"):
        waiter.attested_source()


def test_trusted_parent_alias_control(tmp_path, monkeypatch):
    safe = tmp_path / "safe-target"
    safe.mkdir()
    (safe / "runner").write_bytes(b"pass\n")
    alias = tmp_path / "link"
    alias.symlink_to(safe, target_is_directory=True)
    monkeypatch.setattr(waiter, "updater_path", lambda: alias / "runner")
    assert waiter.attested_source() == b"pass\n"


def test_suite_effect_fence_before_collection_is_active(tmp_path):
    import socket
    import sqlite3
    import subprocess
    with pytest.raises(AssertionError, match="external effect"):
        with socket.socket() as client:
            client.connect(("127.0.0.1", 9))
    with pytest.raises(AssertionError, match="SQL outside"):
        sqlite3.connect(str(tmp_path.parent / "outside.db"))
    with pytest.raises(AssertionError, match="unfenced child"):
        subprocess.run(["/usr/bin/true"], check=True)


@pytest.mark.parametrize("kind", ["state", "runner", "app"])
def test_symlink_loop_fails_closed_on_supported_pythons(tmp_path, monkeypatch, kind):
    loop = tmp_path / "loop"
    loop.symlink_to(loop, target_is_directory=True)
    if kind == "state":
        assert core._read_state(loop / "state.json") == {}
    elif kind == "runner":
        monkeypatch.setattr(core.waiter, "updater_path", lambda: loop / "runner")
        assert core._waiter_available() is False
    else:
        assert core.custody.is_contained_app_path(loop / "Hermes.app", tmp_path) is False


def test_umask_002_is_not_a_mode_adapter(tmp_path):
    previous = os.umask(0o002)
    try:
        parent = tmp_path / "group-writable"
        parent.mkdir()
        path = parent / "state.json"
        path.write_text('{"unsafe": true}')
        assert parent.stat().st_mode & 0o022
        assert path.stat().st_mode & 0o022
        assert core._read_state(path) == {}
    finally:
        os.umask(previous)
