"""Local Hub-panel version view, human impact summary, and blocker controls.

The detached runner uses the existing attested updater, never a command or path
supplied by the browser or state files.
"""
from __future__ import annotations

import fcntl
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

_SIBLING_LOCK = threading.Lock()


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


_sqlite_ro_connect = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "sqlite_ro.py"))["ro_connect"]


def _load_sibling(mod_name: str, filename: str):
    path = Path(__file__).with_name(filename)
    with _SIBLING_LOCK:
        key = f"_core_update_{mod_name}_{int(path.stat().st_mtime_ns)}"
        module = sys.modules.get(key)
        if module is None:
            spec = importlib.util.spec_from_file_location(key, path)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
                module._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
            sys.modules[key] = module
        return module


def _core():
    return _load_sibling("hub_version_core", "core.py")


def _summary():
    return _load_sibling("hub_version_summary", "summary.py")


def _blockers():
    return _load_sibling("hub_version_blockers", "blockers.py")


def installation_root(home):
    return home.parent.parent if home.parent.name == "profiles" else home


def monitor_alive(directory):
    # Read-only lock probe: PID reuse must never keep a dead operation active.
    try:
        with (directory / "hub-update.lock").open("r") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
    except FileNotFoundError:
        pass
    return False


def reconcile_operation(core, operation, result, directory):
    if operation.get("expires_at") and operation["expires_at"] <= time.time():
        return {}
    if operation.get("phase") in ("updating", "restarting"):
        target = operation.get("target")
        applied = result.get("applied")
        if (
            target
            and applied == target
            and result.get("desktop_swap_pending") is False
            and not result.get("force_request")
            and not result.get("progress")
        ):
            return {**operation, "phase": "updated", "sha": applied}
        if not monitor_alive(directory):
            # The swap waiter outlives the monitor and has its own live receipt.
            waiter = core._read_json(directory / "waiter.json")
            if waiter.get("state") not in (None, "done", "exited") and core._pid_alive(waiter.get("pid")):
                return operation
            return {
                **operation,
                "phase": "deferred",
                "reason": "Update monitor stopped; check the installed revision or retry Update now",
            }
    # Terminal results are a short-lived receipt, not a permanent status banner.
    if operation.get("finished_at") and time.time() - operation["finished_at"] > 300:
        return {}
    return operation


def _version_status_copy(
    *,
    commits: int,
    running: str | None,
    applied: str | None,
    target: str | None,
    desktop_swap_pending: bool | None,
    app_changes: int = 0,
    state: str | None = None,
) -> str:
    if commits > 0:
        count = commits + app_changes
        noun = "1 change ready" if count == 1 else f"{count} changes ready"
        if desktop_swap_pending is True:
            return f"{noun} · restarts Desktop when ready"
        return f"{noun} · no app restart needed"
    if desktop_swap_pending is True:
        noun = None
        if app_changes > 0:
            noun = "1 app change" if app_changes == 1 else f"{app_changes} app changes"
        # Only a finished build is "ready": the panel lists "Building Desktop app update" right
        # below this line, and a failed build is retried by the updater (after 2 h or a new head).
        if state == "building":
            return f"{noun} · building the app update" if noun else "Building the app update"
        if state == "failed":
            return (f"{noun} · app build failed, retries automatically" if noun
                    else "App build failed, retries automatically")
        if noun:
            return f"{noun} ready · restarts Desktop to finish"
        return "App update ready · restarts Desktop to finish"
    if running and applied and running != applied and (not target or applied == target):
        return "Update installed · backend refreshes between turns"
    if running and target and running == target:
        return "Up to date"
    return "Status available"


def view(home=None, checkout=None):
    core = _core()
    summary_mod = _summary()
    blockers_mod = _blockers()
    home = home or core.hermes_home()
    inst_root = installation_root(home)
    root = checkout or core.running_checkout()
    result = core.status(inst_root, root)
    result["applied"] = core._git(root, "rev-parse", "HEAD")
    running = result.get("running")
    try:
        from hermes_cli.git_fingerprint import process_boot_fingerprint
        boot = (process_boot_fingerprint(root) or "").rsplit(":", 1)[-1]
    except ImportError:
        boot = ""

    if len(boot) == 40 and all(c in "0123456789abcdef" for c in boot):
        running = result["running"] = boot
    target = result.get("sha")
    # Stale prebuild records must not select an older target. The fetched ref is
    # authoritative when it is a descendant; reads never fetch or mutate Git.
    latest = core._git(root, "rev-parse", "origin/main")
    running_is_ancestor = False
    if latest and running:
        if latest == running or core._git(root, "merge-base", "--is-ancestor", running, latest) is not None:
            target = latest
            running_is_ancestor = True
    result["target"] = target
    result["desktop_swap_pending"] = core._desktop_swap_pending(root, target, core._git) if target else None
    stamps = sorted((root / "apps/desktop/release").glob("*/Hermes.app/Contents/Resources/install-stamp.json"))
    result["desktop_build"] = [core._read_json(p).get("commit") for p in stamps]

    changes = []
    rich_commits = []
    if running and target and running != target and (
        running_is_ancestor or core._git(root, "merge-base", "--is-ancestor", running, target) is not None
    ):
        log = core._git(root, "log", "--date-order", "--format=%H%x1f%s%x1f%cI%x1f%b%x1e", f"{running}..{target}")
        if log is None:
            raise RuntimeError("Could not read update commits")
        for rec in log.split("\x1e"):
            rec = rec.strip("\r\n")
            if not rec:
                continue
            parts = rec.split("\x1f", 3)
            if len(parts) < 3:
                continue
            sha, subject, at = parts[0], parts[1], parts[2]
            body = parts[3] if len(parts) > 3 else ""
            changes.append({"sha": sha, "subject": subject, "at": at})
            rich_commits.append({"sha": sha, "subject": subject, "at": at, "body": body})

    # The running backend may already be current while the installed app is not.
    # Only Desktop build-input commits belong to that outstanding app swap.
    app_rich_by_sha = {}
    backend_shas = {c["sha"] for c in changes}
    seen_stamps = set()
    if target:
        for commit in result["desktop_build"]:
            if (not isinstance(commit, str) or len(commit) != 40
                    or any(ch not in "0123456789abcdef" for ch in commit)
                    or commit == target or commit in seen_stamps):
                continue
            seen_stamps.add(commit)
            if core._git(root, "merge-base", "--is-ancestor", commit, target) is None:
                continue
            if core._git(root, "diff", "--quiet", commit, target, "--", *core.DESKTOP_INPUT_PATHS) is not None:
                continue
            log = core._git(root, "log", "--date-order", "--format=%H%x1f%s%x1f%cI%x1f%b%x1e",
                            f"{commit}..{target}", "--", *core.DESKTOP_INPUT_PATHS)
            if log is None:
                continue
            for rec in log.split("\x1e"):
                rec = rec.strip("\r\n")
                if not rec:
                    continue
                parts = rec.split("\x1f", 3)
                if len(parts) < 3:
                    continue
                sha, subject, at = parts[0], parts[1], parts[2]
                body = parts[3] if len(parts) > 3 else ""
                if sha not in backend_shas:
                    app_rich_by_sha.setdefault(sha, {"sha": sha, "subject": subject, "at": at, "body": body})
    app_rich_commits = sorted(app_rich_by_sha.values(), key=lambda c: c["at"], reverse=True)
    app_changes = [{key: c[key] for key in ("sha", "subject", "at")} for c in app_rich_commits]

    result["changes"] = changes
    result["app_changes"] = app_changes
    result["commits"] = len(changes)
    result["version_status"] = _version_status_copy(
        commits=len(changes),
        app_changes=len(app_changes),
        running=running,
        applied=result.get("applied"),
        target=target,
        desktop_swap_pending=result.get("desktop_swap_pending"),
        state=result.get("state"),
    )

    try:
        from hermes_cli.core_update_force import read_force_request, running_turn_count
    except ImportError:
        read_force_request = _fallback_read_force_request
        running_turn_count = _fallback_running_turn_count
    try:
        from hermes_cli.core_update_progress import read_progress
    except ImportError:
        read_progress = lambda: None

    result["running_turns"] = running_turn_count(inst_root)
    result["force_request"] = read_force_request(inst_root)
    result["progress"] = read_progress()
    directory = core.state_dir(inst_root)
    result["operation"] = reconcile_operation(core, core._read_json(directory / "hub-update.json"), result, directory)
    waiter = core._read_json(directory / "waiter.json")

    reasons = (result["progress"] or {}).get("waiting_on") or []
    if reasons:
        result["deferral_reason"] = "; ".join(reasons)
    if not result["progress"] and waiter.get("state") == "deferred" and core._pid_alive(waiter.get("pid")):
        result["deferral_reason"] = waiter.get("reason")

    blockers = blockers_mod.collect_blockers(
        inst_root,
        progress=result["progress"],
        force_request=result["force_request"],
        status=result,
        waiter=waiter,
    )
    result["blockers"] = blockers
    result["human_deferral"] = blockers_mod.summarize_blockers_text(blockers)

    active_update = bool(
        result["force_request"]
        or (result["progress"] and result["progress"].get("state") in ("draining", "applying", "blocked"))
        or result["operation"].get("phase") in ("updating", "restarting")
    )
    result["summary"] = summary_mod.build_summary(
        inst_root,
        directory,
        running=running,
        target=target,
        commits=rich_commits + app_rich_commits,
        desktop_swap_pending=result.get("desktop_swap_pending"),
        active_update=active_update,
    )
    return result


def _fallback_read_force_request(root):
    import json
    import time
    path = Path(root) / "core-update" / "force-request"
    try:
        body = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    try:
        expires_at = float(body["expires_at"])
        requested_at = float(body["requested_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if expires_at <= time.time():
        return None
    return {
        "version": body.get("version"),
        "requested_at": requested_at,
        "expires_at": expires_at,
        "by": str(body.get("by") or ""),
    }


def _fallback_write_force_request(root, by: str):
    import json
    import time
    import uuid
    path = Path(root) / "core-update" / "force-request"
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    body = {"version": 1, "requested_at": now, "expires_at": now + 1800.0, "by": str(by)}
    tmp = path.with_name(f".force-request.{uuid.uuid4().hex}.tmp")
    tmp.write_text(json.dumps(body) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return body


def _fallback_running_turn_count(root):
    import sqlite3
    import time
    now = time.time()
    base = Path(root)
    homes = [base]
    try:
        homes += sorted(p for p in (base / "profiles").iterdir() if p.is_dir() and not p.name.startswith("."))
    except FileNotFoundError:
        pass
    total = 0
    for home in homes:
        db_path = home / "state.db"
        if not db_path.exists():
            continue
        try:
            conn = _sqlite_ro_connect(db_path, timeout=2.0)
            try:
                row = conn.execute("SELECT COUNT(*) FROM session_turn_leases WHERE expires_at > ?", (now,)).fetchone()
                total += int(row[0] or 0) if row else 0
            except sqlite3.OperationalError:
                pass
            finally:
                conn.close()
        except Exception:
            return None
    return total


def update_now(home=None, *, popen=subprocess.Popen):
    core = _core()
    home = home or core.hermes_home()
    # Refuse before writing intent if the installed updater cannot be executed.
    core.waiter.attested_source()
    try:
        from hermes_cli.core_update_force import write_force_request
    except ImportError:
        write_force_request = _fallback_write_force_request

    body = write_force_request(installation_root(home), by="hub panel")
    popen(
        [sys.executable, "-I", str(Path(__file__).with_name("update.py"))],
        env={**os.environ, "HERMES_HOME": str(installation_root(home))},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    return {"ok": True, "requested_at": body["requested_at"], "expires_at": body["expires_at"]}


def resolve_blocker(payload, home=None):
    core = _core()
    home = home or core.hermes_home()
    return _blockers().act_on_blocker(installation_root(home), payload)
