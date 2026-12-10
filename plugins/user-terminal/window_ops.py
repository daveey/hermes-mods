"""Terminal window launching, focus, Enter delivery, osascript diagnostics, and Automation consent retry."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

_ut: Any = globals().get('_ut')

# ---------------------------------------------------------------- opening a window

ITERM_APPS = (Path("/Applications/iTerm.app"), Path.home() / "Applications/iTerm.app")


def _has_iterm() -> bool:
    return any(p.exists() for p in _ut.ITERM_APPS)


def terminal_order() -> list[str]:
    """iTerm if installed, then Terminal.app, then cmux. HERMES_USER_TERMINAL puts one first."""
    order = [k for k, ok in (("iterm", _ut._has_iterm()), ("terminal", True), ("cmux", _ut.CMUX_BIN.exists())) if ok]
    want = (os.environ.get("HERMES_USER_TERMINAL") or "").strip().lower()
    if want in order:
        order.remove(want)
        order.insert(0, want)
    return order


# Explicit human launches use the supported runtime policy, at both ends of
# persistent-terminal transports. Missing core capability is a refusal, not an
# identity-only fallback.
def launch_env() -> dict[str, str]:
    from hermes_cli.plugin_runtime import interactive_launch_env
    env = interactive_launch_env(os.environ)
    import sys
    core = getattr(sys.modules.get("hermes_cli"), "__file__", None)
    if core:
        env["HERMES_USER_TERMINAL_CORE_ROOT"] = str(Path(core).resolve().parent.parent)
    return env


def launch_argv(argv: list[str]) -> list[str]:
    from hermes_cli.plugin_runtime import interactive_launch_argv
    return interactive_launch_argv(argv)


def watchdog_environment() -> dict[str, str]:
    """Host-only completion observer config; never pass this to a terminal app."""
    allowed = _ut._load_helper_vars(Path(_ut.__file__).resolve().parents[1] / 'aurora_cp.py')['TERMINAL_OBSERVER_ENV_KEYS']
    return {**_ut.launch_env(), **{k: os.environ[k] for k in allowed if k in os.environ}}


def _cmux(*args: str, timeout: float = 5) -> subprocess.CompletedProcess:
    return subprocess.run([str(_ut.CMUX_BIN), *args], capture_output=True, text=True, timeout=timeout, env=_ut.launch_env())


def _open_cmux(shell_cmd: str, title: str) -> str:
    ok = _ut._cmux("ping").returncode == 0
    if not ok:
        subprocess.run(["open", "-a", str(_ut.CMUX_APP)], check=False, env=_ut.launch_env())
        for _ in range(40):
            _ut.time.sleep(0.5)
            if _ut._cmux("ping").returncode == 0:
                ok = True
                break
    if not ok:
        raise RuntimeError("cmux did not come up")
    out = _ut._cmux("new-workspace", "--command", shell_cmd)
    if out.returncode != 0:
        raise RuntimeError(f"cmux new-workspace failed: {out.stderr.strip() or out.stdout.strip()}")
    m = re.search(r"workspace:\d+|[0-9A-Fa-f-]{36}", out.stdout)
    if m:
        _ut._cmux("rename-workspace", "--workspace", m.group(0), title)
        _ut._cmux("select-workspace", "--workspace", m.group(0))
    subprocess.run(["open", "-a", str(_ut.CMUX_APP)], check=False, env=_ut.launch_env())
    return "cmux"


def _osa_quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


COLS, ROWS = 110, 34   # the confirm window: wide enough that the wrapped text is not re-wrapped, centred on screen

# AppleScript: centre window `w` of the frontmost app on the main screen, keeping its size. Best effort: the window
# and its runner already exist by now, so a Finder that is busy, denied or awaiting Automation consent must not turn
# this into an "open failed" (that used to start a second window on the same job).
_CENTER = """
try
with timeout of 5 seconds
tell application "Finder" to set {sx, sy, sw, sh} to bounds of window of desktop
tell application {app} to set {x1, y1, x2, y2} to bounds of w
set ww to x2 - x1
set wh to y2 - y1
set nx to (sw - ww) div 2
set ny to (sh - wh) div 3
tell application {app} to set bounds of w to {nx, ny, nx + ww, ny + wh}
end timeout
end try
"""


def _center(app: str) -> str:
    return _ut._CENTER.replace("{app}", _ut._osa_quote(app))


OSA_TIMEOUT = 20


def _responsible_pid(pid: int) -> int | None:
    """macOS's TCC-responsible pid for ``pid`` (libSystem's responsibility_get_pid_responsible_for_pid; an
    in-process call, no subprocess). None where the call does not exist or fails."""
    try:
        import ctypes

        fn = ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid
        fn.restype, fn.argtypes = ctypes.c_int, [ctypes.c_int]
        r = int(fn(int(pid)))
        return r if r > 0 else None
    except Exception:
        return None


def _proc_info(pid: int) -> tuple[int, str] | None:
    """(ppid, executable path) of a live process via ps, bounded to 2 s. None if unknown."""
    try:
        out = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(int(pid))], capture_output=True, text=True,
                             timeout=2).stdout.strip()
        ppid, comm = out.split(None, 1)
        return int(ppid), comm.strip()
    except Exception:
        return None


def osa_diagnosis() -> dict:
    """Who macOS asks the Automation (TCC) question for when osascript hangs. osascript is spawned without
    disclaiming responsibility, so it inherits this process's responsible process; that is read from the OS.
    The parent chain is informational only (TCC attributes to the responsible process, not the parent)."""
    me = os.getpid()
    rpid = _ut._responsible_pid(me)
    if rpid is None:
        resp: dict[str, Any] = {"status": "unknown", "why": "responsibility_get_pid_responsible_for_pid unavailable"}
    else:
        info = _ut._proc_info(rpid)
        resp = {"status": "known", "pid": rpid, "source": "responsibility_get_pid_responsible_for_pid",
                "name": Path(info[1]).name if info else None, "path": info[1] if info else None}
    chain, pid = [], me
    for _ in range(8):  # bounded walk
        info = _ut._proc_info(pid)
        if not info:
            break
        chain.append({"pid": pid, "name": Path(info[1]).name})
        if info[0] <= 1:
            break
        pid = info[0]
    return {"responsible_process": resp, "ancestry_not_definitive": chain}


def _diagnosis_text(d: dict) -> str:
    r = d.get("responsible_process") or {}
    if r.get("status") == "known":
        who = f"{r.get('name') or 'unknown name'} (pid {r.get('pid')}, via {r.get('source')})"
    else:
        who = f"unknown ({r.get('why') or 'not retrievable'})"
    chain = " <- ".join(f"{c['name']}[{c['pid']}]" for c in d.get("ancestry_not_definitive") or []) or "unknown"
    return (f"TCC responsible process: {who}. Process ancestry (not definitive for TCC): {chain}. A hang like this "
            f"is commonly a pending macOS Automation consent prompt or a busy app; not confirmed.")


class OpenFailed(RuntimeError):
    def __init__(self, msg: str, diagnosis: dict | None = None):
        super().__init__(msg)
        self.diagnosis = diagnosis


class OpenTimedOut(OpenFailed):
    """osascript hung past OSA_TIMEOUT: most often macOS is showing an Automation consent prompt ("X wants access
    to control Terminal"). Not final: the job waits ``awaiting_consent`` and its watchdog retries the open (see
    retry_consent_open). An osascript that exits non-zero (denied, app error) stays a plain OpenFailed."""


def _osascript(script: str) -> None:
    try:
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True, text=True,
                       timeout=_ut.OSA_TIMEOUT, env=_ut.launch_env())
    except subprocess.TimeoutExpired:
        d = _ut.osa_diagnosis()
        raise _ut.OpenTimedOut(f"osascript timed out after {_ut.OSA_TIMEOUT}s. {_ut._diagnosis_text(d)}", d) from None
    except subprocess.CalledProcessError as e:
        err = str(e.stderr or e.output or "").strip()
        raise _ut.OpenFailed(f"osascript exited {e.returncode}: {err or 'no stderr'}") from None


def _open_terminal_app(shell_cmd: str) -> str:
    script = (f'tell application "Terminal"\nset t to do script {_ut._osa_quote(shell_cmd)}\nset w to front window\n'
              f'set number of columns of w to {_ut.COLS}\nset number of rows of w to {_ut.ROWS}\nactivate\nend tell\n'
              + _ut._center("Terminal"))
    _ut._osascript(script)
    return "Terminal"


def _open_iterm(shell_cmd: str) -> str:
    script = ('tell application "iTerm"\nactivate\nset w to (create window with default profile command '
              + _ut._osa_quote(shell_cmd) + f')\ntell current session of w\nset columns to {_ut.COLS}\nset rows to {_ut.ROWS}\n'
              'end tell\nend tell\n' + _ut._center("iTerm"))
    _ut._osascript(script)
    return "iTerm"


# action=focus (agent-c92065f334): a job's window is activated once, when it opens. A job can wait up to
# max_wait_minutes, so by the time the user looks for it, it is often buried. Focus finds the window by the tty its
# runner.sh runs on (an exact match: never another window of the same app) and raises it. Terminal choice does not
# matter: iTerm sessions and Terminal tabs both expose `tty`.
FOCUS_HINT = ("If the user can't find the window, call run_in_user_terminal with action=focus and this job_id to "
              "bring it to the front; don't send a link or the command instead. If the output ends asking to press "
              "Enter and the user says in chat the step is done, call action=enter with this job_id to press Return "
              "there for them; don't ask them to press it.")

_FOCUS_SCRIPT = """
set want to {tty}
if application "iTerm" is running then
  tell application "iTerm"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if tty of s is want then
            select w
            tell t to select
            tell s to select
            activate
            return "iTerm"
          end if
        end repeat
      end repeat
    end repeat
  end tell
end if
if application "Terminal" is running then
  tell application "Terminal"
    repeat with w in windows
      repeat with t in tabs of w
        if tty of t is want then
          set selected tab of w to t
          set index of w to 1
          activate
          return "Terminal"
        end if
      end repeat
    end repeat
  end tell
end if
return ""
"""


def _tty_of(pid: int) -> str:
    """The controlling tty of a live process as /dev/ttysNNN, else ""."""
    try:
        out = subprocess.run(["/bin/ps", "-o", "tty=", "-p", str(int(pid))], capture_output=True, text=True,
                             timeout=2).stdout.strip()
    except Exception:
        return ""
    if not out or out in ("?", "??", "-"):
        return ""
    return out if out.startswith("/dev/") else f"/dev/{out}"


def _osascript_out(script: str) -> str:
    try:
        return subprocess.run(["osascript", "-e", script], check=True, capture_output=True, text=True,
                              timeout=_ut.OSA_TIMEOUT, env=_ut.launch_env()).stdout.strip()
    except subprocess.TimeoutExpired:
        raise _ut.OpenTimedOut(f"osascript timed out after {_ut.OSA_TIMEOUT}s. {_ut._diagnosis_text(_ut.osa_diagnosis())}") from None
    except subprocess.CalledProcessError as e:
        raise _ut.OpenFailed(f"osascript exited {e.returncode}: {str(e.stderr or '').strip() or 'no stderr'}") from None


def focus_window(job: Path) -> dict:
    """Bring a live job's window to the front. Never starts, answers or withdraws anything."""
    st = _ut.read_status(job)
    status = st.get("status") or "pending"
    if status not in _ut.FINAL:
        status = "running" if status == "running" else "pending"  # the shape wait_for reports
    base = {"job_id": job.name, "status": status}
    if status in _ut.FINAL:
        return {**base, "ok": False, "error": f"job already ended ({status}); there is no waiting window to bring "
                                              f"forward. Read its result with job_id instead."}
    ttys = [t for pid, start in _ut.runner_idents(job).items() if _ut._same_process(pid, start) for t in [_ut._tty_of(pid)] if t]
    if not ttys:
        return {**base, "ok": False, "error": "no live window runs this job (its runner is gone or never started)"}
    for tty in dict.fromkeys(ttys):
        try:
            app = _ut._osascript_out(_ut._FOCUS_SCRIPT.replace("{tty}", _ut._osa_quote(tty)))
        except _ut.OpenFailed as e:
            return {**base, "ok": False, "error": f"could not bring the window forward: {e}"}
        if app:
            return {**base, "ok": True, "focused": app, "tty": tty,
                    "note": f"The job's {app} window is now in front. Tell the user it is there; keep waiting with "
                            f"job_id."}
    return {**base, "ok": False, "error": f"no iTerm or Terminal window has the job's tty ({', '.join(ttys)}); "
                                          f"it may run in cmux. Ask the user to look for the window titled "
                                          f"'Hermes ... wants to run a command'."}


OPEN_GRACE_S = 2.0  # after an osascript error, how long to watch for the window's runner before trying the next app


# action=enter (agent-7e5ac22ea5): an owner flow (the cred-relay OAuth recipe and the like) gates each browser step
# with `read` ("... then press Enter here."). The user works in chat and says "done" there; the window never hears
# it. Enter presses Return once in the job's own window (same exact-tty match as focus), so he doesn't have to
# switch windows to confirm twice. It types no text, so a code or password never passes through it, and it only
# acts when the command is running and its last output line asks for Enter/Return: never at the run/decline step,
# a password prompt or a y/N question.
_ENTER_PROMPT = re.compile(r"\b(press|hit|type)\s+(the\s+)?(enter|return)\b|\b(enter|return)\s+to\s+"
                           r"(continue|proceed|resume|finish)\b|\[(enter|return)\]", re.I)
ENTER_TAIL_BYTES = 4096

_ENTER_SCRIPT = """
set want to {tty}
if application "iTerm" is running then
  tell application "iTerm"
    repeat with w in windows
      repeat with t in tabs of w
        repeat with s in sessions of t
          if tty of s is want then
            tell s to write text ""
            return "iTerm"
          end if
        end repeat
      end repeat
    end repeat
  end tell
end if
if application "Terminal" is running then
  tell application "Terminal"
    repeat with w in windows
      repeat with t in tabs of w
        if tty of t is want then
          do script "" in t
          return "Terminal"
        end if
      end repeat
    end repeat
  end tell
end if
return ""
"""


def _waiting_line(job: Path) -> str:
    """The last non-blank line the job's command printed (what its window is showing), else ""."""
    try:
        with open(job / "output.log", "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - _ut.ENTER_TAIL_BYTES))
            raw = f.read().decode(errors="replace")
    except OSError:
        return ""
    lines = [ln.strip() for ln in _ut.clean_output(raw).replace("\r", "\n").split("\n") if ln.strip()]
    return lines[-1] if lines else ""


def press_enter(job: Path) -> dict:
    """Press Return once in a running job's window whose last line asks for it. Types nothing else."""
    st = _ut.read_status(job)
    status = st.get("status") or "pending"
    base = {"job_id": job.name, "status": status if status in _ut.FINAL or status == "running" else "pending"}
    if status in _ut.FINAL:
        return {**base, "ok": False, "error": f"job already ended ({status}); nothing is waiting for Enter. Read its "
                                              f"result with job_id instead."}
    if status != "running":
        return {**base, "ok": False, "error": "the command has not started (the window is at its run/decline step); "
                                              "enter only answers a running command's 'press Enter' prompt. Not "
                                              "pressed."}
    line = _ut._waiting_line(job)
    if not _ut._ENTER_PROMPT.search(line):
        return {**base, "ok": False, "prompt": line,
                "error": f"the window's last line does not ask for Enter/Return ({line[-200:]!r}); not pressed. "
                         f"Only the user can answer other prompts: use action=focus to bring the window forward."}
    ttys = [t for pid, start in _ut.runner_idents(job).items() if _ut._same_process(pid, start) for t in [_ut._tty_of(pid)] if t]
    if not ttys:
        return {**base, "ok": False, "error": "no live window runs this job (its runner is gone or never started)"}
    for tty in dict.fromkeys(ttys):
        try:
            app = _ut._osascript_out(_ut._ENTER_SCRIPT.replace("{tty}", _ut._osa_quote(tty)))
        except _ut.OpenFailed as e:
            return {**base, "ok": False, "error": f"could not press Enter in the window: {e}"}
        if app:
            return {**base, "ok": True, "pressed": app, "tty": tty, "prompt": line,
                    "note": f"Pressed Return once in the job's {app} window (it answered: {line[-200:]!r}). Keep "
                            f"waiting with job_id; don't ask the user to press it too."}
    return {**base, "ok": False, "error": f"no iTerm or Terminal window has the job's tty ({', '.join(ttys)}); "
                                          f"not pressed. Ask the user to press Enter in the window titled "
                                          f"'Hermes ... wants to run a command' (action=focus brings it forward)."}


def window_started(job: Path) -> bool:
    """Evidence a runner exists for this job: it announced itself, took the start gate, or wrote a status."""
    return ((job / "opened").exists() or (job / "start.lock").exists()
            or _ut.read_status(job).get("status") not in ("waiting_for_user", "unknown"))


def _await_window(job: Path, secs: float) -> bool:
    deadline = _ut.time.time() + secs
    while True:
        if _ut.window_started(job):
            return True
        if _ut.time.time() >= deadline:
            return False
        _ut.time.sleep(0.1)


def _signed_opener_python() -> Path | None:
    """Optional installed app; never request a grant or install an app here."""
    import plistlib

    app = Path(os.environ.get("HERMES_USER_TERMINAL_OPENER_APP") or
               str(Path.home() / "Applications" / "Hermes Python.app"))
    try:
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        binary = app / "Contents/MacOS" / info["CFBundleExecutable"]
        if binary.is_file():
            return binary
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _open_via_launchd(job: Path, python: Path, caller: dict) -> str:
    """Relay only opening, not job ownership, to a one-shot GUI launchd process."""
    import plistlib

    job = job.resolve()
    label = "org.hermes.user-terminal.opener." + uuid.uuid4().hex
    target = f"gui/{os.getuid()}/{label}"
    result = job / "opener-result.json"
    plist = job / "opener.plist"
    env = {k: v for k, v in _ut.launch_env().items() if k in
           ("HOME", "PATH", "HERMES_HOME", "HERMES_USER_TERMINAL", "HERMES_USER_TERMINAL_OPENER_APP")}
    plist.write_bytes(plistlib.dumps({
        "Label": label, "ProgramArguments": [str(python), str(Path(_ut.__file__).resolve()), "--open-window", str(job)],
        "RunAtLoad": True, "KeepAlive": False, "EnvironmentVariables": env,
        "StandardOutPath": str(job / "opener.log"), "StandardErrorPath": str(job / "opener.log"),
    }))
    try:
        subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)],
                       check=True, capture_output=True, text=True, timeout=10)
        deadline = _ut.time.monotonic() + 3 * (_ut.OSA_TIMEOUT + _ut.OPEN_GRACE_S) + 20
        while _ut.time.monotonic() < deadline:
            if result.exists():
                data = json.loads(result.read_text())
                if data.get("ok"):
                    return data["terminal"]
                cls = _ut.OpenTimedOut if data.get("consent_pending") else _ut.OpenFailed
                raise cls(data.get("error") or "signed opener failed", data.get("diagnosis") or caller)
            if _ut.window_started(job):
                return "signed app (runner started)"
            _ut.time.sleep(0.1)
        try:
            caller = json.loads((job / "opener-responsibility.json").read_text())
        except (OSError, ValueError):
            pass
        raise _ut.OpenFailed("signed opener timed out. " + _ut._diagnosis_text(caller), caller)
    except subprocess.SubprocessError as e:
        raise _ut.OpenFailed(f"signed opener launch failed: {e}. " + _ut._diagnosis_text(caller), caller) from e
    finally:
        # No persistent job/service, including on failure. A late runner still shares start.lock.
        try:
            subprocess.run(["/bin/launchctl", "bootout", target], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as e:
            _ut.log.warning("user_terminal: opener cleanup failed for %s: %s", target, e)


def open_window(job: Path) -> str:
    _, owner = _ut._job_meta_owner(job)
    if owner.get("board_backend") == "cp":
        _ut._cp_open_guard(job)
    else:
        refusal = _ut._card_lifecycle_refusal(owner)
        if refusal:
            raise RuntimeError(refusal)
    python = _ut._signed_opener_python()
    if python is None:
        return _ut._open_window_direct(job)
    caller = _ut.osa_diagnosis()
    (job / "opener-caller.json").write_text(json.dumps(caller))
    responsible = (caller.get("responsible_process") or {}).get("path")
    if python is not None and (not responsible or Path(responsible).resolve() != python.resolve()):
        return _ut._open_via_launchd(job, python, caller)
    return _ut._open_window_direct(job)


def opener_main(job: Path) -> int:
    """Fresh signed process: record actual OS responsibility before any Apple Events."""
    diagnosis = _ut.osa_diagnosis()
    (job / "opener-responsibility.json").write_text(json.dumps(diagnosis))
    try:
        python = _ut._signed_opener_python()
        responsible = (diagnosis.get("responsible_process") or {}).get("path")
        if python is None or not responsible or Path(responsible).resolve() != python.resolve():
            raise _ut.OpenFailed("launchd opener did not acquire signed-app responsibility", diagnosis)
        result = {"ok": True, "terminal": _ut._open_window_direct(job), "diagnosis": diagnosis}
    except Exception as e:
        result = {"ok": False, "error": str(e), "diagnosis": getattr(e, "diagnosis", None) or diagnosis,
                  "consent_pending": isinstance(e, _ut.OpenTimedOut)}
    tmp = job / "opener-result.tmp"
    tmp.write_text(json.dumps(result))
    tmp.replace(job / "opener-result.json")
    return 0 if result["ok"] else 1


def _open_window_direct(job: Path) -> str:
    """Open one window running this job. An opener that raises after its window started (osascript timed out
    centring it, say) counts as opened: the next app is never tried, so the job never gets a second window.
    osascript errors get a bounded OPEN_GRACE_S watch for a late window; other errors are checked once."""
    _, owner = _ut._job_meta_owner(job)
    if owner.get("board_backend") == "cp":
        _ut._cp_open_guard(job)
    else:
        refusal = _ut._card_lifecycle_refusal(owner)
        if refusal:
            raise RuntimeError(refusal)
    run_cmd = shlex.join(_ut.launch_argv(
        ["/bin/bash", str(job / "runner.sh"), str(job)]))
    shell_cmd = run_cmd + "; exit"  # established shell-only transport quoting
    errors, diagnosis, timed_out = [], None, False
    names = {"cmux": "cmux", "iterm": "iTerm", "terminal": "Terminal"}
    for k in _ut.terminal_order():
        try:
            if k == "cmux":
                return _ut._open_cmux(shell_cmd, "Hermes: confirm command")
            if k == "iterm":
                return _ut._open_iterm(run_cmd)  # iTerm execs it directly, no shell
            if k == "terminal":
                return _ut._open_terminal_app(shell_cmd)
        except Exception as e:  # fall through to the next terminal, unless this one's window started anyway
            errors.append(f"{k}: {e}")
            diagnosis = getattr(e, "diagnosis", None) or diagnosis
            timed_out = timed_out or isinstance(e, _ut.OpenTimedOut)
            if _ut._await_window(job, _ut.OPEN_GRACE_S if isinstance(e, _ut.OpenFailed) else 0):
                try:
                    (job / "open_warning.txt").write_text("; ".join(errors))
                except OSError:
                    pass
                return names.get(k, k)
    # One opener hung (a consent prompt pending for that app) is enough to wait: the user's click makes it work.
    raise (_ut.OpenTimedOut if timed_out else _ut.OpenFailed)("; ".join(errors) or "no terminal available", diagnosis)


# ---------------------------------------------------------------- awaiting macOS consent
# osascript hangs while macOS asks "<app> wants access to control Terminal". The job then waits awaiting_consent
# (JOB/awaiting_consent.json; status.json stays waiting_for_user, so the runner's gates are unchanged) and its
# watchdog retries the open every CONSENT_RETRY_S, one osascript at a time, until the window opens, max wait
# expires (failed, as before) or the job is withdrawn. A real osascript error (denied, -1743) fails at once.

CONSENT_RETRY_S = 15.0
CONSENT_FILE = "awaiting_consent.json"
CONSENT_NEXT = ("macOS is showing a permission prompt (\"... wants access to control Terminal/iTerm\") on the user's "
                "screen. Ask the user to click OK on the prompt; the password window then opens by itself (Hermes "
                "retries every 15 s until user_terminal.max_wait_minutes). Do not ask them to unblock or reply. "
                "Call run_in_user_terminal with this job_id to keep waiting for the result.")


def read_consent(job: Path) -> dict | None:
    try:
        d = json.loads((job / _ut.CONSENT_FILE).read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write_consent(job: Path, d: dict) -> None:
    tmp = job / f".consent.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(d))
    os.replace(tmp, job / _ut.CONSENT_FILE)


def awaiting_consent(job: Path) -> dict | None:
    """The consent record while the job still waits on it: no window yet, not final, no successful open yet."""
    d = _ut.read_consent(job)
    if not d or d.get("opened_at") or _ut.window_started(job) or _ut.read_status(job).get("status") in _ut.FINAL:
        return None
    return d


def mark_awaiting_consent(job: Path, e: Exception) -> dict:
    prev = _ut.read_consent(job) or {}
    now = _ut.time.time()
    d = {"since": prev.get("since") or now, "last_try": now, "attempts": int(prev.get("attempts") or 0) + 1,
         "error": str(e), "diagnosis": getattr(e, "diagnosis", None) or prev.get("diagnosis")}
    _ut._write_consent(job, d)
    return d


def retry_consent_open(job: Path) -> str | None:
    """One retry of an open that hung on a consent prompt: at most every CONSENT_RETRY_S, one at a time (flock on
    JOB/consent.lock). Returns "opened", "waiting", "failed", or None when there was nothing to do."""
    import fcntl

    d = _ut.awaiting_consent(job)
    if d is None or (job / "withdraw").exists():
        return None
    if _ut.time.time() - float(d.get("last_try") or 0) < _ut.CONSENT_RETRY_S:
        return None
    try:
        lf = open(job / "consent.lock", "a")
    except OSError:
        return None
    try:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None  # another retry is in flight
        if _ut.awaiting_consent(job) is None or (job / "withdraw").exists():
            return None
        try:
            where = _ut.open_window(job)
        except _ut.OpenTimedOut as e:
            if _ut.window_started(job):
                return "opened"
            _ut.mark_awaiting_consent(job, e)
            return "waiting"
        except Exception as e:  # denied (-1743) or another real error: final, as before this wait existed
            _ut.fail_job(job, f"could not open a terminal window: {e}", getattr(e, "diagnosis", None))
            return "failed"
        _ut._write_consent(job, {**(_ut.read_consent(job) or {}), "opened_at": _ut.time.time(), "terminal": where})
        _ut.log.info("user_terminal: %s opened after macOS consent (%s)", job.name, where)
        return "opened"
    finally:
        lf.close()


_EXPORTS = (
    "ITERM_APPS",
    "_has_iterm",
    "terminal_order",
    "launch_env",
    "launch_argv",
    "watchdog_environment",
    "_cmux",
    "_open_cmux",
    "_osa_quote",
    "COLS",
    "ROWS",
    "_CENTER",
    "_center",
    "OSA_TIMEOUT",
    "_responsible_pid",
    "_proc_info",
    "osa_diagnosis",
    "_diagnosis_text",
    "OpenFailed",
    "OpenTimedOut",
    "_osascript",
    "_open_terminal_app",
    "_open_iterm",
    "FOCUS_HINT",
    "_FOCUS_SCRIPT",
    "_tty_of",
    "_osascript_out",
    "focus_window",
    "OPEN_GRACE_S",
    "_ENTER_PROMPT",
    "ENTER_TAIL_BYTES",
    "_ENTER_SCRIPT",
    "_waiting_line",
    "press_enter",
    "window_started",
    "_await_window",
    "_signed_opener_python",
    "_open_via_launchd",
    "open_window",
    "opener_main",
    "_open_window_direct",
    "CONSENT_RETRY_S",
    "CONSENT_FILE",
    "CONSENT_NEXT",
    "read_consent",
    "_write_consent",
    "awaiting_consent",
    "mark_awaiting_consent",
    "retry_consent_open",
)
