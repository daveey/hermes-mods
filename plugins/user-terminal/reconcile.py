"""Job attachment, board/CP supervision hooks, closed-ask/completed-card/session reconciliation, and watch passes."""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

_ut: Any = globals().get('_ut')

def _ro_connect(path: Any, timeout: float = 2, *, check_same_thread: bool = True, retained: bool = False):
    raise RuntimeError('Local board SQL readers are retired; Aurora CP is required')


def board_event_cursor(db: str | None) -> int | None:
    raise RuntimeError('Local board event cursors retired; use CP observation custody')


def _has_table(con, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _as_int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


# Only these core lifecycle outcomes express a decision to stop using an unattached
# request. Infrastructure failures, continuation, NULL and future outcomes get grace.
_UNATTACHED_STOP_OUTCOMES = frozenset({"completed", "blocked", "scheduled", "review_requested"})


def _board_check(owner: dict, created: float, attachment: dict | None = None,
                 grace_minutes: float | None = None, now: float | None = None) -> str | None:
    """Reason the owning card no longer wants this prompt, or None. Read-only (_ro_connect: mode=ro, else
    mode=rw + query_only); an unreadable board is logged, never written to.

    Immediate: the card is done/completed/archived, or a run later than the acknowledged one (the attached run,
    else the creating run) has ENDED with an explicit stop outcome without re-attaching. Grace: an unblock after
    the acknowledged event cursor (the attachment's, else the creation cursor) or any other later run starts re-attach
    grace, measured from the EARLIEST such board event, so polls can never extend it; past it -> withdrawn."""


    if owner.get("board_backend") == "cp":
        lifecycle = _ut._card_lifecycle_module()
        try:
            snapshot = lifecycle.capture(owner, _ut._home().resolve())
        except Exception as exc:
            raise RuntimeError(_ut.CP_CARD_LIFECYCLE_UNAVAILABLE) from exc
        return lifecycle.reason(snapshot, owner, created,
            attachment, _ut._valid_minutes(grace_minutes) or _ut.reattach_grace_minutes(),
            _ut.time.time() if now is None else now)
    raise RuntimeError('Local card lifecycle readers are retired; Aurora CP is required')


def _job_meta_owner(job: Path) -> tuple[dict, dict]:
    """(meta, owner with db) from meta.json, else the legacy owner.json sidecar. Missing files -> {}."""
    try:
        meta = json.loads((job / "meta.json").read_text())
    except (OSError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        raise ValueError(f"{job / 'meta.json'} is not a JSON object")
    owner = meta.get("owner")
    if isinstance(owner, dict) and owner:
        owner = {**owner, "db": meta.get("board_db"), "event_cursor": meta.get("board_event_cursor")}
    else:
        try:
            owner = json.loads((job / "owner.json").read_text())
        except (OSError, ValueError):
            owner = {}
        if owner.get("kind") == "kanban":
            owner = {**owner, "kind": "card", "task_id": owner.get("task")}
    return meta, owner if isinstance(owner, dict) else {}


ATTACH_LOCK_WAIT_S = 3.0


def _same_db(a: Any, b: Any) -> bool:
    if not a or not b:
        return False
    try:
        return os.path.realpath(str(a)) == os.path.realpath(str(b))
    except (OSError, ValueError):
        return False


def read_attachment(job: Path, owner: dict | None = None) -> dict | None:
    """The job's attachment sidecar (JOB/attachment.json: the run of the OWNING card that re-attached with
    run_in_user_terminal(job_id=...) and the board event cursor at that moment). A record naming another card or
    board is ignored: only attach_job() writes it, and only after authenticating the caller."""
    try:
        att = json.loads((job / "attachment.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(att, dict):
        return None
    if owner is None:
        _, owner = _ut._job_meta_owner(job)
    if owner.get("board_backend") == "cp":
        exact = {"store_id": owner.get("store_id"), "session_id": owner.get("session_id"),
                 "profile_name": owner.get("profile_name"), "card_id": owner.get("task_id"),
                 "job_id": job.name}
        if (any(not v or att.get(k) != v for k, v in exact.items())
                or not isinstance(att.get("run_id"), str) or type(att.get("event_cursor")) is not int):
            raise PermissionError("foreign or malformed CP terminal attachment")
        return att
    if _ut._as_int(att.get("run_id")) is None:
        return None
    task = owner.get("task_id") or owner.get("task")
    if not task or att.get("task_id") != task or not _ut._same_db(att.get("board_db"), owner.get("db")):
        _ut.log.warning("user_terminal: ignoring attachment of %s: it names another card or board", job.name)
        return None
    return att


def _attach_lock(job: Path) -> bool:
    """attachment.lock: atomic mkdir, owner "pid lstart" (the watchdog.lock convention). A lock whose owner is
    gone is stale and broken; a live holder is waited for up to ATTACH_LOCK_WAIT_S."""
    lock = job / "attachment.lock"
    me = f"{os.getpid()} {_ut._proc_start(os.getpid())}"
    deadline = _ut.time.time() + _ut.ATTACH_LOCK_WAIT_S
    import fcntl

    while True:
        # A stable guard inode serializes stale-owner inspection with replacement. Without it,
        # two contenders can both inspect the dead owner and the second steals the first's new lock.
        with (job / "attachment.guard").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX)
            try:
                lock.mkdir()
                (lock / "owner").write_text(me + "\n")
                return True
            except FileExistsError:
                pass
            try:
                ident = _ut._parse_ident((lock / "owner").read_text().strip())
            except OSError:
                ident = None
            stale = False
            if ident is None:
                try:
                    stale = _ut.time.time() - lock.stat().st_mtime >= 5
                except OSError:
                    continue
            elif ident[0] != os.getpid() and not _ut._same_process(*ident):
                stale = True
            if stale:
                shutil.rmtree(lock)
                continue
        if _ut.time.time() >= deadline:
            return False
        _ut.time.sleep(0.02)


def _attach_unlock(job: Path) -> None:
    import fcntl

    with (job / "attachment.guard").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        shutil.rmtree(job / "attachment.lock")


def attach_job(job: Path, session_id: str | None = None) -> dict:
    """Re-attach a card-owned job to the caller's run: run_in_user_terminal(job_id=...) calls this BEFORE any sweep
    or check, so a resumed run never withdraws its own request. Only the owning card's current, live run on the
    same board db may attach (worker env HERMES_KANBAN_TASK/RUN_ID + the board db the caller resolves); the
    original owner in meta.json is never changed. Records JOB/attachment.json (tmp + rename, under
    attachment.lock): {task_id, board_db, run_id, event_cursor, attached_at}. {} when the job is not card-owned or
    already final; else {"attached": bool, ...} with "why" when refused."""


    if not job.is_dir() or (job / "final.lock").exists() or _ut.read_status(job).get("status") in _ut.FINAL:
        return {}
    meta, owner = _ut._job_meta_owner(job)
    if owner.get("kind") != "card":
        return {}
    refusal = _ut._card_lifecycle_refusal(owner)
    if refusal:
        return {"attached": False, "why": refusal}
    if owner.get("board_backend") == "cp":
        if not _ut._attach_lock(job):
            return {"attached": False, "why": "another attach is in progress"}
        try:
            intent_path = job / 'attachment-observation.json'
            pending_intent = json.loads(intent_path.read_text()) if intent_path.exists() else None
            rec = _ut._card_lifecycle_module().attach(owner, _ut._home().resolve(), job.name,
                _ut.job_owner(session_id), created=float(meta["created"]),
                previous=_ut.read_attachment(job, owner),
                grace_minutes=_ut._valid_minutes(meta.get("reattach_grace_minutes")) or _ut.reattach_grace_minutes(),
                now=_ut.time.time(), pending_intent=pending_intent,
                save_intent=lambda value: _ut._completion_module().save(intent_path, value))
            _ut._completion_module().save(job / "attachment.json", rec)
            return {"attached": True, "run_id": rec["run_id"], "event_cursor": rec["event_cursor"]}
        except Exception as exc:
            # Do not disclose credentials carried by an underlying HTTP error.
            _ut.log.warning("user_terminal: CP attachment refused (%s)", type(exc).__name__)
            return {"attached": False, "why": "CP authenticated attachment refused; original job binding retained"}
        finally:
            _ut._attach_unlock(job)
    return {'attached': False, 'why': 'Local card attachment retired; Aurora CP is required'}


def _fence_abandon(job: Path, why: str) -> dict | None:
    """Take the start gate first (a window that opens later refuses), then record abandoned. None when a runner
    took the gate meanwhile: that runner owns the job."""
    try:
        (job / "start.lock").mkdir()
    except FileExistsError:
        return None
    (job / "start.lock" / "owner").write_text(f"fence {os.getpid()}\n")
    return _ut.mark_abandoned(job, why)


def _runner_gone(job: Path, st: dict, seen: dict, legacy: bool) -> bool:
    """A runner announced itself and none of them is alive (pid + start time). Legacy runners record no identity:
    their argv is scanned instead."""
    if st.get("status") not in ("waiting_for_user", "running"):
        return False
    try:
        own = (job / "start.lock" / "owner").read_text().split()
    except OSError:
        own = []
    # A duplicate window that refused exits normally, so once a runner holds start.lock only that one counts.
    pids = [int(own[1])] if len(own) == 2 and own[0] == "runner" and own[1].isdigit() else (
        [] if (job / "start.lock").exists() else _ut.runner_pids(job))
    if legacy:
        return (bool(pids) or _ut._legacy_started(job, st)) and not _ut.legacy_runner_live(job)
    if not pids:
        return False
    idents = _ut.runner_idents(job)
    for pid in pids:
        start = idents.get(pid) or seen.setdefault(pid, _ut._proc_start(pid))
        if _ut._pid_alive(pid) and (not start or _ut._same_process(pid, start)):
            return False
    return True


def _ensure_core():
    """Lazy core access for a bare-Python watchdog; never replace active modules.

    Detached launchers carry the parent's core root. Older jobs use the installed
    root. Dependencies must already be supplied by its launching runtime;
    an already-loaded backend keeps its own modules and dependency selection.
    """
    import importlib.util
    import sys

    if "hermes_cli" not in sys.modules:
        # An explicit opener/watchdog pin wins over a different installed core
        # discoverable through .pth/site-packages. Never replace a loaded graph.
        explicit = os.environ.get('HERMES_USER_TERMINAL_CORE_ROOT')
        if explicit:
            root = Path(explicit).resolve()
            if not (root / 'hermes_cli' / '__init__.py').is_file():
                raise ImportError('user-terminal watchdog selected core is unavailable')
            sys.path.insert(0, str(root))
        spec = importlib.util.find_spec("hermes_cli")
        if spec is None:
            root = _ut._home()
            if root.parent.name == "profiles":
                root = root.parent.parent
            candidates = [os.environ.get("HERMES_USER_TERMINAL_CORE_ROOT"),
                          os.environ.get("HERMES_CORE_CHECKOUT"), root / "hermes-agent",
                          Path.home() / ".hermes" / "hermes-agent"]
            for candidate in candidates:
                if candidate and (Path(candidate) / "hermes_cli" / "__init__.py").is_file():
                    sys.path.insert(0, str(Path(candidate).resolve()))
                    spec = importlib.util.find_spec("hermes_cli")
                    break
        if spec is None or not spec.origin:
            raise ImportError("user-terminal watchdog cannot locate Hermes core")
        # Do not call private dependency activation. The launching runtime must
        # already provide its dependencies; missing ones retain a visible refusal.
    from hermes_cli.plugin_session import in_delegated_child  # Published named import pins the graph.


def _kanban_api():
    """Legacy local-board acquisition refuses; retained tests must port to CP.

    No private classifier import, schema restoration or production caller remains.
    """
    _ut._ensure_core()
    from persistence import CapabilityUnsupported
    raise CapabilityUnsupported('kanban.atomic_terminal_reconcile')


def _card_lifecycle_module():
    _ut._ensure_core()
    return _ut._load_helper_module(Path(_ut.__file__).with_name("card_lifecycle.py"))


def _terminal_reconcile_module():
    _ut._ensure_core()
    return _ut._load_helper_module(Path(_ut.__file__).with_name("terminal_reconcile.py"))


def _cp_flow_module():
    _ut._ensure_core()
    import importlib.util
    import sys
    name = _ut.__name__ + '._cp_flow'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(_ut.__file__).with_name('cp_flow.py'))
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _cp_open_guard(job: Path) -> None:
    _, owner = _ut._job_meta_owner(job)
    if not all(owner.get(k) for k in ('store_id', 'session_id', 'profile_home', 'profile_name', 'run_id')):
        raise RuntimeError(_ut.CP_CARD_LIFECYCLE_UNAVAILABLE)
    try:
        meta, owner = _ut._job_meta_owner(job)
        if (meta.get('home') != str(_ut._home().resolve())
                or owner.get('profile_home') != str(_ut._home().resolve())):
            raise PermissionError('foreign opener profile')
        _ut._cp_flow_module().module('cp_supervision').check_supervision(job)
    except Exception:
        raise RuntimeError('CP terminal execution unavailable: live enrolled supervision required') from None


def enroll_terminal_job(job: Path, enrollment: dict) -> dict:
    """Explicit host attachment to an existing CP hold, never old-job inference.

    Not window execution or hold creation. All six exact server CAS fields are
    required; CP refuses live/newer runs or changed asks.
    """
    if not _ut._attach_lock(job):
        raise RuntimeError("another terminal attachment is in progress")
    try:
        return _ut._terminal_reconcile_module().enroll(job, _ut._home().resolve(), enrollment,
                                                  _ut._completion_module().save)
    finally:
        _ut._attach_unlock(job)


def _reconcile_terminal(job: Path, st: dict) -> bool:
    meta, owner = _ut._job_meta_owner(job)
    if owner.get("kind") != "card":
        return True
    if any(os.environ.get(key) for key in ("HERMES_KANBAN_TASK",
            "HERMES_KANBAN_WORKER_TASK", "HERMES_CONTROL_PLANE_CARD_ID")):
        return True
    if (job / 'terminal-result-receipt.json').is_file():
        try:
            # Settled receipts validate the exact final/payload/scope read-only;
            # no decision lock, network, or authority write is needed afterward.
            _ut._terminal_reconcile_module().reconcile(job, _ut._home().resolve(), st,
                                                  _ut._completion_module().save)
            return True
        except Exception:
            _ut.log.exception('user_terminal: settled terminal receipt validation failed for %s', job.name)
            return False
    if not _ut._attach_lock(job):
        return False
    try:
        att = _ut.read_attachment(job, owner)
        if att and str(att.get("run_id")) != str(owner.get("run_id")):
            return True
        _ut._terminal_reconcile_module().reconcile(job, _ut._home().resolve(), st,
                                              _ut._completion_module().save)
        return True
    except Exception:
        _ut.log.exception("user_terminal: typed terminal reconciliation failed for %s; will retry", job.name)
        return False
    finally:
        _ut._attach_unlock(job)


def reconcile_closed_ask(job: Path, st: dict, busy_timeout: float = 2.0) -> bool:
    if st.get("status") in {"failed", "abandoned"} or (
            st.get("status") == "withdrawn" and str(st.get("reason", "")).startswith("expired after ")):
        return _ut._reconcile_terminal(job, st)
    return True


def reconcile_completed_card(job: Path, st: dict) -> bool:
    if st.get("status") in {"ran", "declined"}:
        return _ut._reconcile_terminal(job, st)
    return True


_COMPLETION = None


def _completion_module():
    import importlib.util
    if _ut._COMPLETION is None:
        import sys as _hermes_sys, threading as _hermes_threading
        with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            if _ut._COMPLETION is None:
                spec = importlib.util.spec_from_file_location(_ut.__name__ + "._completion", Path(_ut.__file__).with_name("completion.py"))
                assert spec is not None and spec.loader is not None
                module = importlib.util.module_from_spec(spec)
                module._hermes_loading = True
                _prev_mod = _hermes_sys.modules.get(spec.name)
                _hermes_sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        _hermes_sys.modules.pop(spec.name, None)
                    else:
                        _hermes_sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
                # Publish only after execution. A new plugin generation gets its own module.
                module.__dict__['_ensure_core'] = _ut._ensure_core
                _ut._COMPLETION = module
    return _ut._COMPLETION


def reconcile_session(job: Path, st: dict) -> None:
    meta, owner = _ut._job_meta_owner(job)
    if owner.get("kind") != "session":
        return
    home = _ut._home().resolve()
    recorded_home = meta.get("home")
    if recorded_home:
        if Path(recorded_home).resolve() != home:
            return
    elif job.parent.resolve() != (home / "cache" / "user-terminal").resolve():
        return  # An old shared override has no provable profile owner.
    try:
        _ut._completion_module().deliver(job, st, owner, home, _ut.clean_output)
    except _ut._completion_module().Unavailable:
        pass  # Only the live owner can admit; its periodic sweep will retry.
    except Exception:
        _ut.log.exception("user_terminal: session completion pending for %s", job.name)


def start_reconciler(ctx):
    """Host-local old-watchdog/late-block recovery, owned by the plugin lifecycle."""
    import threading
    import contextvars
    # Managed tools and detached watchdogs must not become execution owners.
    if any(os.environ.get(k) for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_MANAGED_WORKER")):
        return
    stop = threading.Event()
    home = _ut._home()
    def run():
        while not stop.wait(_ut.WATCH_INTERVAL_S):
            try:
                # Supported completion APIs perform owner readiness/admission checks.
                # A transient refusal retains the exact outbox for a later pass.
                _ut.sweep_jobs()
            except _ut._completion_module().Unavailable:
                continue
            except Exception:
                _ut.log.exception("user_terminal: completion reconciliation pass failed")
    def unload():
        stop.set()
        _ut._sweep_retire()
    ctx.on_unload(unload)
    context = contextvars.copy_context()
    threading.Thread(target=lambda: context.run(run), name="user-terminal-reconcile", daemon=True).start()


def watch_once(job: Path, seen: dict) -> dict | None:
    result = _ut._watch_once(job, seen)
    if result and result.get("status") in _ut.FINAL:
        closed = _ut.reconcile_closed_ask(job, result, seen.get("busy_timeout", 2.0))
        completed = _ut.reconcile_completed_card(job, result)
        seen["reconciled"] = closed is not False and completed is not False
        _ut.reconcile_session(job, result)
    return result


def _retry_reconcile(job: Path, result: dict, seen: dict) -> None:
    """The watchdog's own bounded retry of a failed reconcile (each failure is logged once by
    reconcile_closed_ask, with its exception text); after the window the sweep takes over."""
    if seen.get("reconciled", True) or result.get("status") not in _ut.FINAL:
        return
    deadline = _ut.time.time() + _ut.RECONCILE_RETRY_WINDOW_S
    while _ut.time.time() < deadline:
        _ut.time.sleep(_ut.RECONCILE_RETRY_INTERVAL_S)
        success = (_ut.reconcile_completed_card(job, result) if result.get("status") in {"ran", "declined"}
                   else _ut.reconcile_closed_ask(job, result, seen.get("busy_timeout", 2.0)))
        if success:
            seen["reconciled"] = True
            _ut.log.info("user_terminal: blocked ask reconciliation for %s succeeded on retry", job.name)
            return
    _ut.log.error("user_terminal: blocked ask reconciliation for %s still failing after %g s; "
              "leaving it to the next sweep", job.name, _ut.RECONCILE_RETRY_WINDOW_S)


def _watch_once(job: Path, seen: dict) -> dict | None:
    """One watchdog / sweep pass. Returns the final status if the job is (now) over, else None (a non-final dict
    when a withdrawal could not be done, e.g. a live legacy runner).

    Order: abandonment (no window ever started / the window died) is decided before the owner and max-age
    checks, so a dead job reads ``abandoned`` rather than withdrawn or expired."""
    if not job.is_dir():
        return {"status": "gone", "job_id": job.name}
    st = _ut.read_status(job)
    if st.get("status") in _ut.FINAL:
        return st
    if (job / "withdraw").exists():
        return _ut.withdraw_job(job, (job / "withdraw").read_text())
    meta, owner = _ut._job_meta_owner(job)
    created = float(meta.get("created") or _ut.time.time())
    age = _ut.time.time() - created
    legacy = _ut.is_legacy_job(job)
    consent = _ut.read_consent(job)
    limit = _ut._valid_minutes(meta.get("max_wait_minutes")) or _ut.max_wait_minutes()
    if consent and not consent.get("opened_at") and not _ut.window_started(job) and age > limit * 60:
        # the consent prompt was never answered: fail as an open failure always did (a late window refuses)
        return _ut.fail_job(job, f"could not open a terminal window: {consent.get('error')} (no window after "
                             f"{limit:g} min awaiting macOS consent)", consent.get("diagnosis"))
    # No window ever announced itself within the launch grace (the openers are long done: fail_job reports their
    # real errors). Fence the start gate, then abandoned: nothing ran, and a late window refuses. While macOS
    # consent is pending there is no grace yet; it starts when the retried open succeeds.
    launched = float(consent.get("opened_at") or 0) if consent else created
    if (not consent and owner.get('board_backend') == 'cp'
            and (job / 'terminal-structural-ask.json').is_file()):
        # Settlement/enrollment may take longer than window launch grace. The
        # lifetime and owner checks below still apply while opening is deferred.
        attempt = _ut._sweep_json_object(job / 'cp-open-attempt.json') or {}
        launched = float(attempt.get('started_at') or 0)
    if (launched and _ut.time.time() - launched > _ut.LAUNCH_GRACE_S and st.get("status") == "waiting_for_user"
            and not (job / "opened").exists()
            and not (job / "start.lock").exists() and not (legacy and _ut.legacy_runner_live(job))):
        r = _ut._fence_abandon(job, f"no terminal window started within {_ut.LAUNCH_GRACE_S:g} s; nothing ran")
        if r is not None:
            return r
        st = _ut.read_status(job)
    if _ut._runner_gone(job, st, seen, legacy):
        return _ut.mark_abandoned(job, "the terminal window closed before the command finished")
    if owner.get("kind") == "card":
        # Serialize the board decision with attachment publication: a stale sidecar read must
        # never withdraw a job whose resumed owner attached before the grace deadline.
        if not _ut._attach_lock(job):
            return None
        try:
            why = _ut._board_check(owner, created, _ut.read_attachment(job, owner), meta.get("reattach_grace_minutes"))
            if why:
                return _ut.withdraw_job(job, why)
        finally:
            _ut._attach_unlock(job)
    if age > limit * 60:
        return _ut.withdraw_job(job, _ut.expiry_reason(limit))
    return None


def _completed_card_needs_sweep(job: Path, st: dict) -> bool:
    return True  # Only CP receipts can certify remote completion.


_EXPORTS = (
    "_ro_connect",
    "board_event_cursor",
    "_has_table",
    "_as_int",
    "_UNATTACHED_STOP_OUTCOMES",
    "_board_check",
    "_job_meta_owner",
    "ATTACH_LOCK_WAIT_S",
    "_same_db",
    "read_attachment",
    "_attach_lock",
    "_attach_unlock",
    "attach_job",
    "_fence_abandon",
    "_runner_gone",
    "_ensure_core",
    "_kanban_api",
    "_card_lifecycle_module",
    "_terminal_reconcile_module",
    "_cp_flow_module",
    "_cp_open_guard",
    "enroll_terminal_job",
    "_reconcile_terminal",
    "reconcile_closed_ask",
    "reconcile_completed_card",
    "_COMPLETION",
    "_completion_module",
    "reconcile_session",
    "start_reconciler",
    "watch_once",
    "_retry_reconcile",
    "_watch_once",
    "_completed_card_needs_sweep",
)
