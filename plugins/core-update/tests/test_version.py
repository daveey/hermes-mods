"""Hub update contract against disposable Git and the real core force writer."""
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace

import pytest

BASE = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location("test_hub_" + name, BASE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=fixture", "-c",
                           "user.email=fixture@example.com", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def test_version_returns_only_running_to_target_newest_first(tmp_path, monkeypatch):
    force = pytest.importorskip("hermes_cli.core_update_force")
    progress = pytest.importorskip("hermes_cli.core_update_progress")
    module = load("version")
    core = load("core")
    monkeypatch.setattr(module, "_core", lambda: core)
    monkeypatch.setattr(force, "running_turn_count", lambda root: 2)
    monkeypatch.setattr(force, "read_force_request", lambda root: None)
    monkeypatch.setattr(progress, "read_progress", lambda: {"state": "blocked", "waiting_on": ["drain cooldown"]})
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "--allow-empty", "-qm", "running")
    running = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "commit", "--allow-empty", "-qm", "first change")
    first = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "commit", "--allow-empty", "-qm", "newest change")
    target = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", target)
    git(tmp_path, "checkout", "--detach", running)
    home = tmp_path / "home"
    result = module.view(home, tmp_path)
    assert result["running"] == running and result["target"] == target
    assert [c["sha"] for c in result["changes"]] == [target, first]
    assert [c["subject"] for c in result["changes"]] == ["newest change", "first change"]
    assert all(set(c) == {"sha", "subject", "at"} and "T" in c["at"] for c in result["changes"])
    assert result["running_turns"] == 2
    assert result["deferral_reason"] == "drain cooldown"


@pytest.fixture
def desktop_update(tmp_path, monkeypatch):
    force = pytest.importorskip("hermes_cli.core_update_force")
    progress = pytest.importorskip("hermes_cli.core_update_progress")

    module, core = load("version"), load("core")
    monkeypatch.setattr(module, "_core", lambda: core)
    monkeypatch.setattr(force, "running_turn_count", lambda root: 0)
    monkeypatch.setattr(force, "read_force_request", lambda root: None)
    monkeypatch.setattr(progress, "read_progress", lambda: None)
    monkeypatch.setenv("HERMES_MODS_NO_POOL_SUMMARY", "1")
    git(tmp_path, "init", "-q")
    desktop = tmp_path / "apps/desktop/src/a.ts"
    desktop.parent.mkdir(parents=True)
    desktop.write_text("export const quota = 'setup'\n")
    git(tmp_path, "add", "apps/desktop/src/a.ts")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    desktop.write_text("export const quota = 'exhaustion'\n")
    git(tmp_path, "add", "apps/desktop/src/a.ts")
    git(tmp_path, "commit", "-qm", "fix(desktop): a subscription-quota wall is exhaustion, not first-run setup")
    app_fix = git(tmp_path, "rev-parse", "HEAD")
    backend = tmp_path / "src/b.py"
    backend.parent.mkdir()
    backend.write_text("ready = True\n")
    git(tmp_path, "add", "src/b.py")
    git(tmp_path, "commit", "-qm", "chore(gateway): backend only tweak")
    target = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", target)
    git(tmp_path, "checkout", "--detach", target)
    stamp = tmp_path / "apps/desktop/release/mac-arm64/Hermes.app/Contents/Resources/install-stamp.json"
    stamp.parent.mkdir(parents=True)
    stamp.write_text(json.dumps({"commit": base}))
    return SimpleNamespace(module=module, core=core, root=tmp_path, home=tmp_path / "home",
                           desktop=desktop, stamp=stamp, base=base, app_fix=app_fix, target=target)


def test_version_lists_app_changes_when_only_desktop_swap_is_pending(desktop_update):
    f = desktop_update
    result = f.module.view(f.home, f.root)
    assert result["running"] == result["target"] == f.target
    assert result["changes"] == [] and result["commits"] == 0
    assert result["desktop_swap_pending"] is True
    assert [c["sha"] for c in result["app_changes"]] == [f.app_fix]
    assert all(set(c) == {"sha", "subject", "at"} and "T" in c["at"] for c in result["app_changes"])
    assert result["version_status"] == "1 app change ready · restarts Desktop to finish"
    bullets = result["summary"]["bullets"]
    assert bullets and bullets != ["Finishes updating the Hermes Desktop app when it restarts"]
    assert result["summary"]["commit_count"] == 1
    assert not any(re.search(r"[0-9a-f]{7,}", bullet) for bullet in bullets)
    assert not any(c["subject"] in bullet for c in result["app_changes"] for bullet in bullets)


@pytest.mark.parametrize("commits,app_changes,swap,expected", [
    (0, 1, True, "1 app change ready · restarts Desktop to finish"),
    (0, 3, True, "3 app changes ready · restarts Desktop to finish"),
    (1, 2, True, "3 changes ready · restarts Desktop when ready"),
    (2, 1, False, "3 changes ready · no app restart needed"),
    (0, 0, True, "App update ready · restarts Desktop to finish"),
    (1, 0, False, "1 change ready · no app restart needed"),
])
def test_version_status_copy_counts_app_changes(commits, app_changes, swap, expected):
    module = load("version")
    assert module._version_status_copy(
        commits=commits, app_changes=app_changes, running="a" * 40,
        applied="a" * 40, target="b" * 40, desktop_swap_pending=swap,
    ) == expected


@pytest.mark.parametrize("commits,app_changes,state,expected", [
    (0, 2, "building", "2 app changes · building the app update"),
    (0, 1, "building", "1 app change · building the app update"),
    (0, 0, "building", "Building the app update"),
    (0, 2, "failed", "2 app changes · app build failed, retries automatically"),
    (0, 0, "failed", "App build failed, retries automatically"),
    (0, 2, "ready", "2 app changes ready · restarts Desktop to finish"),
    (3, 0, "building", "3 changes ready · restarts Desktop when ready"),
])
def test_version_status_copy_never_calls_an_unbuilt_app_update_ready(commits, app_changes, state, expected):
    module = load("version")
    assert module._version_status_copy(
        commits=commits, app_changes=app_changes, running="a" * 40, applied="a" * 40,
        target="b" * 40, desktop_swap_pending=True, state=state,
    ) == expected


@pytest.mark.parametrize("record,state,expected", [
    ({"status": "building", "pid": os.getpid()}, "building", "1 app change · building the app update"),
    ({"status": "failed", "error": "codesign failed"}, "failed",
     "1 app change · app build failed, retries automatically"),
])
def test_version_never_calls_an_unbuilt_app_update_ready_end_to_end(desktop_update, record, state, expected):
    # The real Mac panel read "2 app changes ready" above "Building Desktop app update" while
    # the app was still compiling (2026-11-28 21:34 PST, card t_01a224a3eccbc50f).
    f = desktop_update
    state_file = f.core.state_dir(f.home) / "state.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps({**record, "sha": f.target,
                                      "updated_at": datetime.now(timezone.utc).isoformat()}))
    state_file.chmod(0o600)
    result = f.module.view(f.home, f.root)
    assert result["state"] == state and result["desktop_swap_pending"] is True
    assert result["version_status"] == expected
    assert "ready" not in result["version_status"]


@pytest.mark.parametrize("installed,swap", [("app_fix", False), ("base", True)])
def test_version_offers_desktop_restart_only_for_an_app_swap_end_to_end(desktop_update, monkeypatch, installed, swap):
    # The live Mac panel (2026-11-30) read "1 change ready · no app restart needed" above "Waiting for
    # Hermes Desktop to restart · Ready to swap in the new app build [Restart now]": the re-armed
    # quit-waiter alone produced the row while the update was backend-only.
    import sys

    f = desktop_update
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(f.core, "_waiter_available", lambda: True)
    git(f.root, "checkout", "-q", "--detach", f.app_fix)
    f.stamp.write_text(json.dumps({"commit": getattr(f, installed)}))
    directory = f.core.state_dir(f.home)
    app = directory / "stage/Hermes.app"
    app.mkdir(parents=True)
    for name, body in (("state.json", {"status": "ready", "sha": f.target, "app_path": str(app),
                                        "updated_at": datetime.now(timezone.utc).isoformat()}),
                       ("waiter.json", {"pid": os.getpid(), "state": "waiting"})):
        (directory / name).write_text(json.dumps(body))
        (directory / name).chmod(0o600)
    result = f.module.view(f.home, f.root)
    assert result["state"] == "ready" and result["can_restart"] and result["commits"] == 1
    assert result["desktop_swap_pending"] is swap
    assert any(b["kind"] == "desktop" for b in result["blockers"]) is swap
    assert any(b.get("action") == "restart" for b in result["blockers"]) is swap
    if not swap:
        assert result["version_status"] == "1 change ready · no app restart needed"
        assert "restart" not in (result["human_deferral"] or "").lower()


def test_version_status_copy_retains_default_app_change_count():
    module = load("version")
    assert module._version_status_copy(
        commits=0, running="a" * 40, applied="a" * 40, target="a" * 40,
        desktop_swap_pending=True,
    ) == "App update ready · restarts Desktop to finish"


@pytest.mark.parametrize("raw_stamp", [
    "not JSON", "[]", "{}", '{"commit": null}', '{"commit": 123}',
    '{"commit": []}', '{"commit": {}}', json.dumps({"commit": "a" * 39}),
    json.dumps({"commit": "g" * 40}), json.dumps({"commit": "f" * 40}),
])
def test_version_skips_bad_app_stamp_without_raising(desktop_update, raw_stamp):
    f = desktop_update
    f.stamp.write_text(raw_stamp)
    result = f.module.view(f.home, f.root)
    assert result["changes"] == [] and result["commits"] == 0
    assert result["app_changes"] == []


@pytest.mark.parametrize("stamp_kind", ["current", "equivalent_inputs", "unrelated"])
def test_version_skips_app_stamps_that_do_not_describe_incoming_changes(desktop_update, stamp_kind):
    f = desktop_update
    commit = f.target if stamp_kind == "current" else f.app_fix
    if stamp_kind == "unrelated":
        commit = git(f.root, "commit-tree", f"{f.target}^{{tree}}", "-m", "unrelated installation")
    f.stamp.write_text(json.dumps({"commit": commit}))
    result = f.module.view(f.home, f.root)
    assert result["app_changes"] == []


@pytest.mark.parametrize("backend_pending", [False, True])
def test_version_unions_app_changes_newest_first_without_backend_duplicates(desktop_update, monkeypatch, backend_pending):
    f = desktop_update
    app_fixes = [f.app_fix]
    for n in (2, 3):
        f.desktop.write_text(f"export const quota = 'exhaustion-{n}'\n")
        git(f.root, "add", "apps/desktop/src/a.ts")
        git(f.root, "commit", "-qm", f"fix(desktop): restore app interaction {n}", "-m", f"App change body {n}")
        app_fixes.append(git(f.root, "rev-parse", "HEAD"))
    git(f.root, "commit", "--allow-empty", "-qm", "chore(gateway): latest backend maintenance")
    target = git(f.root, "rev-parse", "HEAD")
    git(f.root, "update-ref", "refs/remotes/origin/main", target)
    git(f.root, "checkout", "--detach", app_fixes[1] if backend_pending else target)
    # Read a newer stamp first; repeated older stamps must add no duplicate commits.
    f.stamp.write_text(json.dumps({"commit": f.app_fix}))
    for arch in ("mac-x64", "mac-x64-copy"):
        stamp = f.root / f"apps/desktop/release/{arch}/Hermes.app/Contents/Resources/install-stamp.json"
        stamp.parent.mkdir(parents=True)
        stamp.write_text(json.dumps({"commit": f.base}))
    summary = f.module._summary()
    build_summary = summary.build_summary
    captured = []

    def capture_summary(*args, **kwargs):
        captured.extend(kwargs["commits"])
        return build_summary(*args, **kwargs)

    monkeypatch.setattr(summary, "build_summary", capture_summary)
    monkeypatch.setattr(f.module, "_summary", lambda: summary)
    result = f.module.view(f.home, f.root)
    expected_app = list(reversed(app_fixes[:2] if backend_pending else app_fixes))
    assert [c["sha"] for c in result["app_changes"]] == expected_app
    assert result["commits"] == (2 if backend_pending else 0)
    expected_summary = ([target, app_fixes[2]] if backend_pending else []) + expected_app
    assert [c["sha"] for c in captured] == expected_summary
    assert len(captured) == len({c["sha"] for c in captured})
    assert next(c for c in captured if c["sha"] == app_fixes[1])["body"].strip() == "App change body 2"
    assert result["summary"]["commit_count"] == len(expected_summary)


def test_update_writes_standard_force_even_without_pending_build(tmp_path, monkeypatch):
    force = pytest.importorskip("hermes_cli.core_update_force")
    module = load("version")
    core = load("core")
    monkeypatch.setattr(core.waiter, "attested_source", lambda: b"fixture")
    monkeypatch.setattr(module, "_core", lambda: core)
    profile = tmp_path / "profiles/work"
    calls = []
    result = module.update_now(profile, popen=lambda *a, **kw: calls.append((a, kw)))
    assert result["ok"]
    assert force.read_force_request(tmp_path)["by"] == "hub panel"
    assert not (profile / "core-update/force-request").exists()
    assert len(calls) == 1 and calls[0][1]["start_new_session"]
    assert calls[0][0][0][-1] == str(BASE / "update.py")
    assert calls[0][1]["env"]["HERMES_HOME"] == str(tmp_path)


def test_unattested_updater_writes_no_force_and_spawns_nothing(tmp_path, monkeypatch):
    module = load("version")
    core = load("core")
    def refuse():
        raise ValueError("unsafe updater")
    monkeypatch.setattr(core.waiter, "attested_source", refuse)
    monkeypatch.setattr(module, "_core", lambda: core)
    with pytest.raises(ValueError, match="unsafe updater"):
        module.update_now(tmp_path, popen=lambda *a, **kw: pytest.fail("spawned"))
    assert not (tmp_path / "core-update/force-request").exists()


@pytest.mark.parametrize("pending,state,can_restart,expected", [
    (True, "ready", True, True), (False, "ready", True, False),
    (None, "ready", True, False), (True, "building", False, False),
    (True, "ready", False, False),
])
def test_quit_only_for_ready_changed_bundle(pending, state, can_restart, expected):
    module = load("update")
    core = SimpleNamespace(running_checkout=lambda: Path("fixture"), _git=lambda *a: "a" * 40,
                           _desktop_swap_pending=lambda *a: pending)
    assert bool(module.needs_quit(core, {"state": state, "can_restart": can_restart, "sha": "a" * 40})) is expected


@pytest.mark.parametrize("swap", [True, False, None])
def test_monitor_runs_attested_update_and_only_restarts_for_swap(tmp_path, monkeypatch, swap):
    module = load("update")
    core = load("core")
    monkeypatch.setattr(core, "hermes_home", lambda: tmp_path)
    monkeypatch.setattr(core, "running_checkout", lambda: tmp_path / "checkout")
    monkeypatch.setattr(core, "_git", lambda *a: "a" * 40)
    monkeypatch.setattr(core, "_desktop_swap_pending", lambda *a: swap)
    monkeypatch.setattr(core, "status", lambda: {"state": "ready", "can_restart": True,
                                               "sha": "a" * 40, "running": "b" * 40})
    restarts = []
    monkeypatch.setattr(core, "restart", lambda: restarts.append(True) or {"ok": True})
    runs = []
    module.monitor(core, run=lambda argv, **kw: runs.append(argv),
                   wait=lambda _: pytest.fail("unexpected wait"))
    assert len(runs) == 1 and runs[0][-1] == "--update"
    assert restarts == ([True] if swap else [])
    result = json.loads((core.state_dir(tmp_path) / "hub-update.json").read_text())
    assert result["phase"] == ("restarting" if swap else "updated")


def test_monitor_publishes_actual_runner_failure(tmp_path, monkeypatch):
    module = load("update")
    core = load("core")
    monkeypatch.setattr(core, "hermes_home", lambda: tmp_path)
    def refuse(*a, **kw):
        raise RuntimeError("attested updater refused")
    module.monitor(core, run=refuse)
    result = json.loads((core.state_dir(tmp_path) / "hub-update.json").read_text())
    assert result["phase"] == "failed" and result["reason"] == "attested updater refused"


def test_reopen_reconciles_swap_and_dead_monitor(tmp_path, monkeypatch):
    force = pytest.importorskip("hermes_cli.core_update_force")
    progress = pytest.importorskip("hermes_cli.core_update_progress")
    fingerprint = pytest.importorskip("hermes_cli.git_fingerprint")
    module = load("version")
    core = load("core")
    monkeypatch.setattr(module, "_core", lambda: core)
    target = "a" * 40
    def status(home, root):
        assert home == tmp_path
        return {"running": target, "state": "idle"}
    monkeypatch.setattr(core, "status", status)
    monkeypatch.setattr(core, "_git", lambda *args: target if args[-1] in ("HEAD", "origin/main") else "")
    monkeypatch.setattr(core, "_desktop_swap_pending", lambda *args: False)
    monkeypatch.setattr(fingerprint, "process_boot_fingerprint", lambda root: "fixture:" + target)
    monkeypatch.setattr(force, "read_force_request", lambda home: None)
    monkeypatch.setattr(force, "running_turn_count", lambda home: 0)
    monkeypatch.setattr(progress, "read_progress", lambda: None)
    directory = core.state_dir(tmp_path)
    directory.mkdir(parents=True)
    for phase in ("restarting", "updating"):
        (directory / "hub-update.json").write_text(json.dumps({"phase": phase, "target": target, "requested_at": 1}))
        result = module.view(tmp_path / "profiles/work", tmp_path / "checkout")
        assert result["operation"]["phase"] == "updated"
        assert result["operation"]["sha"] == target
        rendered = subprocess.run(["node", str(BASE / "tests/reopen.mjs"), json.dumps(result)],
                                  check=True, capture_output=True, text=True, timeout=20)
        assert rendered.stdout.strip() == "Updated"
        assert target[:8] not in rendered.stdout
    (directory / "hub-update.json").write_text(json.dumps({"phase": "updating", "target": "b" * 40}))
    result = module.view(tmp_path, tmp_path / "checkout")
    assert result["operation"]["phase"] == "deferred"
    assert "stopped" in result["operation"]["reason"]


@pytest.mark.parametrize("case", ["expired", "removed_expired", "building", "timeout", "restart_refused"])
def test_monitor_terminal_boundaries(tmp_path, monkeypatch, case):
    module, core = load("update"), load("core")
    monkeypatch.setattr(core, "hermes_home", lambda: tmp_path)
    monkeypatch.setattr(core, "running_checkout", lambda: tmp_path)
    monkeypatch.setattr(core, "_git", lambda *args: "a" * 40)
    monkeypatch.setattr(core, "_desktop_swap_pending", lambda *args: case == "restart_refused")
    monkeypatch.setattr(core, "status", lambda: {"state": "building" if case == "building" else "ready",
                                               "can_restart": True, "sha": "a" * 40, "running": "b" * 40})
    monkeypatch.setattr(core, "restart", lambda: {"ok": False, "reason": "drain cooldown"})
    request = tmp_path / "core-update/force-request"
    request.parent.mkdir()
    request.write_text(json.dumps({"requested_at": 1, "expires_at": 0 if "expired" in case else 10**12}))
    def run(*a, **kw):
        if case in ("removed_expired", "building"):
            request.unlink()
    times = iter([0, 0, 1801])
    module.monitor(core, run=run, wait=lambda _: None, clock=lambda: next(times))
    result = json.loads((core.state_dir(tmp_path) / "hub-update.json").read_text())
    assert result["phase"] == "deferred"
    expected = "expired" if "expired" in case else "cooldown" if case == "restart_refused" else "Timed out"
    assert expected in result["reason"]


def test_quit_rejects_stale_ready_target():
    module = load("update")
    core = SimpleNamespace(running_checkout=lambda: Path("fixture"), _git=lambda *a: "b" * 40,
                           _desktop_swap_pending=lambda *a: True)
    assert not module.needs_quit(core, {"state": "ready", "can_restart": True, "sha": "a" * 40})


def test_operation_reconciliation_live_monitor_waiter_and_old_receipts(tmp_path, monkeypatch):
    module, core = load("version"), load("core")
    operation = {"phase": "updating", "target": "a" * 40}
    monkeypatch.setattr(module, "monitor_alive", lambda directory: True)
    assert module.reconcile_operation(core, operation, {}, tmp_path) == operation
    monkeypatch.setattr(module, "monitor_alive", lambda directory: False)
    monkeypatch.setattr(core, "_pid_alive", lambda pid: pid == 123)
    (tmp_path / "waiter.json").write_text(json.dumps({"state": "draining", "pid": 123}))
    assert module.reconcile_operation(core, operation, {}, tmp_path) == operation
    (tmp_path / "waiter.json").write_text(json.dumps({"state": "done", "pid": 123}))
    assert module.reconcile_operation(core, operation, {}, tmp_path)["phase"] == "deferred"
    assert module.reconcile_operation(core, {"phase": "failed", "finished_at": 1}, {}, tmp_path) == {}
    assert module.reconcile_operation(core, {**operation, "expires_at": 1}, {}, tmp_path) == {}


@pytest.mark.parametrize("blocker", ["swap", "unknown_swap", "force", "progress", "different_checkout"])
def test_completion_requires_every_settled_identity_guard(tmp_path, monkeypatch, blocker):
    module, core = load("version"), load("core")
    operation = {"phase": "restarting", "target": "a" * 40}
    result = {"applied": "a" * 40, "desktop_swap_pending": False,
              "force_request": None, "progress": None}
    if blocker == "swap":
        result["desktop_swap_pending"] = True
    elif blocker == "unknown_swap":
        result["desktop_swap_pending"] = None
    elif blocker == "force":
        result["force_request"] = {"requested_at": 1}
    elif blocker == "progress":
        result["progress"] = {"state": "applying"}
    else:
        result["applied"] = "b" * 40
    monkeypatch.setattr(module, "monitor_alive", lambda directory: True)
    assert module.reconcile_operation(core, operation, result, tmp_path) == operation


def test_dead_nonterminal_waiter_cannot_keep_an_operation_active(tmp_path, monkeypatch):
    module, core = load("version"), load("core")
    monkeypatch.setattr(module, "monitor_alive", lambda directory: False)
    monkeypatch.setattr(core, "_pid_alive", lambda pid: False)
    (tmp_path / "waiter.json").write_text(json.dumps({"state": "draining", "pid": 123}))
    result = module.reconcile_operation(core, {"phase": "updating", "target": "a" * 40}, {}, tmp_path)
    assert result["phase"] == "deferred"
    assert "retry Update now" in result["reason"]


def test_monitor_lock_readback(tmp_path):
    import fcntl
    module = load("version")
    assert not module.monitor_alive(tmp_path)
    with (tmp_path / "hub-update.lock").open("w") as lock:
        assert not module.monitor_alive(tmp_path)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert module.monitor_alive(tmp_path)
    assert not module.monitor_alive(tmp_path)


def test_fallback_running_turn_count_reads_mode_ro_and_falls_back_query_only(tmp_path, monkeypatch):
    import sqlite3
    import time

    module = load("version")
    home = tmp_path / "home"
    home.mkdir(parents=True)
    db = home / "state.db"
    c = sqlite3.connect(db)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE session_turn_leases (conversation_id TEXT PRIMARY KEY, holder TEXT, expires_at REAL)")
    c.execute("INSERT INTO session_turn_leases VALUES ('s1', 'turn:1', ?)", (time.time() + 600,))
    c.commit()
    c.close()

    real_connect = sqlite3.connect
    seen = []

    def spy_connect(target, *args, **kwargs):
        seen.append(str(target))
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy_connect)
    assert module._fallback_running_turn_count(home) == 1
    assert seen and seen[0].endswith("?mode=ro")

    seen.clear()

    def fail_ro_connect(target, *args, **kwargs):
        seen.append(str(target))
        if "mode=ro" in str(target):
            raise sqlite3.OperationalError("unable to open database file")
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fail_ro_connect)
    assert module._fallback_running_turn_count(home) == 1
    assert [u.split("?")[-1] for u in seen] == ["mode=ro", "mode=rw"]
