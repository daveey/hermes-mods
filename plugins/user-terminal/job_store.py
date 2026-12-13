"""Job directory creation, runner process inspection/signalling, withdrawal, abandonment, and wait-limit config."""
from __future__ import annotations

import json
import math
import os
import re
import shlex
import signal
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ut: Any = globals().get('_ut')

# ---------------------------------------------------------------- jobs

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)|\x1b[()][A-Z0-9]")


def clean_output(raw: str) -> str:
    text = _ut._ANSI.sub("", raw).replace("\r\n", "\n")
    lines = [ln.rsplit("\r", 1)[-1] for ln in text.split("\n")]  # keep what a \r-redraw left visible
    text = "\n".join(lines).replace("\x04", "").replace("\x08", "")
    return text.strip("\n")


_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x80-\x9f]")


def visible(text: str) -> str:
    """Control characters (ESC, CR, BEL, C1...) shown as ^X / <U+..> so a relayed command, reason or origin
    cannot redraw the confirm window (hide part of the command, fake a prompt). Newlines and tabs stay."""
    def sub(m: re.Match) -> str:
        c = ord(m.group(0))
        return f"^{chr(c + 64)}" if c < 32 else ("^?" if c == 127 else f"<U+{c:04X}>")
    return _ut._CTRL.sub(sub, str(text or ""))


def origin_lines(origin: dict | None) -> tuple[str, str]:
    """(full text for the window, short label for its title) for a relayed request's origin."""
    if not isinstance(origin, dict) or not origin.get("gateway"):
        return "", ""
    one = lambda k: _ut.visible(str(origin.get(k) or "")).replace("\n", " ").strip()[:200]  # noqa: E731
    gw, profile, sid, title = one("gateway"), one("profile") or "default", one("session_id"), one("title")
    text = f"Gateway {gw} · profile {profile}"
    if sid:
        text += f" · session {sid}"
    if title:
        text += f' ("{title}")'
    return text + "\n", f"{gw}/{profile}"


def confirm_mode() -> str:
    """off (default) | remote | all — when the runner asks ``Run it? [y/N]`` before running."""
    mode = os.environ.get("HERMES_USER_TERMINAL_CONFIRM", "")
    try:
        from hermes_cli.config import load_config  # type: ignore

        v = ((load_config() or {}).get("user_terminal") or {}).get("confirm")
        if v is not None and str(v).strip():
            mode = "all" if v is True else "off" if v is False else str(v)
    except Exception:
        pass
    mode = mode.strip().lower()
    return {"1": "all", "true": "all", "yes": "all", "on": "all", "0": "off", "false": "off", "no": "off"}.get(
        mode, mode if mode in ("off", "remote", "all") else "off")


def _kanban_root() -> Path:
    override = (os.environ.get("HERMES_KANBAN_HOME") or "").strip()
    if override:
        return Path(override).expanduser()
    return _ut._home().parent.parent if _ut._home().parent.name == "profiles" else _ut._home()


def board_db_path(board: str) -> str:
    """Legacy path label only; never import or open the retired board engine."""
    # This is the creating caller's board, not a cross-board navigation request.
    # Preserve its DB pin even for worker-terminal callers whose TASK was scrubbed.
    pinned = (os.environ.get("HERMES_KANBAN_DB") or "").strip()
    if pinned:
        return str(Path(pinned).expanduser())
    root = _ut._kanban_root()
    return str(root / "kanban.db") if board == "default" else str(root / "kanban" / "boards" / board / "kanban.db")


def _current_board() -> str:
    board = (os.environ.get("HERMES_KANBAN_BOARD") or "").strip()
    if board:
        return board
    # CP task/run/store IDs carry authority. Retired local board selection must
    # neither import an engine nor determine a CP card's identity.
    return "default"


def job_owner(session_id: str | None = None) -> dict:
    """Capture exact worker identity before launch_env strips it.

    CP-only workers are cards too. Conflicting aliases are not precedence hints:
    refuse rather than selecting a different authority or downgrading to session.
    """
    cp_card = os.environ.get("HERMES_CONTROL_PLANE_CARD_ID", "").strip()
    kanban_task = os.environ.get("HERMES_KANBAN_TASK", "").strip()
    worker_task = os.environ.get("HERMES_KANBAN_WORKER_TASK", "").strip()
    # hermes-worker-daemon sets HERMES_KANBAN_WORKER_TASK="1" as a boolean flag
    # alongside HERMES_CONTROL_PLANE_CARD_ID=<card_id>; ignore that flag when an
    # explicit card ID is present, while still refusing conflicting card IDs.
    tasks = {cp_card, kanban_task}
    if worker_task and not (worker_task == "1" and (cp_card or kanban_task)):
        tasks.add(worker_task)
    tasks.discard("")
    if len(tasks) > 1:
        raise PermissionError("conflicting card identity aliases")
    task = next(iter(tasks), "")
    if task:
        runs = {os.environ.get(key, "").strip() for key in (
            "HERMES_CONTROL_PLANE_RUN_ID", "HERMES_KANBAN_RUN_ID")}
        runs.discard("")
        if len(runs) > 1:
            raise PermissionError("conflicting run identity aliases")
        run = next(iter(runs), "")
        if run and not run.isdigit():
            try:
                uuid.UUID(run)
            except ValueError:
                run = ""
        sid = str(session_id or _ut._session_env("HERMES_SESSION_ID") or "")
        return {"kind": "card", "board": _ut._current_board(), "task_id": task,
                "run_id": int(run) if run.isdigit() else (run or None),
                **({"session_id": sid} if sid and run and not run.isdigit() else {})}
    return {"kind": "session", "session_id": str(session_id or _ut._session_env("HERMES_SESSION_ID") or "")}


def _legacy_owner(owner: dict, board_db: str | None) -> dict:
    if owner.get("kind") == "card":
        return {"kind": "kanban", "task": owner.get("task_id"), "run_id": owner.get("run_id"),
                "board": owner.get("board"), "db": board_db}
    return dict(owner)


CP_CARD_LIFECYCLE_UNAVAILABLE = (
    "CP card lifecycle unavailable: requires deployed exact-scope coherent "
    "card snapshots and authenticated current-run attachment with bound scope. "
    "Terminal completion enrollment is supported separately; it does not authorize "
    "opening or re-attaching a card-owned prompt."
)


def _card_lifecycle_refusal(owner: dict) -> str | None:
    """No SQLite fallback or healthy-empty lifecycle for a CP-owned card.

    This is an explicit capability refusal, not an invented core adapter. Existing
    terminal results may still reconcile through their saved exact enrollment.
    """
    if owner.get("kind") != "card":
        return None
    if owner.get("board_backend") == "cp":
        try:
            _ut._card_lifecycle_module().capture(owner, _ut._home().resolve())
        except Exception as exc:
            _ut.log.warning("user_terminal: CP card lifecycle unavailable (%s)", type(exc).__name__)
            return _ut.CP_CARD_LIFECYCLE_UNAVAILABLE
        return None
    try:
        from persistence_assembly import profile_scope, store_location
    except ImportError:
        return None  # file-only/no-core behavior, with no remote authority
    if store_location(profile_scope(home=_ut._home().resolve())) is None:
        return _ut.CP_CARD_LIFECYCLE_UNAVAILABLE
    return None


def create_job(command: str, reason: str, cwd: str, origin: dict | None = None,
               confirm: bool | None = None, owner: dict | None = None) -> Path:
    if owner is None:
        owner = _ut.job_owner()
    board_db = None
    if owner.get("kind") == "card":
        try:
            from persistence_assembly import profile_scope, store_location
        except ImportError:
            # Pure job-file usage without core retains local read-only policy;
            # no typed completion mutation is possible in that environment.
            local_file = True
        else:
            local_file = store_location(profile_scope(home=_ut._home().resolve())) is not None
        # A CP profile has no local board authority. Never consult a leftover
        # SQLite board for withdrawal/reattachment of its UUID-owned job.
        if local_file:
            board_db = _ut.board_db_path(str(owner.get("board") or "default"))
        else:
            owner = {**owner, "board_backend": "cp"}
            if owner.get("session_id"):
                owner = _ut._card_lifecycle_module().prepare(owner, _ut._home().resolve())
    cursor = _ut.board_event_cursor(board_db) if board_db else owner.get("event_cursor")  # before job publication
    job = _ut.jobs_dir() / (_ut.time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    job.mkdir(mode=0o700, parents=True)

    def write(name: str, text: str) -> None:
        # Set privacy at creation, not with chmod after plaintext has been exposed.
        fd = os.open(job / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(text)

    write("cmd.sh", command.rstrip("\n") + "\n")
    write("cmd_display.txt", _ut.visible(command.rstrip("\n")) + "\n")
    write("reason.txt", reason.strip() + "\n" if reason.strip() else "")
    write("reason_display.txt", _ut.visible(reason.strip()) + "\n" if reason.strip() else "")
    write("cwd.txt", cwd)
    write("cwd_display.txt", _ut.visible(cwd))
    full, short = _ut.origin_lines(origin)
    if full:
        write("origin.txt", full)
        write("origin_short.txt", short + "\n")
    if confirm is None:
        mode = _ut.confirm_mode()
        confirm = mode == "all" or (mode == "remote" and bool(full))
    if confirm:
        write("confirm", "1\n")
    if owner.get("board_backend") == "cp":
        write("cp-execution-unavailable", "live supervision handshake required\n")
        # Do not emit an executable command runner for an unsupported authority
        # path. Removing a marker cannot turn this stub into execution authority.
        write("runner.sh", _ut.CP_REFUSAL_RUNNER)
    else:
        write("runner.sh", _ut.RUNNER)
    write("watchdog.sh", _ut._watchdog_script())
    write("status.json", json.dumps({"status": "waiting_for_user"}))
    write("meta.json", json.dumps({"command": command, "reason": reason, "cwd": cwd,
                                                "origin": origin if full else None, "created": _ut.time.time(),
                                                "owner": owner, "home": str(_ut._home().resolve()), "board_db": board_db,
                                                "board_event_cursor": cursor,
                                                "max_wait_minutes": _ut.max_wait_minutes(),
                                                "reattach_grace_minutes": _ut.reattach_grace_minutes()}))
    write("owner.json", json.dumps(_ut._legacy_owner(owner, board_db)))
    return job


def job_origin_gateway(job: Path) -> str:
    try:
        return str((json.loads((job / "meta.json").read_text()).get("origin") or {}).get("gateway") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def read_status(job: Path) -> dict:
    try:  # the final.lock winner's result beats any later status.json write
        return json.loads((job / "final.lock" / "result.json").read_text())
    except (OSError, ValueError):
        pass
    try:
        return json.loads((job / "status.json").read_text())
    except (OSError, ValueError):
        return {"status": "unknown"}


YIELD_NOTE = ("The user sent a message while this was waiting. Read it and answer; the window is still open, so "
              "call run_in_user_terminal with this job_id to keep waiting.")


# agent-7e5ac22ea5 recurrence: "done" in chat usually arrives as the message that yields the wait, so the yielded
# result is where the agent decides. It used to carry only YIELD_NOTE (no output, no action=enter), and the agent
# kept waiting on a window that waited for Enter. When the window's last line asks for Enter, say so here.
def enter_wait_line(output: str | None, status: str | None) -> str:
    """The running window's last non-blank line when it asks for Enter/Return, else ""."""
    if status != "running" or not output:
        return ""
    lines = [ln.strip() for ln in str(output).replace("\r", "\n").split("\n") if ln.strip()]
    line = lines[-1] if lines else ""
    return line if _ut._ENTER_PROMPT.search(line) else ""


def yield_note(result: dict) -> str:
    """YIELD_NOTE, plus the action=enter instruction when the window is waiting for Enter (sets waiting_for_enter)."""
    line = _ut.enter_wait_line(result.get("output"), result.get("status"))
    if not line:
        return _ut.YIELD_NOTE
    result["waiting_for_enter"] = line
    return (_ut.YIELD_NOTE + f" The window is waiting for Enter ({line[-200:]!r}). If the user's message says that step "
            f"is done, call run_in_user_terminal with action=enter and this job_id now to press Return there; don't "
            f"ask them to press it and don't just keep waiting.")


FINAL = ("ran", "declined", "failed", "withdrawn", "abandoned")


def _write_status(job: Path, st: dict) -> None:
    tmp = job / f".status.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(st))
    os.replace(tmp, job / "status.json")


def _take_final(job: Path, st: dict) -> bool:
    """The final-outcome gate shared with runner.sh's final(): only the mkdir winner records a final status."""
    try:
        (job / "final.lock").mkdir()
    except FileExistsError:
        return False
    (job / "final.lock" / "result.json").write_text(json.dumps(st))
    _ut._write_status(job, st)
    return True


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ps lstart is formatted by locale (LC_TIME) and zone (TZ): runner.sh records it with the same LC_ALL=C TZ=UTC, so
# an identity written by a window with another locale/zone compares equal (a mismatch reads as a dead runner).
def _ps_env() -> dict[str, str]:
    return {**{k: v for k, v in os.environ.items() if not k.startswith("LC_") and k != "LANG"},
            "LC_ALL": "C", "TZ": "UTC"}


def _proc_start(pid: int, inherit: bool = False) -> str:
    """A live process's start time (ps lstart in LC_ALL=C TZ=UTC, whitespace-normalised); "" when gone/unknown.
    inherit=True renders it in this process's own locale/zone (how runners before the fix recorded it)."""
    try:
        out = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True,
                             timeout=2, env=None if inherit else _ut._ps_env()).stdout
        return " ".join(out.split())
    except Exception:
        return ""


def _parse_ident(line: str) -> tuple[int, str] | None:
    parts = line.split(None, 1)
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].strip():
        return None
    return int(parts[0]), " ".join(parts[1].split())


def _same_process(pid: int, lstart: str) -> bool:
    """pid is still the process whose start time was recorded (not a reused pid). Identities recorded before
    runner.sh pinned LC_ALL=C TZ=UTC used the recorder's locale/zone; this process's own rendering is accepted too
    (both renderings come from the same real start time, so neither can match a different process)."""
    if pid <= 1 or not lstart:
        return False
    cur = _ut._proc_start(pid)
    return bool(cur) and (cur == lstart or _ut._proc_start(pid, inherit=True) == lstart)


def _cmd_ident(job: Path) -> tuple[int, str] | None:
    try:
        return _ut._parse_ident((job / "cmd.pgid").read_text().strip())
    except OSError:
        return None


def runner_idents(job: Path) -> dict[int, str]:
    """Runner pid -> start time, as each runner recorded itself (JOB/runners). Legacy jobs have none."""
    out: dict[int, str] = {}
    try:
        for line in (job / "runners").read_text().splitlines():
            ident = _ut._parse_ident(line)
            if ident:
                out[ident[0]] = ident[1]
    except OSError:
        pass
    return out


def _group_members(pgid: int) -> list[int] | None:
    """Live (non-zombie) pids whose process group is ``pgid``; None when ps fails (unknown: callers then
    never signal on the strength of it)."""
    try:
        out = subprocess.run(["/bin/ps", "-axo", "pid=,pgid=,stat="], capture_output=True, text=True, timeout=3,
                             env=_ut._ps_env())
    except Exception:
        return None
    if out.returncode != 0:
        return None
    pids = []
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit() and int(parts[1]) == pgid \
                and not parts[2].startswith("Z"):
            pids.append(int(parts[0]))
    return pids


def _lstart_epoch(lstart: str) -> float | None:
    """A ps lstart rendered in LC_ALL=C TZ=UTC (see _ps_env) as epoch seconds; None if it is in another form."""
    try:
        return datetime.strptime(" ".join(lstart.split()), "%a %b %d %H:%M:%S %Y").replace(
            tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


def _leaderless_group_verified(ident: tuple[int, str]) -> bool:
    """The recorded command group outlived its session leader: True only when it has live members and every one
    is in the recorded session (sid == recorded pgid) and started at or after the recorded leader, and no process
    holds the leader pid (one that does is not the recorded leader, i.e. a reused pid leading its own session).
    A process in another session cannot be in this group. Anything unknown (ps failed, an unparseable time) reads
    as not verified; a member that exits mid-check is skipped. Residual: a reused pid whose new session leader has
    already exited again, leaving later-born members, would pass; that needs the exact pid to be recycled into a
    session leader within the job's lifetime and is accepted."""
    pgid, lstart = ident
    if _ut._pid_alive(pgid):  # the leader pid is held by a process that is not the recorded leader: a reused pid,
        return False      # and any group/session it leads is not ours
    born = _ut._lstart_epoch(lstart)
    members = _ut._group_members(pgid)
    if born is None or not members:
        return False
    for pid in members:
        try:
            if os.getsid(pid) != pgid:
                return False
        except ProcessLookupError:
            continue  # exited meanwhile
        except OSError:
            return False
        start = _ut._proc_start(pid)
        if not start:
            continue  # exited meanwhile
        t = _ut._lstart_epoch(start)
        if t is None or t < born:
            return False
    return True


def _group_signalable(ident: tuple[int, str]) -> bool:
    return _ut._same_process(*ident) or _ut._leaderless_group_verified(ident)


def _kill_command(job: Path, secs: float = 3.0) -> None:
    """Kill the command's process group (script(1)'s session leader and every child, e.g. sleep or a waiting
    sudo), then tell the runner (SIGUSR1) to show the withdrawal; the runner and its window stay open. Only a
    verified group is signalled: its recorded leader (pid + start time) still matches, or, once the leader has
    exited, every remaining member is in the recorded session and started no earlier than the leader. Never a
    bare pid, never this process's own group. SIGTERM, then SIGKILL after ``secs`` while any member remains (a
    member can outlive the leader by ignoring or deferring TERM, e.g. sudo inside pam_authenticate).

    Callers hold final.lock. The command's shell writes cmd.pgid and only then checks final.lock (exit if taken),
    so one read here is race-free: no cmd.pgid now means the command either never starts or ends by itself."""
    ident = _ut._cmd_ident(job)
    if ident and ident[0] != os.getpgrp() and _ut._group_signalable(ident):
        try:
            os.killpg(ident[0], signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        deadline = _ut.time.time() + secs
        while _ut.time.time() < deadline and (_ut._same_process(*ident) or _ut._group_members(ident[0]) != []):
            _ut.time.sleep(0.1)
        if _ut._group_signalable(ident):
            try:
                os.killpg(ident[0], signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    for rp, start in _ut.runner_idents(job).items():
        if _ut._same_process(rp, start):
            try:
                os.kill(rp, signal.SIGUSR1)
            except (ProcessLookupError, PermissionError):
                pass


def runner_pids(job: Path) -> list[int]:
    try:
        return [int(x) for x in (job / "opened").read_text().split() if x.strip().isdigit()]
    except OSError:
        return []


WITHDRAW_MSG = "Hermes withdrew this request: {reason}. Nothing else to do here."


def is_legacy_job(job: Path) -> bool:
    """The job's runner.sh predates the final gate/withdraw trap (it ignores the withdraw marker, start.lock and
    SIGUSR1, and records no identities)."""
    try:
        runner = (job / "runner.sh").read_text(errors="replace")
        # This exact refusal-only script cannot own a command or ignore a host
        # withdrawal. Do not mistake it for an old executing runner merely
        # because it has no final-gate implementation. Markers are irrelevant.
        if runner == _ut.CP_REFUSAL_RUNNER:
            return False
        # The CP runner execs a private body after clearing its environment.
        # Inspect the actual delegated protocol, not a CP sidecar/marker.
        lines = runner.splitlines()
        if len(lines) == 2 and lines[0] == "#!/bin/bash":
            import shlex
            words = shlex.split(lines[1])
            if (words[:3] == ['exec', '/usr/bin/env', '-i']
                    and words[-3:] == ['/bin/bash', str(job / 'cp-runner-body.sh'), '$@']
                    and all('=' in word for word in words[3:-3])):
                runner = (job / 'cp-runner-body.sh').read_text(errors="replace")
        return "final.lock" not in runner
    except ValueError:  # malformed shell quoting is not a recognized delegated protocol
        return True
    except OSError:
        return False


def legacy_runner_live(job: Path) -> bool:
    """A process running this job's runner.sh exists (argv scan; used only to decide, never to signal). A failed
    scan counts as live: the caller then neither claims withdrawn nor abandons."""
    needle = str(job / "runner.sh")
    try:
        out = subprocess.run(["/bin/ps", "-axww", "-o", "command="], capture_output=True, text=True, timeout=3,
                             env=_ut._ps_env())
    except Exception:
        return True
    if out.returncode != 0:
        return True
    return any(needle in line for line in out.stdout.splitlines())


def _legacy_started(job: Path, st: dict) -> bool:
    return (st.get("status") == "running" or (job / "opened").exists() or (job / "start.lock").exists())


LEGACY_UNSUPPORTED = ("withdraw is unsupported for this job: its window runs a legacy runner (from before withdrawal "
                      "support) that is still open and would ignore the withdrawal, so nothing was withdrawn. It is "
                      "marked abandoned once that window closes.")


def _settle_status(job: Path, st: dict) -> None:
    """status.json reads back the final outcome: a runner that passed its gate just before the final gate was
    taken may have written "running" over it meanwhile."""
    try:
        cur = json.loads((job / "status.json").read_text())
    except (OSError, ValueError):
        cur = {}
    if cur != st:
        _ut._write_status(job, st)


def _cancel_unbound_structural_setup(job: Path) -> None:
    """Best-effort exact cancellation; a failed read leaves durable retry intent."""
    if ((job / 'terminal-structural-request.json').exists()
            and not (job / 'terminal-enrollment-confirmed.json').exists()):
        try:
            _ut._cp_flow_module().module('structural_enrollment').compensate_setup(job,
                _ut._home().resolve(), save=_ut._completion_module().save)
        except Exception:
            _ut.log.warning('user_terminal: exact structural cancellation pending')


def withdraw_job(job: Path, reason: str) -> dict:
    """Withdraw a job that is still waiting or running: marker JOB/withdraw (holds the reason; a runner that
    starts later refuses), then the final gate, then kill the command group and tell the runner. A job that
    already ended (ran/declined/failed/abandoned) keeps its outcome."""
    reason = " ".join(str(reason or "withdrawn by Hermes").split())[:500] or "withdrawn by Hermes"
    st = _ut.read_status(job)
    if st.get("status") in _ut.FINAL:
        _ut._cancel_unbound_structural_setup(job)
        return st
    if _ut.is_legacy_job(job):
        if _ut.legacy_runner_live(job):  # honest: no marker, no final gate; the old window keeps its job
            return {**st, "job_id": job.name, "withdraw": "unsupported", "error": _ut.LEGACY_UNSUPPORTED}
        if _ut._legacy_started(job, st):
            return _ut.mark_abandoned(job, "the terminal window closed before the command finished")
    if not (job / "withdraw").exists():
        tmp = job / f".withdraw.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(reason)
        os.replace(tmp, job / "withdraw")
    else:
        reason = (job / "withdraw").read_text().strip() or reason
    new = {"status": "withdrawn", "reason": reason, "job_id": job.name}
    if not _ut._take_final(job, new):
        return _ut.read_status(job)
    try:  # take the start gate too, so a window that has not started yet refuses
        (job / "start.lock").mkdir()
        (job / "start.lock" / "owner").write_text(f"withdraw_job {os.getpid()}\n")
    except FileExistsError:
        pass
    _ut._kill_command(job)
    _ut._settle_status(job, new)
    _ut._cancel_unbound_structural_setup(job)
    return new


def mark_abandoned(job: Path, why: str) -> dict:
    st = {"status": "abandoned", "reason": why, "job_id": job.name}
    if _ut._take_final(job, st):
        _ut._kill_command(job, 1.0)
        _ut._settle_status(job, st)
        return st
    return _ut.read_status(job)


def _valid_minutes(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def max_wait_minutes() -> float:
    v: Any = os.environ.get("HERMES_USER_TERMINAL_MAX_WAIT_MINUTES", "")
    try:
        from hermes_cli.config import load_config  # type: ignore

        c = ((load_config() or {}).get("user_terminal") or {}).get("max_wait_minutes")
        if c is not None and str(c).strip():
            v = c
    except Exception:
        pass
    f = _ut._valid_minutes(v)
    if f is None:
        if str(v).strip():
            _ut.log.warning("user_terminal.max_wait_minutes=%r is not a finite positive number; using %g", v,
                        _ut.DEFAULT_MAX_WAIT_MIN)
        return _ut.DEFAULT_MAX_WAIT_MIN
    return f


def reattach_grace_minutes() -> float:
    """How long a card-owned request survives the card being unblocked or moving to a new run without that run
    re-attaching (``user_terminal.reattach_grace_minutes``, env HERMES_USER_TERMINAL_REATTACH_GRACE_MINUTES;
    finite and > 0, else 10)."""
    v: Any = os.environ.get("HERMES_USER_TERMINAL_REATTACH_GRACE_MINUTES", "")
    try:
        from hermes_cli.config import load_config  # type: ignore

        c = ((load_config() or {}).get("user_terminal") or {}).get("reattach_grace_minutes")
        if c is not None and str(c).strip():
            v = c
    except Exception:
        pass
    f = _ut._valid_minutes(v)
    if f is None:
        if str(v).strip():
            _ut.log.warning("user_terminal.reattach_grace_minutes=%r is not a finite positive number; using %g", v,
                        _ut.DEFAULT_REATTACH_GRACE_MIN)
        return _ut.DEFAULT_REATTACH_GRACE_MIN
    return f


def expiry_reason(minutes: float) -> str:
    return f"expired after {minutes:g} min; ask again if still needed"


_EXPORTS = (
    "_ANSI",
    "clean_output",
    "_CTRL",
    "visible",
    "origin_lines",
    "confirm_mode",
    "_kanban_root",
    "board_db_path",
    "_current_board",
    "job_owner",
    "_legacy_owner",
    "CP_CARD_LIFECYCLE_UNAVAILABLE",
    "_card_lifecycle_refusal",
    "create_job",
    "job_origin_gateway",
    "read_status",
    "YIELD_NOTE",
    "enter_wait_line",
    "yield_note",
    "FINAL",
    "_write_status",
    "_take_final",
    "_pid_alive",
    "_ps_env",
    "_proc_start",
    "_parse_ident",
    "_same_process",
    "_cmd_ident",
    "runner_idents",
    "_group_members",
    "_lstart_epoch",
    "_leaderless_group_verified",
    "_group_signalable",
    "_kill_command",
    "runner_pids",
    "WITHDRAW_MSG",
    "is_legacy_job",
    "legacy_runner_live",
    "_legacy_started",
    "LEGACY_UNSUPPORTED",
    "_settle_status",
    "_cancel_unbound_structural_setup",
    "withdraw_job",
    "mark_abandoned",
    "_valid_minutes",
    "max_wait_minutes",
    "reattach_grace_minutes",
    "expiry_reason",
)
