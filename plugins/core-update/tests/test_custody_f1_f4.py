"""F1–F4 custody regression suite for core-update plugin (SQLite connect denied)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import _sqlite3
import sys

import pytest

# Card 4 test fence: deny both sqlite3.connect and _sqlite3.connect before product imports.
_ORIG_SQLITE_CONNECT = sqlite3.connect
_ORIG_CSQLITE_CONNECT = _sqlite3.connect


def _deny_sql(*args, **kwargs):
    raise AssertionError("SQL is forbidden in core-update custody tests")


def _load(name: str, filename: str):
    path = Path(__file__).resolve().parents[1] / filename
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sqlite3.connect = _deny_sql
_sqlite3.connect = _deny_sql
try:
    custody = _load("cu_custody_f1_f4", "custody.py")
    waiter = _load("cu_waiter_f1_f4", "waiter.py")
    core = _load("cu_core_f1_f4", "core.py")
finally:
    sqlite3.connect = _ORIG_SQLITE_CONNECT
    _sqlite3.connect = _ORIG_CSQLITE_CONNECT


@pytest.fixture(autouse=True)
def sql_fence(monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", _deny_sql)
    monkeypatch.setattr(_sqlite3, "connect", _deny_sql)


def _git_stub(running: str, ahead: str):
    def git(root, *args):
        if args == ("rev-parse", "HEAD"):
            return running
        if args[0] == "rev-list":
            return "1"
        return ""
    return git


# --- F1: Snapshot binding, parent-chain checks, -I retention, honest wording ---


def test_f1_snapshot_binding_rejects_modified_bytes_across_reexec(tmp_path, monkeypatch):
    runner = tmp_path / "safe" / "hermes-sync"
    runner.parent.mkdir(mode=0o700)
    original = b"print('v1')\n"
    runner.write_bytes(original)
    runner.chmod(0o600)
    monkeypatch.setattr(waiter, "updater_path", lambda: runner)
    monkeypatch.delenv(custody.SNAPSHOT_SHA_ENV, raising=False)

    data, digest = waiter.checked_snapshot_source()
    assert data == original
    assert digest == hashlib.sha256(original).hexdigest()

    # Mutate file on disk while inherited pin still expects original digest -> MUST reject.
    monkeypatch.setenv(custody.SNAPSHOT_SHA_ENV, digest)
    runner.write_bytes(b"print('tampered')\n")
    runner.chmod(0o600)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        waiter.checked_snapshot_source()


def test_f1_rejects_writable_parent_directory(tmp_path, monkeypatch):
    bad_parent = tmp_path / "writable_parent"
    bad_parent.mkdir(mode=0o700)
    runner = bad_parent / "hermes-sync"
    runner.write_bytes(b"# safe file\n")
    runner.chmod(0o600)
    bad_parent.chmod(0o777)
    monkeypatch.setattr(waiter, "updater_path", lambda: runner)
    monkeypatch.delenv(custody.SNAPSHOT_SHA_ENV, raising=False)
    try:
        with pytest.raises(ValueError, match="writable parent"):
            waiter.checked_snapshot_source()
    finally:
        bad_parent.chmod(0o700)


def test_f1_main_exports_snapshot_sha_and_scrubs_untrusted_env(tmp_path, monkeypatch):
    runner = tmp_path / "safe" / "hermes-sync"
    runner.parent.mkdir(mode=0o700)
    out = tmp_path / "safe" / "capture.json"
    code = (
        "import json, os\n"
        f"open({str(out)!r}, 'w').write(json.dumps({{"
        f"'sha': os.environ.get({custody.SNAPSHOT_SHA_ENV!r}), "
        "'yaml_path': os.environ.get('HERMES_SYNC_YAML_PATH'), "
        "'sync_repo': os.environ.get('HERMES_SYNC_REPO')"
        "}))\n"
    ).encode()
    runner.write_bytes(code)
    runner.chmod(0o600)
    monkeypatch.setattr(waiter, "updater_path", lambda: runner)
    monkeypatch.delenv(custody.SNAPSHOT_SHA_ENV, raising=False)
    monkeypatch.setenv("HERMES_SYNC_YAML_PATH", "/tmp/evil")
    monkeypatch.setenv("HERMES_SYNC_REPO", "/tmp/evil-repo")
    monkeypatch.setattr(sys, "argv", ["waiter.py"])
    try:
        waiter.main()
    finally:
        os.environ.pop(custody.SNAPSHOT_SHA_ENV, None)
        os.environ.pop(custody.SNAPSHOT_PATH_ENV, None)
    captured = json.loads(out.read_text())
    assert captured["sha"] == hashlib.sha256(code).hexdigest()
    assert captured["yaml_path"] is None
    assert captured["sync_repo"] is None


def test_f1_managed_waiter_python_retains_isolated_flag_on_every_branch(tmp_path):
    # Fallback branch (no managed venv) keeps -I.
    cmd_fallback = custody.managed_waiter_python(tmp_path)
    assert cmd_fallback == ["/usr/bin/python3", "-I"]

    # Managed parser-equipped runtime branch keeps -I.
    py = tmp_path / "hermes-agent" / ".venv" / "bin" / "python3"
    py.parent.mkdir(parents=True)
    py.write_text("#!/bin/sh\n")
    py.chmod(0o700)
    cmd_managed = custody.managed_waiter_python(tmp_path)
    assert cmd_managed == [str(py), "-I"]

    # World-writable managed python is rejected and falls back cleanly with -I.
    py.chmod(0o777)
    assert custody.managed_waiter_python(tmp_path) == ["/usr/bin/python3", "-I"]


def test_f1_removes_untrue_attested_wording_in_user_facing_reason(tmp_path, monkeypatch):
    home = tmp_path / "home"
    cu = home / "cache/core-update"
    app = cu / "stage/Hermes.app"
    app.mkdir(parents=True)
    app.chmod(0o700)
    st = cu / "state.json"
    st.write_text(json.dumps({"status": "ready", "sha": "b" * 40, "app_path": str(app)}))
    st.chmod(0o600)
    monkeypatch.setattr(core.waiter, "attested_source", lambda: (_ for _ in ()).throw(ValueError("bad")))
    res = core.status(home, checkout=home, git=_git_stub("a" * 40, "b" * 40))
    assert res["can_restart"] is False
    assert "attested" not in (res["reason"] or "").lower()
    assert "custody" in (res["reason"] or "").lower()


# --- F2: Helper loading rejects env/checkout/writable/unpinned paths ---


def test_f2_helper_requires_runner_dir_safe_mode_and_content_pin(tmp_path):
    rdir = tmp_path / "runner"
    rdir.mkdir(mode=0o700)
    helper = rdir / "placement_evidence.py"
    body = b"def helper(): return 'ok'\n"
    helper.write_bytes(body)
    helper.chmod(0o600)
    pin = hashlib.sha256(body).hexdigest()

    # Healthy control
    assert custody.load_checked_sibling_helper(rdir, "placement_evidence.py", expected_sha=pin) == body

    # Rejects path traversal / external checkout path
    with pytest.raises(ValueError, match="single path segment"):
        custody.load_checked_sibling_helper(rdir, "../evil.py", expected_sha=pin)

    # Rejects wrong hash
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        custody.load_checked_sibling_helper(rdir, "placement_evidence.py", expected_sha="0" * 64)

    # Rejects world-writable sibling
    helper.chmod(0o666)
    with pytest.raises(ValueError, match="permissions"):
        custody.load_checked_sibling_helper(rdir, "placement_evidence.py", expected_sha=pin)


# --- F3: Parser cache yaml-runtime.json custody and managed-root containment ---


def test_f3_yaml_runtime_cache_enforces_custody_managed_root_and_env_boundary(tmp_path):
    managed = tmp_path / "managed"
    managed.mkdir(mode=0o700)
    interp = managed / "bin" / "python3"
    interp.parent.mkdir(mode=0o700)
    interp.write_bytes(b"#!/bin/sh\n")
    interp.chmod(0o700)
    site = managed / "site-packages"
    site.mkdir(mode=0o700)

    cache = tmp_path / "yaml-runtime.json"
    cache.write_text(json.dumps({"interpreter": str(interp), "import_roots": [str(site)]}))
    cache.chmod(0o600)

    # Healthy control
    ok = custody.read_checked_yaml_runtime(cache, managed_root=managed, inherited_env={})
    assert ok == {"interpreter": str(interp.resolve()), "import_roots": [str(site.resolve())]}

    # Rejects inherited HERMES_SYNC_YAML_PATH without verified reexec token
    assert custody.read_checked_yaml_runtime(
        cache, managed_root=managed, inherited_env={"HERMES_SYNC_YAML_PATH": "/tmp/evil"}
    ) is None

    # Rejects world-writable cache file (0666)
    cache.chmod(0o666)
    assert custody.read_checked_yaml_runtime(cache, managed_root=managed, inherited_env={}) is None
    cache.chmod(0o600)

    # Rejects symlinked cache file
    real_cache = tmp_path / "real-cache.json"
    cache.rename(real_cache)
    cache.symlink_to(real_cache)
    assert custody.read_checked_yaml_runtime(cache, managed_root=managed, inherited_env={}) is None
    cache.unlink()

    # Rejects external interpreter outside managed_root
    outside_py = tmp_path / "evil-python"
    outside_py.write_bytes(b"#!/bin/sh\n")
    outside_py.chmod(0o700)
    cache.write_text(json.dumps({"interpreter": str(outside_py), "import_roots": [str(site)]}))
    cache.chmod(0o600)
    assert custody.read_checked_yaml_runtime(cache, managed_root=managed, inherited_env={}) is None

    # Rejects external import root outside managed_root
    outside_root = tmp_path / "evil-root"
    outside_root.mkdir(mode=0o700)
    cache.write_text(json.dumps({"interpreter": str(interp), "import_roots": [str(outside_root)]}))
    cache.chmod(0o600)
    assert custody.read_checked_yaml_runtime(cache, managed_root=managed, inherited_env={}) is None


# --- F4: Staged app_path containment + checked reads ---


def test_f4_app_path_containment_allows_stage_and_sha40_builds_and_rejects_escapes(tmp_path):
    cu = tmp_path / "home" / "cache" / "core-update"
    stage_app = cu / "stage" / "Hermes.app"
    stage_app.mkdir(parents=True)
    stage_app.chmod(0o700)
    sha40 = "a" * 40
    build_app = cu / "builds" / sha40 / "Hermes.app"
    build_app.mkdir(parents=True)
    build_app.chmod(0o700)

    # Healthy controls
    assert custody.is_contained_app_path(stage_app, cu) is True
    assert custody.is_contained_app_path(cu / "stage", cu) is True
    assert custody.is_contained_app_path(build_app, cu) is True
    assert custody.is_contained_app_path(cu / "builds" / sha40, cu) is True

    # Rejects outside path
    outside = tmp_path / "Hermes.app"
    outside.mkdir(mode=0o700)
    assert custody.is_contained_app_path(outside, cu) is False

    # Rejects non-sha40 builds subdirectory
    bad_build = cu / "builds" / "not-a-sha" / "Hermes.app"
    bad_build.mkdir(parents=True)
    bad_build.chmod(0o700)
    assert custody.is_contained_app_path(bad_build, cu) is False

    # Rejects symlink inside stage pointing outside
    sym = cu / "stage" / "Sym.app"
    sym.symlink_to(outside)
    assert custody.is_contained_app_path(sym, cu) is False

    # Rejects world-writable staged app
    stage_app.chmod(0o777)
    assert custody.is_contained_app_path(stage_app, cu) is False
    stage_app.chmod(0o700)


def test_f4_core_status_rejects_writable_state_and_outside_app_path(tmp_path, monkeypatch):
    home = tmp_path / "home"
    cu = home / "cache" / "core-update"
    cu.mkdir(parents=True)
    outside = tmp_path / "Evil.app"
    outside.mkdir(mode=0o700)
    monkeypatch.setattr(core.waiter, "attested_source", lambda: b"# fixture\n")

    st = cu / "state.json"
    st.write_text(json.dumps({"status": "ready", "sha": "b" * 40, "app_path": str(outside)}))
    st.chmod(0o600)
    assert core.status(home, checkout=home, git=_git_stub("a" * 40, "b" * 40))["state"] == "idle"

    # Healthy staged app succeeds, then 0666 state.json is refused.
    stage_app = cu / "stage" / "Hermes.app"
    stage_app.mkdir(parents=True)
    stage_app.chmod(0o700)
    st.write_text(json.dumps({"status": "ready", "sha": "b" * 40, "app_path": str(stage_app)}))
    st.chmod(0o600)
    assert core.status(home, checkout=home, git=_git_stub("a" * 40, "b" * 40))["state"] == "ready"
    st.chmod(0o666)
    assert core.status(home, checkout=home, git=_git_stub("a" * 40, "b" * 40))["state"] == "idle"
