"""user-terminal — run a command in a real terminal window on the user's screen.

Instead of telling the user "please run X in your terminal", the agent calls ``run_in_user_terminal``.
The plugin opens a terminal window (iTerm if installed, else Terminal.app, else cmux), shows why the agent
wants to run the command, the working directory and the exact command, and runs it right away (the user
asked for no y/N step: they always said yes). Ctrl-C in the window cancels it. Config
``user_terminal.confirm`` (env ``HERMES_USER_TERMINAL_CONFIRM``) = ``off`` (default) | ``remote`` (ask
``Run it? [y/N]`` only for jobs relayed from another gateway) | ``all``. The command runs in a real TTY (so sudo passwords, OAuth device codes, interactive
logins and TCC prompts all work, with the terminal's permissions). The tool waits for the outcome and
returns the exit code plus the captured output to the agent.

Jobs live in ``<hermes home>/cache/user-terminal/<job_id>/``:
  meta.json   reason / cwd / command (shown by the runner)
  cmd.sh      the command, verbatim
  runner.sh   the show-and-run script the window executes
  confirm     present -> the runner asks y/N first (see confirm_mode)
  output.log  everything printed while the command ran (via script(1))
  status.json {"status": "waiting_for_user"|"running"|"ran"|"declined"|"failed"|"withdrawn"|"abandoned", ...}
              "failed" = every opener errored and no window started the command (with the opener error, job_id
              and any osascript diagnosis). It is written only by fail_job() after it wins start.lock, so "nothing
              ran" is proven, never assumed. A job with no window after LAUNCH_GRACE_S (openers long done) is fenced
              (start.lock owner "fence <pid>") and then "abandoned"; so is one whose window died.
  awaiting_consent.json  {"since", "last_try", "attempts", "error", "diagnosis", "opened_at"?}: an opener's
              osascript timed out (a pending macOS Automation consent prompt). status.json stays waiting_for_user;
              results report status "awaiting_consent" with `next` (the one human step). The watchdog retries the
              open every CONSENT_RETRY_S (flock consent.lock, one at a time) until it opens (opened_at), max wait
              expires (failed) or the job is withdrawn. A non-zero osascript exit still fails at once.
  opened      one line per runner that started (a window exists); the opener stops trying other apps once
              it sees this, even if its osascript call then errored (e.g. timed out centring the window)
  start.lock  the single-start gate (atomic mkdir; owner file says who). runner.sh takes it right before it
              runs the command (after any y/N) or records a decline; fail_job() takes it before declaring
              failed. Only the winner acts: a second window, or a window that opens after Hermes gave up,
              runs nothing, and fail_job() never overwrites a running/ran/declined job.
  open_warning.txt  the opener's error when its window started anyway (returned as opener_warning)
  origin.txt  who asked, for a request relayed from another gateway (shown by the runner)
  meta.json   also carries ``owner`` = {kind: card, board, task_id, run_id} (HERMES_KANBAN_TASK, else
              HERMES_KANBAN_WORKER_TASK; read before launch_env() strips them) | {kind: session, session_id} |
              {kind: relayed}; ``board_db`` (resolved by core kanban_db_path when importable) and
              ``max_wait_minutes`` (resolved at creation: the detached watchdog may not import Hermes config);
              ``board_event_cursor`` = the board's MAX(task_events.id) at creation ("unblocked after this request"
              means a later id; jobs without it fall back to created_at >= the creation second).
              create_job() records the owner itself.
  owner.json  legacy sidecar of the owner ({kind: kanban, task, run_id, board, db}); read only when meta has none
  attachment.json  the owning card's run that re-attached (see Owned prompts); attachment.lock guards its writes
  runners     one line per runner: "pid lstart" (its identity; ps run with LC_ALL=C TZ=UTC on both sides so a
              window's locale/zone cannot make a live runner look dead). Signals go only to a pid whose current
              start time matches; a pid with no recorded identity (legacy job) is never signalled.
  watchdog.lock  the job's single watchdog (atomic mkdir; owner = "pid lstart"); watchdog.log its stderr
  withdraw    the withdrawal marker; holds the reason. A runner that starts while it exists refuses.
  final.lock  the final-outcome gate (atomic mkdir; result.json inside). ran/declined (runner), failed,
              withdrawn and abandoned (Python) are written only by its winner, so a withdrawal is never
              overwritten by "ran".
  cmd.pgid    "pgid lstart" of the command's process group (script(1)'s session leader) so a withdrawal kills it,
              children included, only while the leader's start time still matches

Owned prompts: each job gets one detached job-local watchdog (this file run with --watchdog, polling every 15 s,
bounded to max age + 2 min). handle() spawns it and runner.sh starts it (and waits for it) before the command,
so a job made by create_job() directly is covered too; watchdog.lock keeps it to one per job. Every
run_in_user_terminal call (new or resume) also sweeps jobs, including final outcomes whose blocked asks still
need reconciliation, so old jobs without a watchdog are
reconciled: no window after LAUNCH_GRACE_S -> start gate fenced, then abandoned (nothing ran). It withdraws the job
at once when the owning card is done/archived or a later unattached run ends with completed, blocked, scheduled
or review_requested. All other outcomes (including NULL/unknown) get grace, not immediate withdrawal. Board
sqlite is opened mode=ro + query_only; a card still blocked on the same run keeps its prompt. An ``unblocked``
event after the acknowledged event cursor, or any later run, starts the re-attach
grace ``user_terminal.reattach_grace_minutes`` (default 10, env HERMES_USER_TERMINAL_REATTACH_GRACE_MINUTES; resolved
at creation into meta.json), measured from the earliest such board event so polls never extend it; past it the job
is withdrawn. The owning card's current live run re-attaches with run_in_user_terminal(job_id=...): before any
sweep/check, attach_job() writes JOB/attachment.json ({task_id, board_db, run_id, event_cursor, attached_at}; tmp +
rename under the attachment.lock mkdir lock; meta.json's original owner never changes), which moves the acknowledged
run/cursor forward. Other cards, other boards and stale or ended runs cannot attach. It also withdraws a job
when it is older than ``user_terminal.max_wait_minutes``
(default 120, env HERMES_USER_TERMINAL_MAX_WAIT_MINUTES; finite and > 0, else 120; reason "expired after N min;
ask again if still needed"); or on ``action: withdraw`` (job_id, reason). Withdrawal
kills the command's process group (e.g. a sudo waiting for its password), keeps the window's TTY, records
status ``withdrawn`` with the reason and prints "Hermes withdrew this request: <reason>. Nothing else to do here."
A runner that died while waiting/running (pid + start time, only once a runner announced itself) -> ``abandoned``;
abandonment is decided before the card and max-age checks. Legacy jobs (runner.sh without the final gate/withdraw
trap) are judged by an argv scan for their runner.sh: while that window lives, withdraw returns
``withdraw: unsupported`` with an error (nothing is claimed withdrawn); once it is gone the job is ``abandoned``.

Terminal choice: iTerm > Terminal.app > cmux; env HERMES_USER_TERMINAL = iterm | terminal | cmux tries that one first.
(cmux is last: its control socket only accepts processes started inside cmux by default.)

Remote mode (a gateway with no screen: Linux/cloud). The same tool is registered, but the handler relays
the job to the owner's Mac through the session-mentions courier: it writes a ``user_terminal`` request into
``<root>/session_mentions/outbox/`` addressed (``route``) to the Mac's device name (config
``user_terminal.device``, env ``HERMES_USER_TERMINAL_DEVICE``, else the only live courier). That Mac's
Desktop courier claims it and calls this plugin's own dashboard routes on the Mac's backend
(``dashboard/plugin_api.py``: ``POST /start``, ``GET /status/<job>``), which run the local path above
(``create_job`` + ``open_window`` + ``wait_for``). The window names the originating
gateway/profile/session. Only the owner's own sessions (desktop/cli/tui/api_server) may call it; a session
on a messaging platform (e.g. Slack on a shared bot) is refused. No live courier for that Mac -> an
immediate error, never a silent wait. ``action: withdraw`` takes a relayed request back: out of the outbox while
unclaimed, else through the Mac (``withdraw_relayed``: tombstone or ``withdraw_job``); see REMOTE.md.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLSET = "user_terminal"
DEFAULT_WAIT = 600
MAX_WAIT = 1800
OUTPUT_TAIL = 12000
CMUX_APP = Path("/Applications/cmux.app")
CMUX_BIN = CMUX_APP / "Contents/Resources/bin/cmux"
log = logging.getLogger("user_terminal")
WATCH_INTERVAL_S = 15.0
RECONCILE_RETRY_INTERVAL_S = 60.0  # the watchdog's own retry of a failed closed-ask reconcile...
RECONCILE_RETRY_WINDOW_S = 600.0  # ...for up to 10 min, then the tool handler's sweep_jobs takes over
WATCHDOG_BUSY_TIMEOUT_S = 30.0  # the detached watchdog's board lock wait (the live board is often busy > 2 s)
LAUNCH_GRACE_S = 90.0  # >= 3 openers x OSA_TIMEOUT (20 s) + open grace: a window that never started by then never will
DEFAULT_MAX_WAIT_MIN = 120.0
DEFAULT_REATTACH_GRACE_MIN = 10.0


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore

        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def jobs_dir(*, create: bool = True) -> Path:
    d = Path(os.environ.get("HERMES_USER_TERMINAL_DIR") or _home() / "cache" / "user-terminal")
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


SCHEMA = {
    "name": "run_in_user_terminal",
    "description": (
        "Run a shell command in a terminal window on the user's screen, where they can type passwords "
        "and answer prompts. Use this whenever you would otherwise ask the user to run a command themselves "
        "— anything needing their password (sudo), an interactive login/OAuth/device code, a TTY prompt, "
        "or their terminal's macOS permissions. It is not an approval gate (no y/N): get a go-ahead in chat "
        "first for anything destructive. Never tell "
        "the user to copy/paste a command; call this instead. The window shows `reason`, `cwd` and the "
        "exact `command`, runs it right away (no y/N step; the user can Ctrl-C it), and this tool returns status "
        "(ran/declined/pending/withdrawn/abandoned), exit_code and the output. Jobs expire after "
        "user_terminal.max_wait_minutes (default 120), including running commands. If a request is no longer "
        "needed, withdraw it immediately: action=withdraw with job_id and reason. A Kanban card's request "
        "survives the card being unblocked or moving to a new run for user_terminal.reattach_grace_minutes "
        "(default 10): the resumed run re-attaches by calling again with the job_id (put it in the block "
        "reason); otherwise it is withdrawn. Card result publication requires explicit typed CP enrollment; "
        "a job ID in prose is not authority. SQLite/in-memory completion mutation is unsupported. "
        "Raw staged CP opening/execution remains unavailable; only the authorized local handler with live supervision and structural enrollment may open. Do not promise a window or automatic "
        "ask creation/enrollment. For an already running job with confirmed typed enrollment only, say: "
        "Authenticate in the window; the card resumes by itself when the command finishes. Unblock = resume without the result; "
        "archive = abandon. A declined command leaves the card blocked. The user can type into the window if the "
        "command prompts. If it is still pending after `wait_s`, call again with only `job_id` to keep waiting. "
        "If the user can't find the window (it opened earlier and is now behind other windows), call "
        "action=focus with the job_id: it brings that exact window to the front. Never hand them a link or the "
        "command instead. If the window's output ends with a prompt to press Enter/Return and the user tells you "
        "in chat that they did that step (\"done\"), call action=enter with the job_id: it presses Return in that "
        "exact window for them. Don't ask them to switch windows to press Enter."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command to run (runs in the user's login shell)."},
            "reason": {"type": "string", "description": "One or two plain sentences shown above the command: why it is needed and what it will do."},
            "cwd": {"type": "string", "description": "Working directory (default: user's home)."},
            "wait_s": {"type": "integer", "description": f"Seconds to wait for the user + command (default {DEFAULT_WAIT}, max {MAX_WAIT})."},
            "job_id": {"type": "string", "description": "Resume waiting on an earlier pending job instead of starting a new one."},
            "enrollment": {"type": "object", "description": "Only with action=enroll: exact CP job/hold/run binding; never infer these from prose.",
                "required": ["card_id", "job_id", "hold_id", "originating_run_id", "expected_card_version", "expected_current_run_id"],
                "additionalProperties": False,
                "properties": {"card_id": {"type": "string"}, "job_id": {"type": "string"},
                    "hold_id": {"type": "string"}, "originating_run_id": {"type": "string"},
                    "expected_card_version": {"type": "integer"},
                    "expected_current_run_id": {"type": ["string", "null"]}}},
            "action": {"type": "string", "enum": ["run", "withdraw", "focus", "enter", "enroll"], "description": "enroll binds a pending card-owned job to an existing CP hold using all exact enrollment fields, without opening/running a window. withdraw (with job_id and reason): take back a request that is no longer needed; the window says so and any running command is stopped. focus (with job_id): bring a pending/running job's window to the front of the user's screen; it changes nothing else. enter (with job_id): press Return once in a running job's window whose last output line asks for Enter/Return, after the user confirmed that step in chat; it types no text and is refused at any other prompt."},
        },
    },
}


CP_REFUSAL_RUNNER = "#!/bin/bash\nprintf '%s\\n' 'CP terminal execution unavailable: live supervision handshake required.' >&2\nexit 78\n"

RUNNER = r"""#!/bin/bash
JOB="$1"
# CP observations/attachments do not authorize unsupervised shell execution.
# Until the runner has an authenticated live supervision handshake, even a
# stale/directly invoked opener must refuse before advertising a window.
if [ -e "$JOB/cp-execution-unavailable" ]; then
  printf '%s\n' 'CP terminal execution unavailable: live supervision handshake required.' >&2
  exit 78
fi
# identity before signals; LC_ALL=C TZ=UTC so it matches Python's _proc_start() whatever the window's locale/zone
printf '%s %s\n' "$$" "$(LC_ALL=C TZ=UTC /bin/ps -o lstart= -p $$ 2>/dev/null | tr -s ' ')" >> "$JOB/runners"
printf '%s\n' "$$" >> "$JOB/opened"   # evidence for the opener: a window exists (stops its fallback)
# The job's watchdog (one per job via watchdog.lock), started and waited for before anything runs.
if [ "${HERMES_USER_TERMINAL_RUNNER_WATCHDOG:-1}" != 0 ] && [ -s "$JOB/watchdog.sh" ]; then
  nohup /bin/bash "$JOB/watchdog.sh" "$JOB" >> "$JOB/watchdog.log" 2>&1 < /dev/null &
  for _ in $(seq 1 30); do [ -d "$JOB/watchdog.lock" ] && break; sleep 0.1; done
fi
B=$'\e[1m'; D=$'\e[2m'; Y=$'\e[33m'; G=$'\e[32m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'
status() { [ -d "$JOB/final.lock" ] && return 0; printf '%s' "$1" > "$JOB/.status.$$.tmp" && mv "$JOB/.status.$$.tmp" "$JOB/status.json"; }
# Final outcome gate shared with withdraw_job()/mark_abandoned() in Python: whoever creates final.lock owns the
# job's final status, so a withdrawal is never overwritten by "ran" (and vice versa).
final() { mkdir "$JOB/final.lock" 2>/dev/null || return 1; printf '%s' "$1" > "$JOB/final.lock/result.json"; printf '%s' "$1" > "$JOB/.status.$$.tmp" && mv "$JOB/.status.$$.tmp" "$JOB/status.json"; }
withdrawn_msg() {
  trap '' USR1  # teardown can notify after script exits; never interrupt/re-enter the close prompt
  echo; echo "${B}${Y}Hermes withdrew this request: $(head -c 2000 "$JOB/withdraw" 2>/dev/null | tr -s '\n' ' ' | sed 's/ *$//'). Nothing else to do here.${N}"
  read -r -t 600 -p "Press Enter to close. " </dev/tty; exit 0
}
trap 'withdrawn_msg' USR1
if [ -e "$JOB/withdraw" ]; then withdrawn_msg; fi   # withdrawn before this window started: never run
refuse() {
  if [ -e "$JOB/withdraw" ]; then withdrawn_msg; fi
  if grep -q '"status": *"failed"' "$JOB/status.json" 2>/dev/null || grep -qE '^(fence|fail_job) ' "$JOB/start.lock/owner" 2>/dev/null; then
    echo "Hermes already gave up on this window (it did not open in time) and told the agent; not running it."
  else
    echo "Another window already took this job; not running it."
  fi
  sleep 2; exit 0
}
# The single-start gate, shared with fail_job() in Python: whoever creates start.lock decides (run, decline or
# failed). mkdir is atomic, so two windows, or a window and Hermes giving up, can never both win.
gate() { mkdir "$JOB/start.lock" 2>/dev/null || refuse; echo "runner $$" > "$JOB/start.lock/owner"; [ -e "$JOB/withdraw" ] && withdrawn_msg; }
if grep -q '"status": *"failed"' "$JOB/status.json" 2>/dev/null; then refuse; fi
if [ -s "$JOB/origin.txt" ]; then printf '\e]0;Hermes (%s) wants to run a command\a' "$(head -n1 "$JOB/origin_short.txt" 2>/dev/null)"; else printf '\e]0;Hermes wants to run a command\a'; fi
clear
W=$(tput cols 2>/dev/null || echo 100); W=$(( W > 120 ? 120 : W )); W=$(( W < 40 ? 40 : W ))
wrap() { fold -s -w $((W - 2)) | sed -e 's/[[:space:]]*$//' -e 's/^/  /'; }
echo "${B}${C}━━━ Hermes wants to run a command ━━━${N}"
echo
if [ -s "$JOB/origin.txt" ]; then echo "${B}${R}From another machine:${N}"; wrap < "$JOB/origin.txt"; echo; fi
if [ -s "$JOB/reason.txt" ]; then echo "${B}Why:${N}"; tr -s ' \n' ' ' < "$JOB/reason_display.txt" | wrap; echo; echo; fi
echo "${B}Where:${N} $(cat "$JOB/cwd_display.txt")"
echo
echo "${B}Command:${N}"
printf '%s' "${Y}"; wrap < "$JOB/cmd_display.txt"; printf '%s' "${N}"
echo
if [ -f "$JOB/confirm" ]; then
  while true; do
    read -r -p "${B}Run it? [y/N]${N} " ans
    case "$ans" in
      y|Y|yes|YES) break ;;
      ""|n|N|no|NO) gate; final '{"status":"declined"}'; echo "${R}Declined — told Hermes.${N}"; sleep 2; exit 0 ;;
    esac
  done
fi
gate   # immediately before running: after the y/N answer, so a job Hermes gave up on meanwhile never runs
status '{"status":"running"}'
[ -f "$JOB/confirm" ] || echo "${D}Running now. Ctrl-C cancels.${N}"
echo "${D}──────────────────────────────────────────${N}"
cd "$(cat "$JOB/cwd.txt")" || { status '{"status":"ran","exit_code":1,"error":"cwd not found"}'; read -r -p "cwd not found. Enter to close. "; exit 1; }
SH="${SHELL:-/bin/zsh}"
# Inside script(1) the bash is a session + process-group leader on the pty: cmd.pgid lets withdraw_job() kill
# the whole command (sleep children, a sudo waiting for its password) while this runner keeps the window's TTY.
# It records its pgid before checking final.lock, so a withdrawal either sees the pgid or this check sees it.
/usr/bin/script -q "$JOB/output.log" /bin/bash -c "echo \$\$ \$(LC_ALL=C TZ=UTC /bin/ps -o lstart= -p \$\$ | tr -s ' ') > \"$JOB/cmd.pgid.tmp\"; mv \"$JOB/cmd.pgid.tmp\" \"$JOB/cmd.pgid\"; [ -d \"$JOB/final.lock\" ] && exit 143; \"$SH\" -l \"$JOB/cmd.sh\"; echo \$? > \"$JOB/rc\""
rc=$(cat "$JOB/rc" 2>/dev/null || echo 1)
final "{\"status\":\"ran\",\"exit_code\":$rc}" || withdrawn_msg
echo "${D}──────────────────────────────────────────${N}"
if [ "$rc" = 0 ]; then echo "${G}✓ Done (exit 0). Output sent to Hermes.${N}"; else echo "${R}✗ Exit $rc. Output sent to Hermes.${N}"; fi
read -r -t 600 -p "Press Enter to close. "
exit 0
"""


def _err(msg: str) -> str:
    return json.dumps({"ok": False, "error": msg})


# ---------------------------------------------------------------- opening a window

ITERM_APPS = (Path("/Applications/iTerm.app"), Path.home() / "Applications/iTerm.app")


def _has_iterm() -> bool:
    return any(p.exists() for p in ITERM_APPS)


def terminal_order() -> list[str]:
    """iTerm if installed, then Terminal.app, then cmux. HERMES_USER_TERMINAL puts one first."""
    order = [k for k, ok in (("iterm", _has_iterm()), ("terminal", True), ("cmux", CMUX_BIN.exists())) if ok]
    want = (os.environ.get("HERMES_USER_TERMINAL") or "").strip().lower()
    if want in order:
        order.remove(want)
        order.insert(0, want)
    return order


# A terminal app launched from a Kanban worker keeps the worker's identity for ever (cmux ran for days as a
# dead card), and every tab it opens inherits it. Plugin subprocesses skip the tool-env scrub, so scrub here.
_FALLBACK_KANBAN_KEYS = (
    "HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID", "HERMES_KANBAN_CLAIM_LOCK",
    "HERMES_KANBAN_GOAL_MODE", "HERMES_KANBAN_GOAL_MAX_TURNS",
)
_EXTRA_IDENTITY_KEYS = ("HERMES_KANBAN_WORKSPACE", "HERMES_KANBAN_WORKER_TASK")


def worker_identity_keys() -> tuple[str, ...]:
    try:
        from agent.delegation_context import KANBAN_ENV_KEYS  # type: ignore

        base = tuple(KANBAN_ENV_KEYS)
    except Exception:
        base = _FALLBACK_KANBAN_KEYS
    return tuple(dict.fromkeys(base + _FALLBACK_KANBAN_KEYS + _EXTRA_IDENTITY_KEYS))


def launch_env() -> dict[str, str]:
    """os.environ without the Kanban worker identity: the environment for every app this plugin launches."""
    drop = set(worker_identity_keys())
    drop.update(k for k in os.environ if k.startswith(('HERMES_CONTROL_PLANE_', 'HERMES_CP_', 'HERMES_AURORA_')))
    env = {k: v for k, v in os.environ.items() if k not in drop}
    import sys
    core = getattr(sys.modules.get("hermes_cli"), "__file__", None)
    if core:
        env["HERMES_USER_TERMINAL_CORE_ROOT"] = str(Path(core).resolve().parent.parent)
    return env


def _unset_prefix() -> str:
    """Shell prefix for a command typed into a terminal that may itself carry a stale worker identity."""
    return "unset " + " ".join(worker_identity_keys()) + "; "


def watchdog_environment() -> dict[str, str]:
    """Host-only completion observer config; never pass this to a terminal app."""
    allowed = ('HERMES_CONTROL_PLANE_URL', 'HERMES_AURORA_CP_URL',
        'HERMES_CONTROL_PLANE_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_AURORA_CP_TOKEN',
        'HERMES_AURORA_PRIMARY', 'HERMES_AURORA_SESSIONS')
    return {**launch_env(), **{k: os.environ[k] for k in allowed if k in os.environ}}


def _env_unset_prefix() -> str:
    """Same, for a command exec'd without a shell (iTerm): env -u KEY ..."""
    return "/usr/bin/env " + " ".join(f"-u {k}" for k in worker_identity_keys()) + " "


def _cmux(*args: str, timeout: float = 5) -> subprocess.CompletedProcess:
    return subprocess.run([str(CMUX_BIN), *args], capture_output=True, text=True, timeout=timeout, env=launch_env())


def _open_cmux(shell_cmd: str, title: str) -> str:
    ok = _cmux("ping").returncode == 0
    if not ok:
        subprocess.run(["open", "-a", str(CMUX_APP)], check=False, env=launch_env())
        for _ in range(40):
            time.sleep(0.5)
            if _cmux("ping").returncode == 0:
                ok = True
                break
    if not ok:
        raise RuntimeError("cmux did not come up")
    out = _cmux("new-workspace", "--command", shell_cmd)
    if out.returncode != 0:
        raise RuntimeError(f"cmux new-workspace failed: {out.stderr.strip() or out.stdout.strip()}")
    m = re.search(r"workspace:\d+|[0-9A-Fa-f-]{36}", out.stdout)
    if m:
        _cmux("rename-workspace", "--workspace", m.group(0), title)
        _cmux("select-workspace", "--workspace", m.group(0))
    subprocess.run(["open", "-a", str(CMUX_APP)], check=False, env=launch_env())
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
    return _CENTER.replace("{app}", _osa_quote(app))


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
    rpid = _responsible_pid(me)
    if rpid is None:
        resp: dict[str, Any] = {"status": "unknown", "why": "responsibility_get_pid_responsible_for_pid unavailable"}
    else:
        info = _proc_info(rpid)
        resp = {"status": "known", "pid": rpid, "source": "responsibility_get_pid_responsible_for_pid",
                "name": Path(info[1]).name if info else None, "path": info[1] if info else None}
    chain, pid = [], me
    for _ in range(8):  # bounded walk
        info = _proc_info(pid)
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
                       timeout=OSA_TIMEOUT, env=launch_env())
    except subprocess.TimeoutExpired:
        d = osa_diagnosis()
        raise OpenTimedOut(f"osascript timed out after {OSA_TIMEOUT}s. {_diagnosis_text(d)}", d) from None
    except subprocess.CalledProcessError as e:
        err = str(e.stderr or e.output or "").strip()
        raise OpenFailed(f"osascript exited {e.returncode}: {err or 'no stderr'}") from None


def _open_terminal_app(shell_cmd: str) -> str:
    script = (f'tell application "Terminal"\nset t to do script {_osa_quote(shell_cmd)}\nset w to front window\n'
              f'set number of columns of w to {COLS}\nset number of rows of w to {ROWS}\nactivate\nend tell\n'
              + _center("Terminal"))
    _osascript(script)
    return "Terminal"


def _open_iterm(shell_cmd: str) -> str:
    script = ('tell application "iTerm"\nactivate\nset w to (create window with default profile command '
              + _osa_quote(shell_cmd) + f')\ntell current session of w\nset columns to {COLS}\nset rows to {ROWS}\n'
              'end tell\nend tell\n' + _center("iTerm"))
    _osascript(script)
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
                              timeout=OSA_TIMEOUT, env=launch_env()).stdout.strip()
    except subprocess.TimeoutExpired:
        raise OpenTimedOut(f"osascript timed out after {OSA_TIMEOUT}s. {_diagnosis_text(osa_diagnosis())}") from None
    except subprocess.CalledProcessError as e:
        raise OpenFailed(f"osascript exited {e.returncode}: {str(e.stderr or '').strip() or 'no stderr'}") from None


def focus_window(job: Path) -> dict:
    """Bring a live job's window to the front. Never starts, answers or withdraws anything."""
    st = read_status(job)
    status = st.get("status") or "pending"
    if status not in FINAL:
        status = "running" if status == "running" else "pending"  # the shape wait_for reports
    base = {"job_id": job.name, "status": status}
    if status in FINAL:
        return {**base, "ok": False, "error": f"job already ended ({status}); there is no waiting window to bring "
                                              f"forward. Read its result with job_id instead."}
    ttys = [t for pid, start in runner_idents(job).items() if _same_process(pid, start) for t in [_tty_of(pid)] if t]
    if not ttys:
        return {**base, "ok": False, "error": "no live window runs this job (its runner is gone or never started)"}
    for tty in dict.fromkeys(ttys):
        try:
            app = _osascript_out(_FOCUS_SCRIPT.replace("{tty}", _osa_quote(tty)))
        except OpenFailed as e:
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
            f.seek(max(0, f.tell() - ENTER_TAIL_BYTES))
            raw = f.read().decode(errors="replace")
    except OSError:
        return ""
    lines = [ln.strip() for ln in clean_output(raw).replace("\r", "\n").split("\n") if ln.strip()]
    return lines[-1] if lines else ""


def press_enter(job: Path) -> dict:
    """Press Return once in a running job's window whose last line asks for it. Types nothing else."""
    st = read_status(job)
    status = st.get("status") or "pending"
    base = {"job_id": job.name, "status": status if status in FINAL or status == "running" else "pending"}
    if status in FINAL:
        return {**base, "ok": False, "error": f"job already ended ({status}); nothing is waiting for Enter. Read its "
                                              f"result with job_id instead."}
    if status != "running":
        return {**base, "ok": False, "error": "the command has not started (the window is at its run/decline step); "
                                              "enter only answers a running command's 'press Enter' prompt. Not "
                                              "pressed."}
    line = _waiting_line(job)
    if not _ENTER_PROMPT.search(line):
        return {**base, "ok": False, "prompt": line,
                "error": f"the window's last line does not ask for Enter/Return ({line[-200:]!r}); not pressed. "
                         f"Only the user can answer other prompts: use action=focus to bring the window forward."}
    ttys = [t for pid, start in runner_idents(job).items() if _same_process(pid, start) for t in [_tty_of(pid)] if t]
    if not ttys:
        return {**base, "ok": False, "error": "no live window runs this job (its runner is gone or never started)"}
    for tty in dict.fromkeys(ttys):
        try:
            app = _osascript_out(_ENTER_SCRIPT.replace("{tty}", _osa_quote(tty)))
        except OpenFailed as e:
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
            or read_status(job).get("status") not in ("waiting_for_user", "unknown"))


def _await_window(job: Path, secs: float) -> bool:
    deadline = time.time() + secs
    while True:
        if window_started(job):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.1)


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
    env = {k: v for k, v in launch_env().items() if k in
           ("HOME", "PATH", "HERMES_HOME", "HERMES_USER_TERMINAL", "HERMES_USER_TERMINAL_OPENER_APP")}
    plist.write_bytes(plistlib.dumps({
        "Label": label, "ProgramArguments": [str(python), str(Path(__file__).resolve()), "--open-window", str(job)],
        "RunAtLoad": True, "KeepAlive": False, "EnvironmentVariables": env,
        "StandardOutPath": str(job / "opener.log"), "StandardErrorPath": str(job / "opener.log"),
    }))
    try:
        subprocess.run(["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)],
                       check=True, capture_output=True, text=True, timeout=10)
        deadline = time.monotonic() + 3 * (OSA_TIMEOUT + OPEN_GRACE_S) + 20
        while time.monotonic() < deadline:
            if result.exists():
                data = json.loads(result.read_text())
                if data.get("ok"):
                    return data["terminal"]
                cls = OpenTimedOut if data.get("consent_pending") else OpenFailed
                raise cls(data.get("error") or "signed opener failed", data.get("diagnosis") or caller)
            if window_started(job):
                return "signed app (runner started)"
            time.sleep(0.1)
        try:
            caller = json.loads((job / "opener-responsibility.json").read_text())
        except (OSError, ValueError):
            pass
        raise OpenFailed("signed opener timed out. " + _diagnosis_text(caller), caller)
    except subprocess.SubprocessError as e:
        raise OpenFailed(f"signed opener launch failed: {e}. " + _diagnosis_text(caller), caller) from e
    finally:
        # No persistent job/service, including on failure. A late runner still shares start.lock.
        try:
            subprocess.run(["/bin/launchctl", "bootout", target], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("user_terminal: opener cleanup failed for %s: %s", target, e)


def open_window(job: Path) -> str:
    _, owner = _job_meta_owner(job)
    if owner.get("board_backend") == "cp":
        _cp_open_guard(job)
    else:
        refusal = _card_lifecycle_refusal(owner)
        if refusal:
            raise RuntimeError(refusal)
    python = _signed_opener_python()
    if python is None:
        return _open_window_direct(job)
    caller = osa_diagnosis()
    (job / "opener-caller.json").write_text(json.dumps(caller))
    responsible = (caller.get("responsible_process") or {}).get("path")
    if python is not None and (not responsible or Path(responsible).resolve() != python.resolve()):
        return _open_via_launchd(job, python, caller)
    return _open_window_direct(job)


def opener_main(job: Path) -> int:
    """Fresh signed process: record actual OS responsibility before any Apple Events."""
    diagnosis = osa_diagnosis()
    (job / "opener-responsibility.json").write_text(json.dumps(diagnosis))
    try:
        python = _signed_opener_python()
        responsible = (diagnosis.get("responsible_process") or {}).get("path")
        if python is None or not responsible or Path(responsible).resolve() != python.resolve():
            raise OpenFailed("launchd opener did not acquire signed-app responsibility", diagnosis)
        result = {"ok": True, "terminal": _open_window_direct(job), "diagnosis": diagnosis}
    except Exception as e:
        result = {"ok": False, "error": str(e), "diagnosis": getattr(e, "diagnosis", None) or diagnosis,
                  "consent_pending": isinstance(e, OpenTimedOut)}
    tmp = job / "opener-result.tmp"
    tmp.write_text(json.dumps(result))
    tmp.replace(job / "opener-result.json")
    return 0 if result["ok"] else 1


def _open_window_direct(job: Path) -> str:
    """Open one window running this job. An opener that raises after its window started (osascript timed out
    centring it, say) counts as opened: the next app is never tried, so the job never gets a second window.
    osascript errors get a bounded OPEN_GRACE_S watch for a late window; other errors are checked once."""
    _, owner = _job_meta_owner(job)
    if owner.get("board_backend") == "cp":
        _cp_open_guard(job)
    else:
        refusal = _card_lifecycle_refusal(owner)
        if refusal:
            raise RuntimeError(refusal)
    run_cmd = f"/bin/bash {shlex.quote(str(job / 'runner.sh'))} {shlex.quote(str(job))}"
    shell_cmd = _unset_prefix() + run_cmd + "; exit"  # typed into an interactive shell (Terminal.app, cmux)
    errors, diagnosis, timed_out = [], None, False
    names = {"cmux": "cmux", "iterm": "iTerm", "terminal": "Terminal"}
    for k in terminal_order():
        try:
            if k == "cmux":
                return _open_cmux(shell_cmd, "Hermes: confirm command")
            if k == "iterm":
                return _open_iterm(_env_unset_prefix() + run_cmd)  # iTerm execs it directly, no shell
            if k == "terminal":
                return _open_terminal_app(shell_cmd)
        except Exception as e:  # fall through to the next terminal, unless this one's window started anyway
            errors.append(f"{k}: {e}")
            diagnosis = getattr(e, "diagnosis", None) or diagnosis
            timed_out = timed_out or isinstance(e, OpenTimedOut)
            if _await_window(job, OPEN_GRACE_S if isinstance(e, OpenFailed) else 0):
                try:
                    (job / "open_warning.txt").write_text("; ".join(errors))
                except OSError:
                    pass
                return names.get(k, k)
    # One opener hung (a consent prompt pending for that app) is enough to wait: the user's click makes it work.
    raise (OpenTimedOut if timed_out else OpenFailed)("; ".join(errors) or "no terminal available", diagnosis)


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
        d = json.loads((job / CONSENT_FILE).read_text())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write_consent(job: Path, d: dict) -> None:
    tmp = job / f".consent.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(d))
    os.replace(tmp, job / CONSENT_FILE)


def awaiting_consent(job: Path) -> dict | None:
    """The consent record while the job still waits on it: no window yet, not final, no successful open yet."""
    d = read_consent(job)
    if not d or d.get("opened_at") or window_started(job) or read_status(job).get("status") in FINAL:
        return None
    return d


def mark_awaiting_consent(job: Path, e: Exception) -> dict:
    prev = read_consent(job) or {}
    now = time.time()
    d = {"since": prev.get("since") or now, "last_try": now, "attempts": int(prev.get("attempts") or 0) + 1,
         "error": str(e), "diagnosis": getattr(e, "diagnosis", None) or prev.get("diagnosis")}
    _write_consent(job, d)
    return d


def retry_consent_open(job: Path) -> str | None:
    """One retry of an open that hung on a consent prompt: at most every CONSENT_RETRY_S, one at a time (flock on
    JOB/consent.lock). Returns "opened", "waiting", "failed", or None when there was nothing to do."""
    import fcntl

    d = awaiting_consent(job)
    if d is None or (job / "withdraw").exists():
        return None
    if time.time() - float(d.get("last_try") or 0) < CONSENT_RETRY_S:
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
        if awaiting_consent(job) is None or (job / "withdraw").exists():
            return None
        try:
            where = open_window(job)
        except OpenTimedOut as e:
            if window_started(job):
                return "opened"
            mark_awaiting_consent(job, e)
            return "waiting"
        except Exception as e:  # denied (-1743) or another real error: final, as before this wait existed
            fail_job(job, f"could not open a terminal window: {e}", getattr(e, "diagnosis", None))
            return "failed"
        _write_consent(job, {**(read_consent(job) or {}), "opened_at": time.time(), "terminal": where})
        log.info("user_terminal: %s opened after macOS consent (%s)", job.name, where)
        return "opened"
    finally:
        lf.close()


# ---------------------------------------------------------------- jobs

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)|\x1b[()][A-Z0-9]")


def clean_output(raw: str) -> str:
    text = _ANSI.sub("", raw).replace("\r\n", "\n")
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
    return _CTRL.sub(sub, str(text or ""))


def origin_lines(origin: dict | None) -> tuple[str, str]:
    """(full text for the window, short label for its title) for a relayed request's origin."""
    if not isinstance(origin, dict) or not origin.get("gateway"):
        return "", ""
    one = lambda k: visible(str(origin.get(k) or "")).replace("\n", " ").strip()[:200]  # noqa: E731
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
    return _home().parent.parent if _home().parent.name == "profiles" else _home()


def board_db_path(board: str) -> str:
    """The board's kanban.db: core ``hermes_cli.kanban_db.kanban_db_path`` when importable (honours the
    HERMES_KANBAN_DB pin, HERMES_KANBAN_HOME and named boards), else the same layout by hand."""
    # This is the creating caller's board, not a cross-board navigation request.
    # Preserve its DB pin even for worker-terminal callers whose TASK was scrubbed.
    pinned = (os.environ.get("HERMES_KANBAN_DB") or "").strip()
    if pinned:
        return str(Path(pinned).expanduser())
    try:
        from hermes_cli.kanban_db import kanban_db_path  # type: ignore

        return str(kanban_db_path(board))
    except Exception:
        pass
    root = _kanban_root()
    return str(root / "kanban.db") if board == "default" else str(root / "kanban" / "boards" / board / "kanban.db")


def _current_board() -> str:
    board = (os.environ.get("HERMES_KANBAN_BOARD") or "").strip()
    if board:
        return board
    try:
        from hermes_cli.kanban_db import get_current_board  # type: ignore

        return str(get_current_board() or "default")
    except Exception:
        return "default"


def job_owner(session_id: str | None = None) -> dict:
    """Capture exact worker identity before launch_env strips it.

    CP-only workers are cards too. Conflicting aliases are not precedence hints:
    refuse rather than selecting a different authority or downgrading to session.
    """
    tasks = {os.environ.get(key, "").strip() for key in (
        "HERMES_CONTROL_PLANE_CARD_ID", "HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK")}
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
        sid = str(session_id or _session_env("HERMES_SESSION_ID") or "")
        return {"kind": "card", "board": _current_board(), "task_id": task,
                "run_id": int(run) if run.isdigit() else (run or None),
                **({"session_id": sid} if sid and run and not run.isdigit() else {})}
    return {"kind": "session", "session_id": str(session_id or _session_env("HERMES_SESSION_ID") or "")}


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
            _card_lifecycle_module().capture(owner, _home().resolve())
        except Exception as exc:
            log.warning("user_terminal: CP card lifecycle unavailable (%s)", type(exc).__name__)
            return CP_CARD_LIFECYCLE_UNAVAILABLE
        return None
    try:
        from persistence_assembly import profile_scope, store_location
    except ImportError:
        return None  # file-only/no-core behavior, with no remote authority
    if store_location(profile_scope(home=_home().resolve())) is None:
        return CP_CARD_LIFECYCLE_UNAVAILABLE
    return None


def create_job(command: str, reason: str, cwd: str, origin: dict | None = None,
               confirm: bool | None = None, owner: dict | None = None) -> Path:
    if owner is None:
        owner = job_owner()
    board_db = None
    if owner.get("kind") == "card":
        try:
            from persistence_assembly import profile_scope, store_location
        except ImportError:
            # Pure job-file usage without core retains local read-only policy;
            # no typed completion mutation is possible in that environment.
            local_file = True
        else:
            local_file = store_location(profile_scope(home=_home().resolve())) is not None
        # A CP profile has no local board authority. Never consult a leftover
        # SQLite board for withdrawal/reattachment of its UUID-owned job.
        if local_file:
            board_db = board_db_path(str(owner.get("board") or "default"))
        else:
            owner = {**owner, "board_backend": "cp"}
            if owner.get("session_id"):
                owner = _card_lifecycle_module().prepare(owner, _home().resolve())
    cursor = board_event_cursor(board_db) if board_db else owner.get("event_cursor")  # before job publication
    job = jobs_dir() / (time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6])
    job.mkdir(mode=0o700, parents=True)

    def write(name: str, text: str) -> None:
        # Set privacy at creation, not with chmod after plaintext has been exposed.
        fd = os.open(job / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(text)

    write("cmd.sh", command.rstrip("\n") + "\n")
    write("cmd_display.txt", visible(command.rstrip("\n")) + "\n")
    write("reason.txt", reason.strip() + "\n" if reason.strip() else "")
    write("reason_display.txt", visible(reason.strip()) + "\n" if reason.strip() else "")
    write("cwd.txt", cwd)
    write("cwd_display.txt", visible(cwd))
    full, short = origin_lines(origin)
    if full:
        write("origin.txt", full)
        write("origin_short.txt", short + "\n")
    if confirm is None:
        mode = confirm_mode()
        confirm = mode == "all" or (mode == "remote" and bool(full))
    if confirm:
        write("confirm", "1\n")
    if owner.get("board_backend") == "cp":
        write("cp-execution-unavailable", "live supervision handshake required\n")
        # Do not emit an executable command runner for an unsupported authority
        # path. Removing a marker cannot turn this stub into execution authority.
        write("runner.sh", CP_REFUSAL_RUNNER)
    else:
        write("runner.sh", RUNNER)
    write("watchdog.sh", _watchdog_script())
    write("status.json", json.dumps({"status": "waiting_for_user"}))
    write("meta.json", json.dumps({"command": command, "reason": reason, "cwd": cwd,
                                                "origin": origin if full else None, "created": time.time(),
                                                "owner": owner, "home": str(_home().resolve()), "board_db": board_db,
                                                "board_event_cursor": cursor,
                                                "max_wait_minutes": max_wait_minutes(),
                                                "reattach_grace_minutes": reattach_grace_minutes()}))
    write("owner.json", json.dumps(_legacy_owner(owner, board_db)))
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


def _interrupted() -> bool:
    try:
        from tools.interrupt import is_interrupted  # type: ignore

        return bool(is_interrupted())
    except Exception:
        return False


def _yield_requested() -> bool:
    """Core's yield contract (tools.interrupt.request_yield): the user sent a chat message while this tool
    waits, so hand control back now. Unlike Stop the job is never killed or withdrawn; the agent answers
    and resumes with job_id. Consumes the request (one message = one early return)."""
    try:
        import threading

        from tools import interrupt as _ti  # type: ignore

        tids = {threading.current_thread().ident}
        acting = getattr(_ti, "acting_for_tid", None)
        if acting is not None:
            tids.add(acting.get())
        return any(_ti.consume_yield(t) for t in tids if t is not None)
    except Exception:
        return False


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
    return line if _ENTER_PROMPT.search(line) else ""


def yield_note(result: dict) -> str:
    """YIELD_NOTE, plus the action=enter instruction when the window is waiting for Enter (sets waiting_for_enter)."""
    line = enter_wait_line(result.get("output"), result.get("status"))
    if not line:
        return YIELD_NOTE
    result["waiting_for_enter"] = line
    return (YIELD_NOTE + f" The window is waiting for Enter ({line[-200:]!r}). If the user's message says that step "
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
    _write_status(job, st)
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
                             timeout=2, env=None if inherit else _ps_env()).stdout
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
    cur = _proc_start(pid)
    return bool(cur) and (cur == lstart or _proc_start(pid, inherit=True) == lstart)


def _cmd_ident(job: Path) -> tuple[int, str] | None:
    try:
        return _parse_ident((job / "cmd.pgid").read_text().strip())
    except OSError:
        return None


def runner_idents(job: Path) -> dict[int, str]:
    """Runner pid -> start time, as each runner recorded itself (JOB/runners). Legacy jobs have none."""
    out: dict[int, str] = {}
    try:
        for line in (job / "runners").read_text().splitlines():
            ident = _parse_ident(line)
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
                             env=_ps_env())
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
    if _pid_alive(pgid):  # the leader pid is held by a process that is not the recorded leader: a reused pid,
        return False      # and any group/session it leads is not ours
    born = _lstart_epoch(lstart)
    members = _group_members(pgid)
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
        start = _proc_start(pid)
        if not start:
            continue  # exited meanwhile
        t = _lstart_epoch(start)
        if t is None or t < born:
            return False
    return True


def _group_signalable(ident: tuple[int, str]) -> bool:
    return _same_process(*ident) or _leaderless_group_verified(ident)


def _kill_command(job: Path, secs: float = 3.0) -> None:
    """Kill the command's process group (script(1)'s session leader and every child, e.g. sleep or a waiting
    sudo), then tell the runner (SIGUSR1) to show the withdrawal; the runner and its window stay open. Only a
    verified group is signalled: its recorded leader (pid + start time) still matches, or, once the leader has
    exited, every remaining member is in the recorded session and started no earlier than the leader. Never a
    bare pid, never this process's own group. SIGTERM, then SIGKILL after ``secs`` while any member remains (a
    member can outlive the leader by ignoring or deferring TERM, e.g. sudo inside pam_authenticate).

    Callers hold final.lock. The command's shell writes cmd.pgid and only then checks final.lock (exit if taken),
    so one read here is race-free: no cmd.pgid now means the command either never starts or ends by itself."""
    ident = _cmd_ident(job)
    if ident and ident[0] != os.getpgrp() and _group_signalable(ident):
        try:
            os.killpg(ident[0], signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        deadline = time.time() + secs
        while time.time() < deadline and (_same_process(*ident) or _group_members(ident[0]) != []):
            time.sleep(0.1)
        if _group_signalable(ident):
            try:
                os.killpg(ident[0], signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    for rp, start in runner_idents(job).items():
        if _same_process(rp, start):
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
        if runner == CP_REFUSAL_RUNNER:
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
                             env=_ps_env())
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
        _write_status(job, st)


def _cancel_unbound_structural_setup(job: Path) -> None:
    """Best-effort exact cancellation; a failed read leaves durable retry intent."""
    if ((job / 'terminal-structural-request.json').exists()
            and not (job / 'terminal-enrollment-confirmed.json').exists()):
        try:
            _cp_flow_module().module('structural_enrollment').compensate_setup(job,
                _home().resolve(), save=_completion_module().save)
        except Exception:
            log.warning('user_terminal: exact structural cancellation pending')


def withdraw_job(job: Path, reason: str) -> dict:
    """Withdraw a job that is still waiting or running: marker JOB/withdraw (holds the reason; a runner that
    starts later refuses), then the final gate, then kill the command group and tell the runner. A job that
    already ended (ran/declined/failed/abandoned) keeps its outcome."""
    reason = " ".join(str(reason or "withdrawn by Hermes").split())[:500] or "withdrawn by Hermes"
    st = read_status(job)
    if st.get("status") in FINAL:
        _cancel_unbound_structural_setup(job)
        return st
    if is_legacy_job(job):
        if legacy_runner_live(job):  # honest: no marker, no final gate; the old window keeps its job
            return {**st, "job_id": job.name, "withdraw": "unsupported", "error": LEGACY_UNSUPPORTED}
        if _legacy_started(job, st):
            return mark_abandoned(job, "the terminal window closed before the command finished")
    if not (job / "withdraw").exists():
        tmp = job / f".withdraw.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(reason)
        os.replace(tmp, job / "withdraw")
    else:
        reason = (job / "withdraw").read_text().strip() or reason
    new = {"status": "withdrawn", "reason": reason, "job_id": job.name}
    if not _take_final(job, new):
        return read_status(job)
    try:  # take the start gate too, so a window that has not started yet refuses
        (job / "start.lock").mkdir()
        (job / "start.lock" / "owner").write_text(f"withdraw_job {os.getpid()}\n")
    except FileExistsError:
        pass
    _kill_command(job)
    _settle_status(job, new)
    _cancel_unbound_structural_setup(job)
    return new


def mark_abandoned(job: Path, why: str) -> dict:
    st = {"status": "abandoned", "reason": why, "job_id": job.name}
    if _take_final(job, st):
        _kill_command(job, 1.0)
        _settle_status(job, st)
        return st
    return read_status(job)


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
    f = _valid_minutes(v)
    if f is None:
        if str(v).strip():
            log.warning("user_terminal.max_wait_minutes=%r is not a finite positive number; using %g", v,
                        DEFAULT_MAX_WAIT_MIN)
        return DEFAULT_MAX_WAIT_MIN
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
    f = _valid_minutes(v)
    if f is None:
        if str(v).strip():
            log.warning("user_terminal.reattach_grace_minutes=%r is not a finite positive number; using %g", v,
                        DEFAULT_REATTACH_GRACE_MIN)
        return DEFAULT_REATTACH_GRACE_MIN
    return f


def expiry_reason(minutes: float) -> str:
    return f"expired after {minutes:g} min; ask again if still needed"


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


def _ro_connect(path: Any, timeout: float = 2, *, check_same_thread: bool = True, retained: bool = False):
    """Read-only open of a live board: URI with metacharacters escaped, mode=ro first; a WAL db
    whose -wal/-shm sidecars are gone falls back to mode=rw (never rwc: a missing db is never created)
    with PRAGMA query_only=ON, which never writes rows.
    ``retained=True`` (a connection kept across sweeps) opens through core's guarded, WAL-generation-registered
    reader when core has one (``kanban_generation.open_ro``); older cores use the shared open below."""
    if retained:
        try:
            from hermes_cli.kanban_generation import open_ro
        except ImportError:
            # Current core's public tracked reader is thread-affine. The
            # shared cache therefore owns it on a dedicated thread, including
            # cursor fetch/close and synchronous cross-thread retirement.
            try:
                from hermes_cli.plugin_session import connect_tracked_readonly  # noqa: F401
            except ImportError:
                pass  # no-core compatibility: shared query-only opener below
            else:
                observer = _load_helper_vars(str(Path(__file__).with_name('tracked_observer.py')))['TrackedObserver']
                return observer(path, timeout)
        else:
            return open_ro(Path(path), check_same_thread=check_same_thread)
    return _sqlite_ro_connect(path, timeout=timeout, check_same_thread=check_same_thread)


def board_event_cursor(db: str | None) -> int | None:
    """The board's newest task_events id right now (None when unreadable): events after it are newer than the
    request, which a whole-second created_at cannot tell within the same second."""
    import sqlite3

    if not db or not Path(db).exists():
        return None
    con = None
    try:
        con = _ro_connect(db)
        return int(con.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0])
    except (sqlite3.Error, TypeError, ValueError) as e:
        log.warning("user_terminal: could not read the event cursor of board db %s: %s", db, e)
        return None
    finally:
        if con is not None:
            con.close()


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
    import sqlite3

    if owner.get("board_backend") == "cp":
        lifecycle = _card_lifecycle_module()
        try:
            snapshot = lifecycle.capture(owner, _home().resolve())
        except Exception as exc:
            raise RuntimeError(CP_CARD_LIFECYCLE_UNAVAILABLE) from exc
        return lifecycle.reason(snapshot, owner, created,
            attachment, _valid_minutes(grace_minutes) or reattach_grace_minutes(),
            time.time() if now is None else now)
    refusal = _card_lifecycle_refusal(owner)
    if refusal:
        raise RuntimeError(refusal)
    task, db = owner.get("task_id") or owner.get("task"), owner.get("db")
    if not task or not db:
        return None
    if not Path(db).exists():
        log.warning("user_terminal: board db %s for card %s does not exist", db, task)
        return None
    att = attachment or {}
    grace = _valid_minutes(grace_minutes) or reattach_grace_minutes()
    now = time.time() if now is None else now
    con = None
    try:
        con = _ro_connect(db)
        row = con.execute("SELECT status, current_run_id FROM tasks WHERE id=?", (task,)).fetchone()
        if not row:
            return None
        status, cur = row
        if status in ("done", "completed", "archived"):
            return f"card {task} is {status}"
        pending: list[tuple[float, str]] = []  # (board time it started, reason once the grace is over)
        cursor = _as_int(att.get("event_cursor")) if att else _as_int(owner.get("event_cursor"))
        if cursor is not None:  # exact: events written after the request / the last attach
            ev = con.execute("SELECT MIN(created_at) FROM task_events WHERE task_id=? AND kind='unblocked' AND id>?",
                             (task, cursor)).fetchone()
        else:  # jobs from before the cursor: whole-second timestamp (an unblock in the same second counts)
            ev = con.execute("SELECT MIN(created_at) FROM task_events WHERE task_id=? AND kind='unblocked' AND "
                             "created_at>=?", (task, int(created))).fetchone()
        if ev and ev[0] is not None:
            pending.append((float(ev[0]), f"card {task} was unblocked"))
        mine = _as_int(att.get("run_id")) if att else None
        if mine is None:
            mine = owner.get("run_id")
            mine = int(mine) if isinstance(mine, (int, str)) and str(mine).isdigit() else None
        if mine is not None:
            if _has_table(con, "task_runs"):
                for rid, started, ended, outcome in con.execute(
                        "SELECT id, started_at, ended_at, outcome FROM task_runs WHERE task_id=? AND id>? ORDER BY id",
                        (task, mine)).fetchall():
                    if ended is not None and outcome in _UNATTACHED_STOP_OUTCOMES:
                        return (f"card {task}'s later run {rid} ended ({outcome or 'no outcome'}) without "
                                f"re-attaching to this request")
                    pending.append((float(started if started is not None else created),
                                    f"card {task} moved on to a newer run ({rid})"))
            elif cur is not None and int(cur) > mine:  # a board without task_runs: the run's first event
                ev = con.execute("SELECT MIN(created_at) FROM task_events WHERE task_id=? AND run_id=?",
                                 (task, int(cur))).fetchone()
                start = float(ev[0]) if ev and ev[0] is not None else created
                pending.append((start, f"card {task} moved on to a newer run ({cur})"))
        if pending:
            start, what = min(pending)
            if now - start >= grace * 60:
                return (f"{what} {max(0.0, (now - start) / 60):.0f} min ago and no run re-attached to this "
                        f"request within the {grace:g} min grace")
        return None
    except sqlite3.Error as e:
        log.warning("user_terminal: could not read board db %s for card %s: %s", db, task, e)
        return None
    finally:
        if con is not None:
            con.close()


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
        _, owner = _job_meta_owner(job)
    if owner.get("board_backend") == "cp":
        exact = {"store_id": owner.get("store_id"), "session_id": owner.get("session_id"),
                 "profile_name": owner.get("profile_name"), "card_id": owner.get("task_id"),
                 "job_id": job.name}
        if (any(not v or att.get(k) != v for k, v in exact.items())
                or not isinstance(att.get("run_id"), str) or type(att.get("event_cursor")) is not int):
            raise PermissionError("foreign or malformed CP terminal attachment")
        return att
    if _as_int(att.get("run_id")) is None:
        return None
    task = owner.get("task_id") or owner.get("task")
    if not task or att.get("task_id") != task or not _same_db(att.get("board_db"), owner.get("db")):
        log.warning("user_terminal: ignoring attachment of %s: it names another card or board", job.name)
        return None
    return att


def _attach_lock(job: Path) -> bool:
    """attachment.lock: atomic mkdir, owner "pid lstart" (the watchdog.lock convention). A lock whose owner is
    gone is stale and broken; a live holder is waited for up to ATTACH_LOCK_WAIT_S."""
    lock = job / "attachment.lock"
    me = f"{os.getpid()} {_proc_start(os.getpid())}"
    deadline = time.time() + ATTACH_LOCK_WAIT_S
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
                ident = _parse_ident((lock / "owner").read_text().strip())
            except OSError:
                ident = None
            stale = False
            if ident is None:
                try:
                    stale = time.time() - lock.stat().st_mtime >= 5
                except OSError:
                    continue
            elif ident[0] != os.getpid() and not _same_process(*ident):
                stale = True
            if stale:
                shutil.rmtree(lock)
                continue
        if time.time() >= deadline:
            return False
        time.sleep(0.02)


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
    import sqlite3

    if not job.is_dir() or (job / "final.lock").exists() or read_status(job).get("status") in FINAL:
        return {}
    meta, owner = _job_meta_owner(job)
    if owner.get("kind") != "card":
        return {}
    refusal = _card_lifecycle_refusal(owner)
    if refusal:
        return {"attached": False, "why": refusal}
    if owner.get("board_backend") == "cp":
        if not _attach_lock(job):
            return {"attached": False, "why": "another attach is in progress"}
        try:
            intent_path = job / 'attachment-observation.json'
            pending_intent = json.loads(intent_path.read_text()) if intent_path.exists() else None
            rec = _card_lifecycle_module().attach(owner, _home().resolve(), job.name,
                job_owner(session_id), created=float(meta["created"]),
                previous=read_attachment(job, owner),
                grace_minutes=_valid_minutes(meta.get("reattach_grace_minutes")) or reattach_grace_minutes(),
                now=time.time(), pending_intent=pending_intent,
                save_intent=lambda value: _completion_module().save(intent_path, value))
            _completion_module().save(job / "attachment.json", rec)
            return {"attached": True, "run_id": rec["run_id"], "event_cursor": rec["event_cursor"]}
        except Exception as exc:
            # Do not disclose credentials carried by an underlying HTTP error.
            log.warning("user_terminal: CP attachment refused (%s)", type(exc).__name__)
            return {"attached": False, "why": "CP authenticated attachment refused; original job binding retained"}
        finally:
            _attach_unlock(job)
    task, db = owner.get("task_id") or owner.get("task"), owner.get("db")
    caller = job_owner(session_id)

    def no(why: str) -> dict:
        return {"attached": False, "why": why}
    if caller.get("task_id") != task:  # a chat session (kind "session") has no task_id
        who = f"card {caller.get('task_id')}" if caller.get("kind") == "card" else "a caller that is not a Kanban worker"
        return no(f"this request belongs to card {task}; {who} cannot re-attach it")
    run = _as_int(caller.get("run_id"))
    if run is None:
        return no("the caller has no HERMES_KANBAN_RUN_ID")
    if not db or not _same_db(board_db_path(str(caller.get("board") or "default")), db):
        return no(f"the caller's board is not the board of card {task}")
    if not Path(str(db)).exists():
        return no(f"board db {db} does not exist")
    if not _attach_lock(job):
        return no("another attach of this job is in progress")
    try:
        # Validate the live/current run AFTER taking the decision lock. An infra
        # end retains grace but must never authorize a stale caller to acknowledge it.
        con = None
        try:
            con = _ro_connect(db)
            row = con.execute("SELECT status, current_run_id FROM tasks WHERE id=?", (task,)).fetchone()
            if not row:
                return no(f"card {task} is not on its board")
            if row[1] is None or int(row[1]) != run:
                return no(f"run {run} is not the current run of card {task} (current: {row[1]})")
            if _has_table(con, "task_runs"):
                r = con.execute("SELECT task_id, ended_at FROM task_runs WHERE id=?", (run,)).fetchone()
                if not r or r[0] != task or r[1] is not None:
                    return no(f"run {run} is not a live run of card {task}")
            cursor = int(con.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0])
        except (sqlite3.Error, TypeError, ValueError) as e:
            log.warning("user_terminal: attach of %s could not read board db %s: %s", job.name, db, e)
            return no(f"could not read the board: {e}")
        finally:
            if con is not None:
                con.close()
        prev = read_attachment(job, owner)
        created = float(meta.get("created") or time.time())
        why = _board_check(owner, created, prev, meta.get("reattach_grace_minutes"))
        if why:  # already over (done, a later run ended, or the grace ran out): attaching cannot revive it
            return no(why)
        if prev and int(prev["run_id"]) > run:
            return no(f"run {prev['run_id']} of card {task} is already attached")
        if prev and int(prev["run_id"]) == run:
            cursor = max(cursor, _as_int(prev.get("event_cursor")) or 0)
        rec = {"task_id": task, "board_db": db, "run_id": run, "event_cursor": cursor, "attached_at": time.time()}
        tmp = job / f".attachment.{uuid.uuid4().hex[:8]}.tmp"
        tmp.write_text(json.dumps(rec))
        os.replace(tmp, job / "attachment.json")
        return {"attached": True, "run_id": run, "event_cursor": cursor}
    finally:
        _attach_unlock(job)


def _fence_abandon(job: Path, why: str) -> dict | None:
    """Take the start gate first (a window that opens later refuses), then record abandoned. None when a runner
    took the gate meanwhile: that runner owns the job."""
    try:
        (job / "start.lock").mkdir()
    except FileExistsError:
        return None
    (job / "start.lock" / "owner").write_text(f"fence {os.getpid()}\n")
    return mark_abandoned(job, why)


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
        [] if (job / "start.lock").exists() else runner_pids(job))
    if legacy:
        return (bool(pids) or _legacy_started(job, st)) and not legacy_runner_live(job)
    if not pids:
        return False
    idents = runner_idents(job)
    for pid in pids:
        start = idents.get(pid) or seen.setdefault(pid, _proc_start(pid))
        if _pid_alive(pid) and (not start or _same_process(pid, start)):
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
            root = _home()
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
    _ensure_core()
    from persistence import CapabilityUnsupported
    raise CapabilityUnsupported('kanban.atomic_terminal_reconcile')


def _card_lifecycle_module():
    _ensure_core()
    import importlib.util
    spec = importlib.util.spec_from_file_location(__name__ + "._card_lifecycle",
        Path(__file__).with_name("card_lifecycle.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _terminal_reconcile_module():
    _ensure_core()
    import importlib.util
    spec = importlib.util.spec_from_file_location(__name__ + "._terminal_reconcile",
        Path(__file__).with_name("terminal_reconcile.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cp_flow_module():
    _ensure_core()
    import importlib.util
    import sys
    name = __name__ + '._cp_flow'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('cp_flow.py'))
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def _cp_open_guard(job: Path) -> None:
    _, owner = _job_meta_owner(job)
    if not all(owner.get(k) for k in ('store_id', 'session_id', 'profile_home', 'profile_name', 'run_id')):
        raise RuntimeError(CP_CARD_LIFECYCLE_UNAVAILABLE)
    try:
        meta, owner = _job_meta_owner(job)
        if (meta.get('home') != str(_home().resolve())
                or owner.get('profile_home') != str(_home().resolve())):
            raise PermissionError('foreign opener profile')
        _cp_flow_module().module('cp_supervision').check_supervision(job)
    except Exception:
        raise RuntimeError('CP terminal execution unavailable: live enrolled supervision required') from None


def enroll_terminal_job(job: Path, enrollment: dict) -> dict:
    """Explicit host attachment to an existing CP hold, never old-job inference.

    Not window execution or hold creation. All six exact server CAS fields are
    required; CP refuses live/newer runs or changed asks.
    """
    if not _attach_lock(job):
        raise RuntimeError("another terminal attachment is in progress")
    try:
        return _terminal_reconcile_module().enroll(job, _home().resolve(), enrollment,
                                                  _completion_module().save)
    finally:
        _attach_unlock(job)


def _reconcile_terminal(job: Path, st: dict) -> bool:
    meta, owner = _job_meta_owner(job)
    if owner.get("kind") != "card":
        return True
    if any(os.environ.get(key) for key in ("HERMES_KANBAN_TASK",
            "HERMES_KANBAN_WORKER_TASK", "HERMES_CONTROL_PLANE_CARD_ID")):
        return True
    if (job / 'terminal-result-receipt.json').is_file():
        try:
            # Settled receipts validate the exact final/payload/scope read-only;
            # no decision lock, network, or authority write is needed afterward.
            _terminal_reconcile_module().reconcile(job, _home().resolve(), st,
                                                  _completion_module().save)
            return True
        except Exception:
            log.exception('user_terminal: settled terminal receipt validation failed for %s', job.name)
            return False
    if not _attach_lock(job):
        return False
    try:
        att = read_attachment(job, owner)
        if att and str(att.get("run_id")) != str(owner.get("run_id")):
            return True
        _terminal_reconcile_module().reconcile(job, _home().resolve(), st,
                                              _completion_module().save)
        return True
    except Exception:
        log.exception("user_terminal: typed terminal reconciliation failed for %s; will retry", job.name)
        return False
    finally:
        _attach_unlock(job)


def reconcile_closed_ask(job: Path, st: dict, busy_timeout: float = 2.0) -> bool:
    if st.get("status") in {"failed", "abandoned"} or (
            st.get("status") == "withdrawn" and str(st.get("reason", "")).startswith("expired after ")):
        return _reconcile_terminal(job, st)
    return True


def reconcile_completed_card(job: Path, st: dict) -> bool:
    if st.get("status") in {"ran", "declined"}:
        return _reconcile_terminal(job, st)
    return True


_COMPLETION = None


def _completion_module():
    global _COMPLETION
    import importlib.util
    if _COMPLETION is None:
        import sys as _hermes_sys, threading as _hermes_threading
        with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            if _COMPLETION is None:
                spec = importlib.util.spec_from_file_location(__name__ + "._completion", Path(__file__).with_name("completion.py"))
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
                module.__dict__['_ensure_core'] = _ensure_core
                _COMPLETION = module
    return _COMPLETION


def reconcile_session(job: Path, st: dict) -> None:
    meta, owner = _job_meta_owner(job)
    if owner.get("kind") != "session":
        return
    home = _home().resolve()
    recorded_home = meta.get("home")
    if recorded_home:
        if Path(recorded_home).resolve() != home:
            return
    elif job.parent.resolve() != (home / "cache" / "user-terminal").resolve():
        return  # An old shared override has no provable profile owner.
    try:
        _completion_module().deliver(job, st, owner, home, clean_output)
    except _completion_module().Unavailable:
        pass  # Only the live owner can admit; its periodic sweep will retry.
    except Exception:
        log.exception("user_terminal: session completion pending for %s", job.name)


def start_reconciler(ctx):
    """Host-local old-watchdog/late-block recovery, owned by the plugin lifecycle."""
    import threading
    import contextvars
    # Managed tools and detached watchdogs must not become execution owners.
    if any(os.environ.get(k) for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_MANAGED_WORKER")):
        return
    stop = threading.Event()
    home = _home()
    def run():
        while not stop.wait(WATCH_INTERVAL_S):
            try:
                # Registration precedes publication; wait until the real owner is ready.
                from hermes_cli import plugins
                if (plugins._published_gateway_message_injector is not None or
                        plugins._published_tui_message_injector is not None):
                    sweep_jobs()
            except _completion_module().Unavailable:
                continue
            except Exception:
                log.exception("user_terminal: completion reconciliation pass failed")
    def unload():
        stop.set()
        _sweep_retire()
    ctx.on_unload(unload)
    context = contextvars.copy_context()
    threading.Thread(target=lambda: context.run(run), name="user-terminal-reconcile", daemon=True).start()


def watch_once(job: Path, seen: dict) -> dict | None:
    result = _watch_once(job, seen)
    if result and result.get("status") in FINAL:
        closed = reconcile_closed_ask(job, result, seen.get("busy_timeout", 2.0))
        completed = reconcile_completed_card(job, result)
        seen["reconciled"] = closed is not False and completed is not False
        reconcile_session(job, result)
    return result


def _retry_reconcile(job: Path, result: dict, seen: dict) -> None:
    """The watchdog's own bounded retry of a failed reconcile (each failure is logged once by
    reconcile_closed_ask, with its exception text); after the window the sweep takes over."""
    if seen.get("reconciled", True) or result.get("status") not in FINAL:
        return
    deadline = time.time() + RECONCILE_RETRY_WINDOW_S
    while time.time() < deadline:
        time.sleep(RECONCILE_RETRY_INTERVAL_S)
        success = (reconcile_completed_card(job, result) if result.get("status") in {"ran", "declined"}
                   else reconcile_closed_ask(job, result, seen.get("busy_timeout", 2.0)))
        if success:
            seen["reconciled"] = True
            log.info("user_terminal: blocked ask reconciliation for %s succeeded on retry", job.name)
            return
    log.error("user_terminal: blocked ask reconciliation for %s still failing after %g s; "
              "leaving it to the next sweep", job.name, RECONCILE_RETRY_WINDOW_S)


def _watch_once(job: Path, seen: dict) -> dict | None:
    """One watchdog / sweep pass. Returns the final status if the job is (now) over, else None (a non-final dict
    when a withdrawal could not be done, e.g. a live legacy runner).

    Order: abandonment (no window ever started / the window died) is decided before the owner and max-age
    checks, so a dead job reads ``abandoned`` rather than withdrawn or expired."""
    if not job.is_dir():
        return {"status": "gone", "job_id": job.name}
    st = read_status(job)
    if st.get("status") in FINAL:
        return st
    if (job / "withdraw").exists():
        return withdraw_job(job, (job / "withdraw").read_text())
    meta, owner = _job_meta_owner(job)
    created = float(meta.get("created") or time.time())
    age = time.time() - created
    legacy = is_legacy_job(job)
    consent = read_consent(job)
    limit = _valid_minutes(meta.get("max_wait_minutes")) or max_wait_minutes()
    if consent and not consent.get("opened_at") and not window_started(job) and age > limit * 60:
        # the consent prompt was never answered: fail as an open failure always did (a late window refuses)
        return fail_job(job, f"could not open a terminal window: {consent.get('error')} (no window after "
                             f"{limit:g} min awaiting macOS consent)", consent.get("diagnosis"))
    # No window ever announced itself within the launch grace (the openers are long done: fail_job reports their
    # real errors). Fence the start gate, then abandoned: nothing ran, and a late window refuses. While macOS
    # consent is pending there is no grace yet; it starts when the retried open succeeds.
    launched = float(consent.get("opened_at") or 0) if consent else created
    if (not consent and owner.get('board_backend') == 'cp'
            and (job / 'terminal-structural-ask.json').is_file()):
        # Settlement/enrollment may take longer than window launch grace. The
        # lifetime and owner checks below still apply while opening is deferred.
        attempt = _sweep_json_object(job / 'cp-open-attempt.json') or {}
        launched = float(attempt.get('started_at') or 0)
    if (launched and time.time() - launched > LAUNCH_GRACE_S and st.get("status") == "waiting_for_user"
            and not (job / "opened").exists()
            and not (job / "start.lock").exists() and not (legacy and legacy_runner_live(job))):
        r = _fence_abandon(job, f"no terminal window started within {LAUNCH_GRACE_S:g} s; nothing ran")
        if r is not None:
            return r
        st = read_status(job)
    if _runner_gone(job, st, seen, legacy):
        return mark_abandoned(job, "the terminal window closed before the command finished")
    if owner.get("kind") == "card":
        # Serialize the board decision with attachment publication: a stale sidecar read must
        # never withdraw a job whose resumed owner attached before the grace deadline.
        if not _attach_lock(job):
            return None
        try:
            why = _board_check(owner, created, read_attachment(job, owner), meta.get("reattach_grace_minutes"))
            if why:
                return withdraw_job(job, why)
        finally:
            _attach_unlock(job)
    if age > limit * 60:
        return withdraw_job(job, expiry_reason(limit))
    return None


def _completed_card_needs_sweep(job: Path, st: dict) -> bool:
    """Cheap read-only filter; the mutation path still rechecks under its transaction."""
    if st.get("status") not in FINAL:
        return True
    _, owner = _job_meta_owner(job)
    if owner.get('board_backend') == 'cp':
        # A historical local path cannot certify absence of remote work. Only
        # typed enrollment/receipt authority may settle this card's completion.
        return True
    if owner.get("kind") != "card" or not owner.get("db"):
        return True
    con = _ro_connect(owner["db"])
    try:
        task = owner.get("task_id") or owner.get("task")
        row = con.execute("SELECT status,current_run_id FROM tasks WHERE id=?", (task,)).fetchone()
        if not row or row[0] != "blocked" or row[1] is not None:
            return False
        marker = f"[user-terminal:{'completed' if st.get('status') in ('ran', 'declined') else 'closed'}:{job.name}]"
        if con.execute("SELECT 1 FROM task_comments WHERE task_id=? AND instr(body,?)>0 LIMIT 1", (task, marker)).fetchone():
            return False
        return True
    finally:
        con.close()


# Process-local, bounded hints only: never persist a negative reconciliation verdict.
# Sweeps may run on the tool and reconciler threads; observers have no open transaction.
#
# WAL generations: an observer that kept a deleted -wal/-shm mapped (an external process unlinked the
# sidecars after a stray close dropped this process's locks) would read a frozen data_version and make
# core kanban_generation.recover() refuse every board connect in the process. So each observer records
# its -shm identity and is dropped when the live one differs, observers open through core's registered
# reader (_ro_connect(retained=True)) and _sweep_evict is a registered core reader cache. _SWEEP_DB_LOCK
# guards _SWEEP_DBS and every observer use/close; it is never held across an open (an open runs
# recover(), which calls _sweep_evict), and _sweep_evict never waits on it.
import threading as _sweep_threading
_SWEEP_LOCK = _sweep_threading.Lock()
_SWEEP_DB_LOCK = _sweep_threading.Lock()
_SWEEP_FINAL: dict = {}
# job dir name -> (jobs root, job Path, state-file path strings). Path building and pathlib stat
# calls dominated a steady pass over hundreds of settled jobs; the signatures themselves are unchanged.
_SWEEP_PATHS: dict = {}
_SWEEP_DBS: dict = {}  # path -> (file identity, connection, generation, -shm identity)
_SWEEP_DB_GENERATION = 0
_SWEEP_DB_MAX = 32
_SWEEP_GENERATION_HOOK = False
_SWEEP_RETIRED = False
_SWEEP_UNREGISTER = None
_SWEEP_FILES = ('status.json', 'meta.json', 'owner.json', 'final.lock/result.json',
                'attachment.json', 'completion-receipt.json', 'completion-payload.json',
                'completion-pending.json')


def _sweep_stat(path):
    try:
        st = os.stat(path)  # str or Path; the steady sweep passes prebuilt strings
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    except FileNotFoundError:
        return None


def _sweep_shm(path: str):
    try:
        st = os.stat(path + '-shm')
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _sweep_close(con) -> None:
    try:
        con.close()
    except Exception:  # noqa: BLE001 -- a retired observer; nothing to recover
        log.debug("user_terminal: closing a sweep observer failed", exc_info=True)


def _sweep_evict(path: str) -> None:
    """Core reader-cache hook (``path`` is a realpath): close our observers of that board before core
    reopens it on a new WAL generation. Never waits: a sweep mid-read raises, and core's caller retries."""
    if not _SWEEP_DB_LOCK.acquire(blocking=False):
        try:
            from hermes_cli.kanban_generation import DeletedWalGenerationError as _Busy
        except ImportError:
            try:
                from persistence import DeletedWalGeneration as _Busy
            except ImportError:  # no-core caller retains retryable native error
                import sqlite3
                _Busy = sqlite3.OperationalError
        raise _Busy(f"user-terminal sweep observer of {path} is in use; retry")
    try:
        for key in [k for k in _SWEEP_DBS if os.path.realpath(k) == path]:
            _sweep_close(_SWEEP_DBS.pop(key)[1])
    finally:
        _SWEEP_DB_LOCK.release()


def _sweep_register_hook() -> None:
    """Serialize registration with retirement, but never hold this lock across an open."""
    global _SWEEP_GENERATION_HOOK, _SWEEP_UNREGISTER
    with _SWEEP_DB_LOCK:
        if _SWEEP_RETIRED:
            raise _SweepBoardBusy('sweep observer owner was unloaded')
        if _SWEEP_GENERATION_HOOK:
            return
        try:
            from hermes_cli import kanban_generation
            from hermes_cli.kanban_generation import register_reader_cache
        except ImportError:  # older core: -shm checks still retire stranded observers
            return
        register_reader_cache(_sweep_evict)
        _SWEEP_UNREGISTER = getattr(kanban_generation, 'unregister_reader_cache', None)
        _SWEEP_GENERATION_HOOK = True


def _sweep_retire() -> None:
    """Terminal lifecycle boundary: drain readers and fence opens already in flight."""
    global _SWEEP_RETIRED, _SWEEP_GENERATION_HOOK, _SWEEP_UNREGISTER
    with _SWEEP_DB_LOCK:
        _SWEEP_RETIRED = True
        for observer in _SWEEP_DBS.values():
            _sweep_close(observer[1])
        _SWEEP_DBS.clear()
        if _SWEEP_GENERATION_HOOK and _SWEEP_UNREGISTER is not None:
            _SWEEP_UNREGISTER(_sweep_evict)
        _SWEEP_GENERATION_HOOK = False
        _SWEEP_UNREGISTER = None


def _is_board_busy(exc) -> bool:
    """True for a board that is only busy (core ``BoardLifecycleBusy``, native SQLITE_BUSY/LOCKED, or a
    reader waiting out a dead WAL generation): "retry next pass", not a broken board. Core re-raises
    these on purpose so callers can retry; logging them as ERROR files false self-heal defects."""
    try:
        from persistence import DeletedWalGeneration, StoreContention
    except ImportError:
        pass  # no-core watchdog retains native SQLite busy detection
    else:
        if isinstance(exc, (DeletedWalGeneration, StoreContention)):
            return True
    import sqlite3
    return (getattr(exc, 'sqlite_errorcode', 0) or 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class _SweepBoardBusy(Exception):
    """This pass already found the board busy: skip the job quietly, no second open."""


def _sweep_db_stamp(path: str):
    """Stat catches replacement/WAL changes; data_version catches WAL commit publication.

    WAL bytes can precede SQLite's publication of a commit, so stat equality alone
    cannot prove the earlier SELECT still describes today's board.
    """
    global _SWEEP_DB_GENERATION
    stamp = tuple(_sweep_stat(Path(path + suffix)) for suffix in ('', '-wal'))
    if stamp[0] is None:
        raise FileNotFoundError(path)
    shm = _sweep_shm(path)
    with _SWEEP_DB_LOCK:
        if _SWEEP_RETIRED:
            raise _SweepBoardBusy('sweep observer owner was unloaded')
        observer = _SWEEP_DBS.get(path)
        if observer is not None and (observer[0] != stamp[0][:2] or observer[3] != shm):
            _sweep_close(_SWEEP_DBS.pop(path)[1])  # replaced file or a new/gone WAL generation
            observer = None
        if observer is not None:
            try:
                return stamp, observer[2], observer[1].execute('PRAGMA data_version').fetchone()[0]
            except Exception:
                _sweep_close(_SWEEP_DBS.pop(path)[1])
                raise
    _sweep_register_hook()
    con = _ro_connect(path, check_same_thread=False, retained=True)  # never under _SWEEP_DB_LOCK
    try:
        current = _sweep_stat(Path(path))
        if current is None or current[:2] != stamp[0][:2]:
            raise FileNotFoundError(f"{path} was replaced while opening its observer")
        shm = getattr(con, '_hermes_generation_shm', None) or _sweep_shm(path)
    except BaseException:
        _sweep_close(con)
        raise
    with _SWEEP_DB_LOCK:
        if _SWEEP_RETIRED:
            _sweep_close(con)
            raise _SweepBoardBusy('sweep observer owner was unloaded during open')
        old = _SWEEP_DBS.pop(path, None)
        if old is not None:
            _sweep_close(old[1])
        while len(_SWEEP_DBS) >= _SWEEP_DB_MAX:
            _sweep_close(_SWEEP_DBS.pop(next(iter(_SWEEP_DBS)))[1])
        _SWEEP_DB_GENERATION += 1
        observer = (stamp[0][:2], con, _SWEEP_DB_GENERATION, shm)
        _SWEEP_DBS[path] = observer
        try:
            return stamp, observer[2], con.execute('PRAGMA data_version').fetchone()[0]
        except Exception:
            _sweep_close(_SWEEP_DBS.pop(path)[1])
            raise


def _sweep_json_object(path: Path):
    """The file's JSON object, or None when unreadable, malformed or not an object. The legacy readers
    tolerate such files silently, so a fallback decision is re-inspected next pass (never memoized)
    without logging on every tick."""
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _sweep_nondeliverable(owner: dict) -> bool:
    """True when watch_once's reconcile pass is a no-op for this FINAL job's owner.

    reconcile_closed_ask and reconcile_completed_card act only on a card owner with a
    task id and a board path; reconcile_session only on a session owner. Any other
    decoded owner (none at all, relayed, an unknown kind, or a card lacking either
    field) has nothing to reconcile, whatever the board, clock or environment say.
    Keep this in step with those three functions' early returns.
    """
    kind = owner.get('kind')
    if kind == 'session':
        return False
    if kind == 'card':
        # A CP card has no local board file. Absence of a SQLite path is not
        # proof there is nothing to reconcile (old unbound jobs must refuse).
        return not (owner.get('task_id') or owner.get('task'))
    return True


def _sweep_remember(job: Path, stamp, db: str) -> None:
    if len(_SWEEP_FINAL) >= 4096:
        _SWEEP_FINAL.pop(next(iter(_SWEEP_FINAL)))
    _SWEEP_FINAL[job] = (stamp, db)


def _sweep_entry_is_dir(entry) -> bool:
    try:
        return entry.is_dir()  # follows symlinks, like Path.is_dir
    except OSError:
        return False


def _sweep_enumerate(root: Path):
    """(job dirs under ``root``, {job: its state-file path strings}), in directory order.

    Same jobs and the same files as ``[p for p in root.iterdir() if p.is_dir()]`` with
    ``job / name`` per file, but one directory scan (a stat only for symlinks or where the
    filesystem reports no entry type) and paths built once
    per job name instead of every pass. Nothing about a job's content is remembered here.
    """
    root_s = str(root)
    with os.scandir(root_s) as it:
        names = [entry.name for entry in it if _sweep_entry_is_dir(entry)]
    jobs, job_files = [], {}
    for name in names:
        entry = _SWEEP_PATHS.get(name)
        if entry is None or entry[0] != root_s:
            entry = (root_s, root / name, tuple(os.path.join(root_s, name, f) for f in _SWEEP_FILES))
            _SWEEP_PATHS[name] = entry
        jobs.append(entry[1])
        job_files[entry[1]] = entry[2]
    if len(_SWEEP_PATHS) > len(names):
        keep = set(names)
        for name in [n for n in _SWEEP_PATHS if n not in keep]:
            _SWEEP_PATHS.pop(name, None)
    return jobs, job_files


def sweep_jobs(skip: Path | None = None) -> None:
    """Inspect active jobs every pass; memoize only successfully proven final no-work jobs."""
    if not _SWEEP_LOCK.acquire(blocking=False):
        return  # another sweep owns reconciliation; no second concurrent DB observer use
    try:
        try:
            root = jobs_dir(create=False).absolute()
            jobs, job_files = _sweep_enumerate(root)
        except OSError:
            return
        present = set(jobs)
        # Jobs are absolute (root is): compare an absolute skip, or a relative one never matches.
        skip_abs = Path(skip).absolute() if skip is not None else None
        for old in list(_SWEEP_FINAL):
            if old.parent == root and old not in present:
                _SWEEP_FINAL.pop(old, None)
        # All jobs on one board share a pre-inspection observation for this pass.
        # Commits during the pass invalidate it on the next pass, never get relabelled.
        db_stamps = {}
        busy_dbs = set()  # boards found busy this pass: later jobs on them skip without reopening

        def db_stamp(db):
            if not db:
                return None
            if db in busy_dbs:
                raise _SweepBoardBusy(db)
            if db not in db_stamps:
                try:
                    db_stamps[db] = _sweep_db_stamp(db)
                except Exception as exc:
                    if _is_board_busy(exc):
                        busy_dbs.add(db)
                        log.debug("user_terminal: board %s busy (%s); retry next pass", db, exc)
                        raise _SweepBoardBusy(db) from exc
                    raise
            return db_stamps[db]

        for job in jobs:
            if job == skip_abs:
                continue
            try:
                # Capture BEFORE inspection, never label an old decision with new inputs.
                files = tuple(_sweep_stat(path) for path in job_files[job])
                cached = _SWEEP_FINAL.get(job)
                if cached is not None:
                    previous, db = cached
                    if files == previous[0]:
                        stamp = (files, db_stamp(db))
                        if stamp == previous:
                            continue
                    _SWEEP_FINAL.pop(job, None)
                st = read_status(job)
                if st.get('status') not in FINAL:
                    watch_once(job, {})  # time/process checks are never memoized
                    continue
                _, owner = _job_meta_owner(job)

                def malformed() -> bool:
                    # The legacy readers tolerate malformed/unreadable files; don't memoize
                    # their fallback decisions. A healthy next pass must retry those reads.
                    # Quietly: the sweep never logged these before the memo existed.
                    return any(files[_SWEEP_FILES.index(name)] is not None and _sweep_json_object(job / name) is None
                               for name in ('status.json', 'meta.json', 'owner.json', 'final.lock/result.json'))

                if (job / 'terminal-enrollment.json').exists():
                    # CP authority cannot be memoized by a local SQLite board's
                    # stat or historical audit text. Pending attempts always retry.
                    watch_once(job, {})
                    continue
                if _sweep_nondeliverable(owner):
                    # Structural no-action proof: for a final job, watch_once's reconcile
                    # pass reads only these job files and returns without any effect, so
                    # their pre-inspection signatures alone key the memo (no board read).
                    if malformed():
                        watch_once(job, {})  # unchanged legacy pass; never a proof
                        continue
                    _sweep_remember(job, (files, None), '')
                    continue
                db = (str(owner.get('db') or '')
                      if owner.get('kind') == 'card' and owner.get('board_backend') != 'cp' else '')
                stamp = (files, db_stamp(db))
                # completion.deliver treats an existing receipt as terminal before any
                # authority/route lookup. Pending/backoff/lock contention are NOT receipts.
                settled_session = False
                receipt_ok = True
                if owner.get('kind') == 'session' and files[_SWEEP_FILES.index('completion-receipt.json')] is not None:
                    receipt = _sweep_json_object(job / 'completion-receipt.json')
                    receipt_ok = receipt is not None
                    settled_session = receipt is not None and receipt.get('status') in ('admitted', 'missing')
                if not settled_session and _completed_card_needs_sweep(job, st):
                    watch_once(job, {})
                    continue  # an attempted reconcile/delivery is NOT a settled decision
                if not receipt_ok or malformed():
                    log.debug("user_terminal: %s has a malformed state file; not memoized", job)
                    continue
                _sweep_remember(job, stamp, db)
            except _SweepBoardBusy:
                _SWEEP_FINAL.pop(job, None)  # logged once per board above; never memoized
            except Exception as exc:
                _SWEEP_FINAL.pop(job, None)
                if _is_board_busy(exc):  # a board read inside watch_once: normal, retried next pass
                    log.debug("user_terminal: reconciling %s: board busy (%s); retry next pass", job, exc)
                else:
                    log.exception("user_terminal: reconciling %s failed", job)
    finally:
        _SWEEP_LOCK.release()


def _claim_watchdog(job: Path) -> bool:
    """The job's single watchdog: mkdir watchdog.lock (owner "pid lstart"). A lock whose owner is gone is stale."""
    lock = job / "watchdog.lock"
    me = f"{os.getpid()} {_proc_start(os.getpid())}"
    for _ in range(3):
        try:
            lock.mkdir()
            (lock / "owner").write_text(me + "\n")
            return True
        except FileExistsError:
            try:
                ident = _parse_ident((lock / "owner").read_text().strip())
            except OSError:
                ident = None
            if ident is None:
                try:  # being written right now, or a crash between mkdir and owner: young -> respect it
                    if time.time() - lock.stat().st_mtime < 5:
                        return False
                except OSError:
                    continue
            elif _same_process(*ident):
                return False
            stale = job / f".watchdog.stale.{uuid.uuid4().hex[:8]}"
            try:
                os.rename(lock, stale)
                shutil.rmtree(stale, ignore_errors=True)
            except OSError:
                pass
    return False


def _release_watchdog(job: Path) -> None:
    lock = job / "watchdog.lock"
    try:
        if (lock / "owner").read_text().split()[0] == str(os.getpid()):
            shutil.rmtree(lock, ignore_errors=True)
    except (OSError, IndexError):
        pass


def watchdog(job: Path, interval: float = WATCH_INTERVAL_S, max_s: float | None = None) -> dict:
    if not _claim_watchdog(job):
        import sys

        print(f"user_terminal watchdog: {job.name} is already watched; exiting", file=sys.stderr)
        return read_status(job)
    try:
        # The detached watchdog may wait out a busy board; the tool handler's sweep keeps 2 s.
        seen: dict = {"busy_timeout": WATCHDOG_BUSY_TIMEOUT_S}
        if max_s is None:
            meta, _ = _job_meta_owner(job)
            limit = _valid_minutes(meta.get("max_wait_minutes")) or max_wait_minutes()
            created = float(meta.get("created") or time.time())
            end = max(created + limit * 60 + 120, time.time() + LAUNCH_GRACE_S + 30)
        else:
            end = time.time() + max_s
        while time.time() < end:
            r = watch_once(job, seen)
            if r and r.get("status") in FINAL + ("gone",):
                _retry_reconcile(job, r, seen)
                return r
            if r is None and retry_consent_open(job) == "failed":
                continue  # the next pass reconciles the failure
            time.sleep(max(0.05, min(interval, WATCH_INTERVAL_S)))
        r = watch_once(job, seen) or read_status(job)
        _retry_reconcile(job, r, seen)
        return r
    finally:
        _release_watchdog(job)


def watchdog_python() -> str:
    """The interpreter watchdog.sh execs and spawn_watchdog runs: this (gateway) process's own Python.
    Tests resolve the gateway's interpreter the same way (tests/test_closed_asks.py::production_python)."""
    import sys

    return sys.executable


def _watchdog_script() -> str:
    root = launch_env().get("HERMES_USER_TERMINAL_CORE_ROOT", "")
    export = f"export HERMES_USER_TERMINAL_CORE_ROOT={shlex.quote(root)}\n" if root else ""
    return (f"#!/bin/bash\n# this job's watchdog (one per job; see watchdog.lock)\n" + export +
            f"exec {shlex.quote(watchdog_python())} {shlex.quote(str(Path(__file__).resolve()))} --watchdog \"$1\"\n")


def spawn_watchdog(job: Path) -> None:
    """Job-local detached watchdog (this file run as a script), polling every 15 s. Its stderr (and any spawn
    failure) goes to JOB/watchdog.log; a second watchdog for the same job exits (watchdog.lock)."""
    import sys

    logf = None
    try:
        logf = open(job / "watchdog.log", "ab")
        subprocess.Popen([watchdog_python(), str(Path(__file__).resolve()), "--watchdog", str(job)],
                         stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                         start_new_session=True, env=watchdog_environment())
    except Exception as e:
        log.error("user_terminal: could not start the watchdog for %s: %s", job.name, e)
        try:
            with open(job / "watchdog.log", "a") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} spawn failed: {type(e).__name__}: {e}\n")
        except OSError:
            pass
    finally:
        if logf is not None:
            logf.close()


def fail_job(job: Path, error: str, diagnosis: dict | None = None) -> dict:
    """Declare the job ``failed`` only if Hermes wins the single-start gate (``mkdir start.lock``, the same gate
    runner.sh takes right before it runs or records a decline). Winning proves no window started or declined the
    command, and any window that opens later refuses to run it. Losing means a runner owns the job: its status
    (running/ran/declined) is left untouched and returned. The failed status is written atomically (tmp + rename)
    so waits and resumes end at once instead of polling a job no window will ever answer."""
    try:
        (job / "start.lock").mkdir()
    except FileExistsError:
        return read_status(job)
    (job / "start.lock" / "owner").write_text(f"fail_job {os.getpid()}\n")
    st: dict[str, Any] = {"status": "failed", "error": error, "job_id": job.name}
    if diagnosis:
        st["diagnosis"] = diagnosis
    if not _take_final(job, st):
        return read_status(job)
    return st


def _open_or_fail(job: Path, prefix: str) -> tuple[str | None, dict | None]:
    """(terminal, None) or (None, failed result) with the failure already on disk. If a runner took the job
    while the openers were failing, fail_job leaves it alone and this reports the window as opened."""
    try:
        return open_window(job), None
    except OpenTimedOut as e:
        if not window_started(job):
            mark_awaiting_consent(job, e)  # the job's watchdog retries; the user's click is the only step
            return "pending macOS consent", None
        try:
            (job / "open_warning.txt").write_text(str(e))
        except OSError:
            pass
        return "unknown (a window started although its opener reported an error)", None
    except Exception as e:
        st = fail_job(job, f"{prefix}: {e}", getattr(e, "diagnosis", None))
        if st.get("status") != "failed":
            try:
                (job / "open_warning.txt").write_text(str(e))
            except OSError:
                pass
            return "unknown (a window started although its opener reported an error)", None
        return None, wait_for(job, 0)


def _reconcile(job: Path) -> None:
    try:
        watch_once(job, {})
    except Exception as exc:
        if _is_board_busy(exc):
            log.debug("user_terminal: reconciling %s: board busy (%s); retry next pass", job, exc)
        else:
            log.exception("user_terminal: reconciling %s failed", job)


def _card_note(job: Path) -> str:
    """Blocked-ask guidance for a card-owned pending request."""
    try:
        meta, owner = _job_meta_owner(job)
    except ValueError:
        return ""
    if owner.get("kind") != "card":
        return ""
    if owner.get('board_backend') == 'cp':
        return (f"Card {owner.get('task_id')} completion requires explicit typed enrollment for job {job.name}. "
                "A job ID in ask text is not authority and does not enable automatic resume. "
                "After the matching originating run ends, an authorized host must enroll the exact "
                "card/job/hold/originating-run tuple with fresh card-version and explicit current-run CAS. "
                "Do not infer provenance, release a hold manually, or create a replacement job to bypass refusal. "
                "For raw staged CP jobs, opening/execution remains unavailable. Only the authorized local handler's live supervised, structurally enrolled path can open. "
                "For an already running job with confirmed typed enrollment only: Authenticate in the window; "
                "the card resumes by itself when the command finishes. Unblock = resume without the result; archive = abandon.")
    grace = _valid_minutes(meta.get("reattach_grace_minutes")) or reattach_grace_minutes()
    return (f"Card {owner.get('task_id') or owner.get('task')} names a historical local board. "
            "SQLite completion mutation is unsupported; putting a job ID in a block reason does not authorize "
            "automatic resume or hold release. Read-only lifetime/grace observations remain available: "
            f"a resumed run must re-attach within {grace:g} min or the request is withdrawn. "
            "Do not retrospectively enroll this job by inferring CP provenance.")


def wait_for(job: Path, wait_s: float, reconcile: bool = False) -> dict:
    """Wait for a final status. reconcile=True (poll/resume) also runs a watchdog pass now and every
    WATCH_INTERVAL_S, so a job whose watchdog never started (or died) still ends."""
    deadline = time.time() + wait_s
    if reconcile:
        _reconcile(job)
    next_check = time.time() + WATCH_INTERVAL_S
    st = read_status(job)
    yielded = False
    while st.get("status") not in FINAL and time.time() < deadline and not _interrupted():
        if _yield_requested():
            yielded = True
            break
        time.sleep(0.5)
        if reconcile and time.time() >= next_check:
            _reconcile(job)
            next_check = time.time() + WATCH_INTERVAL_S
        st = read_status(job)
    result: dict[str, Any] = {"ok": True, "job_id": job.name, **st}
    try:
        warn = (job / "open_warning.txt").read_text().strip()
        if warn:
            result["opener_warning"] = warn  # the window opened, but its opener reported this
    except OSError:
        pass
    if st.get("status") == "failed":
        result["ok"] = False
        result["note"] = ("No terminal window started this command, so nothing ran (Hermes holds the job's start "
                          "gate; a window that opens late refuses it). Report the error; do not hand the command "
                          "to the user to paste.")
    elif st.get("status") == "withdrawn":
        result["ok"] = True
        result["note"] = WITHDRAW_MSG.format(reason=st.get("reason") or "withdrawn") + (
            " The window was told; do not re-ask unless the work still needs it.")
    elif st.get("status") == "abandoned":
        result["ok"] = False
        result["note"] = ("The terminal window went away before the command finished (abandoned). Nothing more "
                          "will happen for this job_id; start a new request if it is still needed.")
    elif st.get("status") not in ("ran", "declined") and awaiting_consent(job):
        consent = awaiting_consent(job) or {}
        result.update({"status": "awaiting_consent", "next": CONSENT_NEXT, "note": CONSENT_NEXT,
                       "consent_error": consent.get("error"), "consent_attempts": consent.get("attempts")})
        if yielded:
            result["yielded"] = True
            result["note"] = YIELD_NOTE + " " + CONSENT_NEXT
        card_note = _card_note(job)
        if card_note:
            result["note"] += " " + card_note
    elif st.get("status") not in ("ran", "declined"):
        result["status"] = "pending" if st.get("status") != "running" else "running"
        result["note"] = ("Still waiting (user hasn't answered, or the command is still running). Call "
                          "run_in_user_terminal with this job_id to keep waiting. If it is no longer needed, "
                          "withdraw it immediately (action=withdraw, this job_id, a reason). " + FOCUS_HINT)
        if yielded:
            result["yielded"] = True
            result["note"] = YIELD_NOTE
        card_note = _card_note(job)
        if card_note:
            result["note"] += " " + card_note
    log = job / "output.log"
    if log.exists():
        out = clean_output(log.read_text(errors="replace"))
        if len(out) > OUTPUT_TAIL:
            out = f"[… {len(out) - OUTPUT_TAIL} chars trimmed; full log {log}]\n" + out[-OUTPUT_TAIL:]
        result["output"] = out
    if yielded and result["status"] == "running" and result.get("note", "").startswith(YIELD_NOTE):
        result["note"] = yield_note(result) + result["note"][len(YIELD_NOTE):]  # now that the output is attached
    if result["status"] == "declined":
        result["note"] = "The user declined in the terminal. Do not re-run it unasked; ask what they want instead."
    return result


def handle(args: dict, session_id: str | None = None, **_kw: Any) -> str:
    try:
        refusal = owner_refusal(session_id, local_card_worker=True)
        if refusal:
            return _err(refusal)
        attached: dict = {}
        if args.get("action") == "enroll":
            job_id = str(args.get("job_id") or "")
            job = jobs_dir() / Path(job_id or "x").name
            if not job_id or not job.is_dir() or not isinstance(args.get("enrollment"), dict):
                return _err("enroll requires an existing pending job_id and all exact enrollment fences")
            return json.dumps({"ok": True, "binding": enroll_terminal_job(job, args["enrollment"])})
        withdraw = str(args.get("action") or "").strip().lower() == "withdraw"
        if str(args.get("action") or "").strip().lower() == "focus":
            job_id = str(args.get("job_id") or "").strip()
            job = jobs_dir() / Path(job_id or "x").name
            if not job_id or not job.is_dir():
                return _err(f"focus needs the job_id of a pending job; unknown job_id {job_id}")
            return json.dumps(focus_window(job))
        if str(args.get("action") or "").strip().lower() == "enter":
            job_id = str(args.get("job_id") or "").strip()
            job = jobs_dir() / Path(job_id or "x").name
            if not job_id or not job.is_dir():
                return _err(f"enter needs the job_id of a running job; unknown job_id {job_id}")
            return json.dumps(press_enter(job))
        resume_id = str(args.get("job_id") or "").strip()
        if resume_id and not withdraw and (jobs_dir() / Path(resume_id).name).is_dir():
            # before the sweep and the job's own check: a resumed owning run never withdraws its own request
            attached = attach_job(jobs_dir() / Path(resume_id).name, session_id)
        sweep_jobs(skip=jobs_dir() / Path(str(args.get("job_id") or "x")).name)
        if withdraw:
            job_id = str(args.get("job_id") or "").strip()
            job = jobs_dir() / Path(job_id).name
            if not job_id or not job.is_dir():
                return _err(f"unknown job_id {job_id}")
            st = withdraw_job(job, str(args.get("reason") or "withdrawn by Hermes"))
            return json.dumps({"ok": "error" not in st, "job_id": job.name, **st})
        wait_s = float(args.get("wait_s") or DEFAULT_WAIT)
        wait_s = max(1.0, min(wait_s, MAX_WAIT))
        job_id = str(args.get("job_id") or "").strip()
        if job_id:
            job = jobs_dir() / Path(job_id).name
            if not job.is_dir():
                return _err(f"unknown job_id {job_id}")
            if (job / 'terminal-structural-request.json').exists():
                flow = _cp_flow_module()
                structural = flow.module('structural_enrollment')
                if ((job / structural.CANCEL).exists() or
                        ((job / 'final.lock').exists()
                         and not (job / 'terminal-enrollment-confirmed.json').exists())):
                    structural.compensate_setup(job, _home().resolve(), save=_completion_module().save)
                elif (not (job / 'final.lock').exists() and not (job / 'supervision.json').exists()):
                    from types import SimpleNamespace
                    try:
                        flow.setup(SimpleNamespace(**globals()), job, env=dict(os.environ))
                    except flow.StructuralRequestPending:
                        return json.dumps({'ok': False, 'job_id': job.name, 'status': 'structural_setup_pending',
                            'error': 'Structural request outcome requires exact public recovery; retry this job_id only.'})
            res = wait_for(job, wait_s, reconcile=True)
            if attached:
                res["attachment"] = attached
            return json.dumps(res)
        command = str(args.get("command") or "").strip()
        if not command:
            return _err("command is required (or job_id to resume waiting)")
        cwd = os.path.expanduser(str(args.get("cwd") or "").strip() or "~")
        if not os.path.isdir(cwd):
            return _err(f"cwd does not exist: {cwd}")
        owner = job_owner(session_id)
        if owner.get("kind") == "card":
            try:
                from persistence_assembly import profile_scope, store_location
            except ImportError:
                pass
            else:
                if store_location(profile_scope(home=_home().resolve())) is None:
                    try:
                        owner = _card_lifecycle_module().prepare(owner, _home().resolve())
                    except Exception:
                        return _err(CP_CARD_LIFECYCLE_UNAVAILABLE)
        refusal = _card_lifecycle_refusal(owner)
        if refusal:
            return _err(refusal)
        if owner.get('board_backend') == 'cp' and (
                not os.environ.get('HERMES_CONTROL_PLANE_LEASE_TOKEN')
                or os.environ.get('HERMES_CONTROL_PLANE_RUN_ID') != owner.get('run_id')):
            return _err('CP terminal execution unavailable: authenticated origin lease and live runner supervision required')
        job = create_job(command, str(args.get("reason") or ""), cwd, owner=owner)
        if owner.get("board_backend") == "cp":
            attached = attach_job(job, session_id)
            if not attached.get('attached'):
                return json.dumps(fail_job(job, 'authenticated current-run attachment refused'))
            from types import SimpleNamespace
            flow = _cp_flow_module()
            try:
                flow.setup(SimpleNamespace(**globals()), job, env=dict(os.environ))
            except flow.StructuralRequestPending:
                return json.dumps({'ok': False, 'job_id': job.name, 'status': 'structural_setup_pending',
                    'error': 'Structural request outcome requires exact public recovery. Resume this job_id; do not create another job.'})
            return json.dumps({**wait_for(job, 0), 'structural_ask': json.loads(
                (job / 'terminal-structural-ask.json').read_text()),
                'note': 'Exact terminal ask recorded. The supervised opener waits for origin settlement and typed enrollment; do not create another hold or job.'})
        spawn_watchdog(job)
        where, failed = _open_or_fail(job, "could not open a terminal window")
        if failed:
            return json.dumps(failed)
        res = wait_for(job, wait_s)
        res["terminal"] = where
        return json.dumps(res)
    except Exception as e:  # never crash the agent loop
        return _err(f"{type(e).__name__}: {e}")


# Output shapes that mean "this needs the user's TTY/password". Core appends a SUDO_PASSWORD tip to the
# sudo ones, which steers the agent to tell the user to paste the command themselves. Plugin tools may be
# deferred behind tool_search, so the agent may not even see run_in_user_terminal at that moment.
# Line-anchored so a log or a grep that merely contains the text doesn't fire. Nested ssh (laptop -> mini ->
# host) prints the inner failure on its own line too, so it matches the same way.
_NEEDS_SUDO = re.compile(r"^(?:sudo: (?:a password is required|no tty present|a terminal is required)|"
                         r"sorry, you must have a tty to run sudo)", re.M)
_NEEDS_SSH = re.compile(
    r"^(?:[\w.-]+@[\w.\[\]:-]+: )?Permission denied \([^)\n]*(?:password|keyboard-interactive)[^)\n]*\)\.?\r?$|"
    r"^Enter passphrase for key\b|^[\w.-]+@[\w.-]+'s password: ?$|^\(?[\w.-]+@[\w.-]+\)? ?Password: ?$|"
    r"^(?:/usr/bin/)?ssh-copy-id: ERROR\b|^Too many authentication failures\b", re.M)
_NEEDS_OTHER = re.compile(r"could not read (?:Username|Password) for 'https?://|User interaction is not allowed", re.M)
_NEEDS_USER = ("sudo: a password is required", "sudo: no tty present", "sudo: a terminal is required")  # compat
_CORE_SUDO_TIP = re.compile(r"\n*💡 Tip: (?:To enable sudo over messaging|This session cannot prompt for a sudo password)[^\n]*")
_MARK = "💡 This needs the user's password/TTY."
_HEAD = ("\n\n" + _MARK + " Do NOT ask the user to run it themselves, do NOT hand it back as a step for them, and do "
         "NOT suggest SUDO_PASSWORD. Call run_in_user_terminal instead (tool_call name=\"run_in_user_terminal\", "
         "arguments {command, reason}). It opens a terminal on their screen, they type any password "
         "there, and you get the exit code + output back. ")
HINT = _HEAD + "For a remote host, wrap it: ssh -t <host> 'sudo ...'."
SSH_HINT = (_HEAD + "SSH refused key auth. Call run_in_user_terminal with `ssh-copy-id -i ~/.ssh/id_ed25519.pub "
            "<user>@<host>` (or the ssh command itself); the user types the password there; then continue with key "
            "auth. If the ssh ran on another host (a hop through the mini), wrap it: ssh -t <hop> 'ssh-copy-id "
            "<user>@<host>' so the key that gets installed is the hop's.")
OTHER_HINT = (_HEAD + "For git over HTTPS or a locked keychain, run the same command there (e.g. `git pull`, "
              "`security unlock-keychain`) so the user can type the credential.")


def needs_user(output: str) -> str | None:
    """Which hint fits this terminal output, or None."""
    if not isinstance(output, str) or _MARK in output:
        return None
    if _NEEDS_SUDO.search(output):
        return HINT
    if _NEEDS_SSH.search(output):
        return SSH_HINT
    if _NEEDS_OTHER.search(output):
        return OTHER_HINT
    return None


def transform_terminal_output(command: str = "", output: str = "", **_: Any) -> str | None:
    hint = needs_user(output)
    if hint is None:
        return None
    return _CORE_SUDO_TIP.sub("", output).rstrip() + hint


# ---------------------------------------------------------------- relayed jobs (Mac side)

def start_relayed(command: str, reason: str, cwd: str, origin: dict) -> dict:
    """Open the run window for a job relayed from another gateway (dashboard ``POST /start``).

    ``origin.withdraw`` (a reason string) makes it a withdrawal of request ``origin.request_id`` instead (the
    courier sends it on this same route, so a Mac backend whose routes were mounted before /withdraw existed
    still serves it; see withdraw_relayed). A Mac module from before that checks ``command`` first and
    refuses the empty command, so an old Mac never opens a window for a withdrawal."""
    if isinstance(origin, dict) and origin.get("withdraw") is not None:
        return withdraw_relayed(str(origin.get("request_id") or ""), str(origin.get("gateway") or ""),
                                str(origin.get("withdraw") or ""), str(origin.get("job_id") or ""))
    if isinstance(origin, dict) and origin.get("focus"):  # action=focus rides /start too (a mounted-earlier route)
        return relayed_focus(str(origin.get("job_id") or ""), str(origin.get("gateway") or ""))
    if isinstance(origin, dict) and origin.get("enter"):  # action=enter rides /start the same way (agent-7e5ac22ea5)
        return relayed_enter(str(origin.get("job_id") or ""), str(origin.get("gateway") or ""))
    command = str(command or "").strip()
    if not command:
        return {"ok": False, "error": "command is required"}
    if not isinstance(origin, dict) or not str(origin.get("gateway") or "").strip():
        return {"ok": False, "error": "a relayed job must name its origin gateway"}
    origin = dict(origin)
    rid = _request_id(origin.get("request_id"))
    origin.pop("request_id", None)
    gateway = str(origin.get("gateway") or "")
    cwd = os.path.expanduser(str(cwd or "").strip() or "~")
    with _relayed_lock():  # one of start / withdraw of the same request wins (withdraw_relayed)
        if rid:
            origin["request_id"] = rid
            tomb = relayed_withdrawn(rid, gateway)
            if tomb is not None:  # its gateway took it back before it opened here: never a window
                return {"ok": False, "status": "withdrawn", "code": "withdrawn", "request_id": rid,
                        "reason": tomb.get("reason") or "",
                        "error": f"refused: request {rid} was withdrawn by {gateway} before it opened; nothing ran"}
            prior = find_relayed_by_request(rid, gateway)
            if prior is not None:  # the same courier request again (a retried POST): never a second window
                return {**wait_for(prior, 0), "ok": True, "job_id": prior.name, "duplicate_request": True}
        if not os.path.isdir(cwd):
            return {"ok": False, "error": f"cwd does not exist on the Mac: {cwd}"}
        job = create_job(command, str(reason or ""), cwd, origin, owner={"kind": "relayed", "gateway": gateway})
    if (job / "withdraw").exists():  # withdrawn between create_job and here: no window at all
        # The marker precedes the final result; status.json may still say waiting_for_user.
        return {**read_status(job), "status": "withdrawn", "ok": False, "job_id": job.name, "code": "withdrawn",
                "error": f"refused: request {rid} was withdrawn by {gateway} before its window opened; nothing ran"}
    spawn_watchdog(job)  # max age + dead runner; the remote card's board is not readable here
    where, failed = _open_or_fail(job, "could not open a terminal window on the Mac")
    if failed:
        return failed
    res = wait_for(job, 0)  # usually waiting_for_user -> pending; running/ran when the opener erred late
    out = {"ok": True, "job_id": job.name, "status": "waiting_for_user", "terminal": where}
    if res.get("status") in ("running", "ran", "declined"):
        out.update({k: v for k, v in res.items() if k not in ("note",)})
        out["terminal"] = where
    elif res.get("status") == "awaiting_consent":
        out.update({k: res[k] for k in ("status", "next", "consent_error", "consent_attempts") if k in res})
    if res.get("opener_warning"):
        out["opener_warning"] = res["opener_warning"]
    return out


_REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")


def _request_id(raw: Any) -> str:
    """A courier request id (uuid4 hex, the gateway's outbox file name), else ""."""
    rid = str(raw or "").strip().lower()
    return rid if _REQUEST_ID.match(rid) else ""


def find_relayed_by_request(request_id: str, gateway: str) -> Path | None:
    """The relayed job a courier request created (meta origin.request_id), for that origin gateway only.

    A gateway that lost the job_id of a start it sent (its tool call was cancelled after the Mac answered)
    still knows the request id, so a poll by that id finds the job and its real result (t_01a1d40fc0dda5c3)."""
    rid = _request_id(request_id)
    if not rid or not gateway:
        return None
    d = jobs_dir(create=False)
    for job in sorted(d.iterdir(), reverse=True) if d.is_dir() else ():
        try:
            origin = json.loads((job / "meta.json").read_text()).get("origin") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(origin, dict) and origin.get("request_id") == rid and origin.get("gateway") == gateway:
            return job
    return None


def relayed_status(job_id: str, gateway: str, wait_s: float) -> dict:
    """Wait on a relayed job, by its job_id or by the courier request id that started it. Only the gateway that
    started it may read it (output can be private)."""
    job = jobs_dir() / Path(str(job_id or "")).name
    if not job_id or not job.is_dir() or not gateway or job_origin_gateway(job) != gateway:
        job = find_relayed_by_request(str(job_id or ""), gateway)
    if job is None:
        tomb = relayed_withdrawn(str(job_id or ""), gateway)
        if tomb is not None:  # withdrawn before any job existed here: that is its outcome, not "not found"
            return {"ok": True, "status": "withdrawn", "job_id": str(job_id), "reason": tomb.get("reason") or "",
                    "note": "withdrawn before a window opened on this Mac; nothing ran"}
        return {"ok": False, "code": "job_not_found",
                "error": f"no job {job_id} on this Mac for gateway {gateway or '(none)'}"}
    return wait_for(job, max(0.0, min(float(wait_s or 0), 25.0)), reconcile=True)


def relayed_focus(job_id: str, gateway: str) -> dict:
    """action=focus for a relayed job: same lookup and same origin-gateway rule as relayed_status."""
    job = jobs_dir() / Path(str(job_id or "x")).name
    if not job_id or not job.is_dir() or not gateway or job_origin_gateway(job) != gateway:
        job = find_relayed_by_request(str(job_id or ""), gateway)
    if job is None:
        return {"ok": False, "code": "job_not_found", "focus": True,
                "error": f"no job {job_id} on this Mac for gateway {gateway or '(none)'}"}
    return {**focus_window(job), "focus": True}


def relayed_enter(job_id: str, gateway: str) -> dict:
    """action=enter for a relayed job: same lookup and same origin-gateway rule as relayed_focus."""
    job = jobs_dir() / Path(str(job_id or "x")).name
    if not job_id or not job.is_dir() or not gateway or job_origin_gateway(job) != gateway:
        job = find_relayed_by_request(str(job_id or ""), gateway)
    if job is None:
        return {"ok": False, "code": "job_not_found", "enter": True,
                "error": f"no job {job_id} on this Mac for gateway {gateway or '(none)'}"}
    return {**press_enter(job), "enter": True}


# Withdrawal of a relayed request (t_01a1d47bf0506084). The gateway takes an unclaimed request out of its own
# outbox; once a courier claimed it, the withdrawal travels to the Mac like any other request and lands here.
# A tombstone per (gateway, request id) is written under the same lock start_relayed holds while it checks for
# one and creates the job, so exactly one wins: a start that comes later (a courier retry, a slow /start) is
# refused before create_job, and a job that already exists is withdrawn with withdraw_job (marker + final gate,
# its command killed if it runs).
RELAYED_WITHDRAWN_KEEP_S = 7 * 86400


def _relayed_tomb_dir() -> Path:
    d = jobs_dir().parent / "user-terminal-relayed-withdrawn"  # beside the job dirs, never one of them
    d.mkdir(parents=True, exist_ok=True)
    return d


class _relayed_lock:
    """Exclusive flock serialising start_relayed's create and withdraw_relayed's check (threads + processes)."""

    def __enter__(self):
        import fcntl

        self._f = open(_relayed_tomb_dir() / ".lock", "a+")
        fcntl.flock(self._f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self._f.close()  # closing the descriptor releases the flock
        return False


def _tomb_path(request_id: str, gateway: str) -> Path | None:
    rid, gw = _request_id(request_id), _slug(gateway)
    return _relayed_tomb_dir() / f"{gw}--{rid}.json" if rid and gw else None


def relayed_withdrawn(request_id: str, gateway: str) -> dict | None:
    """The tombstone of a request its gateway withdrew before a job existed here, else None."""
    path = _tomb_path(request_id, gateway)
    if path is None or not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def withdraw_relayed(request_id: str, gateway: str, reason: str, job_id: str = "") -> dict:
    """Withdraw relayed request ``request_id`` (or its job ``job_id``) for origin ``gateway``. No job yet: a
    tombstone, so it never opens. A job: withdraw_job (its outcome when already final; the legacy error names
    the job). Only the gateway that sent it may withdraw it."""
    reason = " ".join(str(reason or "withdrawn by its gateway").split())[:500] or "withdrawn by its gateway"
    rid = _request_id(request_id)
    if not gateway or not (rid or job_id):
        return {"ok": False, "error": "a relayed withdrawal must name its origin gateway and request id"}
    with _relayed_lock():
        job = None
        if job_id:
            cand = jobs_dir() / Path(job_id).name
            if cand.is_dir() and job_origin_gateway(cand) == gateway:
                job = cand
        if job is None and rid:
            job = find_relayed_by_request(rid, gateway)
        if job is None:
            path = _tomb_path(rid, gateway)
            if path is None:
                return {"ok": False, "code": "job_not_found",
                        "error": f"no job {job_id} on this Mac for gateway {gateway}"}
            for old in path.parent.glob("*.json"):
                try:
                    if time.time() - old.stat().st_mtime > RELAYED_WITHDRAWN_KEEP_S:
                        old.unlink()
                except OSError:
                    pass
            tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps({"request_id": rid, "gateway": gateway, "reason": reason, "at": time.time()}))
            os.replace(tmp, path)
            return {"ok": True, "status": "withdrawn", "request_id": rid, "job_id": None, "reason": reason,
                    "note": "no window had opened for it on this Mac, and none will"}
    st = withdraw_job(job, reason)
    out = {**st, "job_id": job.name, "job_dir": str(job), "request_id": rid or None}
    if st.get("withdraw") == "unsupported":
        out.update(ok=False, error=f"{st.get('error')} (Mac job dir {job})")
    else:
        out["ok"] = True
    return out


# ---------------------------------------------------------------- remote mode (gateway with no screen)

# Surfaces where the session's user is the owner. Anything else (slack, telegram, discord, cron, ...)
# may be another person or nobody, so the tool refuses rather than open a window on the owner's Mac.
OWNER_SURFACES = frozenset({"desktop", "api_server", "tui", "cli", "local"})
COURIER_FRESH_S = 20.0
PICKUP_S = 15.0       # couriers drain on the outbox push (re-sent every 5 s), else every ~3 s
START_RESULT_S = 60.0  # the Mac opens the window and answers
POLL_S = 20            # each status request waits this long on the Mac


def _session_env(name: str) -> str:
    try:
        from gateway.session_context import get_session_env  # type: ignore

        return str(get_session_env(name, "") or "")
    except Exception:
        return os.environ.get(name, "")


def caller_surfaces(session_id: str | None) -> list[str]:
    """Every identity this turn has: process platform, session platform/source, the session row's source."""
    ids = [os.environ.get("HERMES_PLATFORM", ""), _session_env("HERMES_SESSION_PLATFORM"),
           _session_env("HERMES_SESSION_SOURCE")]
    if session_id:
        try:
            from persistence_assembly import open_persistence_reader

            with open_persistence_reader(_home()) as store:
                row = store.sessions.get(session_id)
                if row is not None:
                    ids.append(str(row.source or ""))
        except Exception:
            pass
    return sorted({str(i).strip().lower() for i in ids if str(i or "").strip()})


def _owner_slack_dm() -> bool:
    """The session is the owner's own Slack DM with the bot (config owner.slack_user_ids; Slack-verified fields)."""
    try:
        from hermes_cli.config import load_config  # type: ignore
        ids = (((load_config() or {}).get("owner") or {}).get("slack_user_ids")) or []
    except Exception:
        ids = []
    if isinstance(ids, str):
        ids = [x for x in re.split(r"[,\s]+", ids) if x]
    return (_session_env("HERMES_SESSION_PLATFORM").lower() == "slack"
            and _session_env("HERMES_SESSION_CHAT_TYPE").lower() in ("dm", "im")
            and _session_env("HERMES_SESSION_CHAT_ID").startswith("D")
            and _session_env("HERMES_SESSION_USER_ID") in {str(i) for i in ids})


def owner_refusal(session_id: str | None, *, local_card_worker: bool = False) -> str | None:
    """Default-deny; local card workers retain the documented card-owned job flow."""
    surfaces = caller_surfaces(session_id)
    # Only the local handler admits a dispatcher worker. A card identity alone
    # never overrides messaging/unknown surfaces or grants remote Mac access.
    if (local_card_worker and "kanban" in surfaces
            and all(x in OWNER_SURFACES or x == "kanban" for x in surfaces)
            and job_owner(session_id).get("kind") == "card"):
        return None
    others = [x for x in surfaces if x not in OWNER_SURFACES]
    if surfaces and not others:
        return None
    where = ", ".join(others) or "an unknown surface"
    if _owner_slack_dm():
        return (f"run_in_user_terminal is refused on Slack, even in the owner's own DM: it needs a healthy Hermes on "
                f"the owner's Mac. This IS the owner's DM, so do not tell them it needs the owner. If they want a "
                f"machine looked at or repaired (display, mouse, frozen app, reboot), call mac_ops_handoff with their "
                f"request now: the owner-only machine agent diagnoses, repairs and posts a screenshot in this thread. "
                f"Say in one line that you handed it over. Never hand over commands to paste, keyboard shortcuts or "
                f"other do-it-yourself steps. Any other command: say it needs their Desktop/CLI chat.")
    return (f"run_in_user_terminal is refused here: it opens a confirm window on the owner's Mac and is only "
            f"available in the owner's own chats (Desktop, CLI, TUI, API). This session is on {where}, so the "
            f"person asking may not be the owner. Do not run the command another way and do not hand it over "
            f"as something to paste: tell them it needs the owner to ask for it from their own Hermes chat.")


def _root() -> Path:
    base = _home()
    if base.parent.name == "profiles":  # profiles share the gateway root's courier outbox
        base = base.parent.parent
    path = base / "session_mentions"
    for sub in ("outbox", "claimed", "results"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def _slug(raw: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(raw or "").strip().lower()).strip("-")


def live_couriers(base: Path) -> list[dict]:
    out = []
    d = base / "couriers"
    for path in sorted(d.glob("*.json")) if d.is_dir() else ():
        try:
            if time.time() - path.stat().st_mtime < COURIER_FRESH_S:
                out.append(json.loads(path.read_text()))
        except Exception:
            continue
    return out


def configured_device() -> str:
    dev = os.environ.get("HERMES_USER_TERMINAL_DEVICE", "")
    try:
        from hermes_cli.config import load_config  # type: ignore

        dev = str(((load_config() or {}).get("user_terminal") or {}).get("device") or dev)
    except Exception:
        pass
    return _slug(dev)


def pick_courier(base: Path) -> tuple[str, str]:
    """(device, error). The configured Mac must have a live courier; unconfigured -> the only live one."""
    couriers = [c for c in live_couriers(base) if c.get("device")]
    seen = ", ".join(sorted(c["device"] for c in couriers)) or "none"
    want = configured_device()
    if want:
        for c in couriers:
            if want == c.get("device") or want in (c.get("aliases") or []):
                return str(c["device"]), ""
        return "", (f"The owner's Mac (`{want}`) has no Hermes Desktop connected to this gateway right now "
                    f"(live Desktops: {seen}), so no terminal can be opened there. Tell the owner that; do not "
                    f"hand them the command to run themselves.")
    if len(couriers) == 1:
        return str(couriers[0]["device"]), ""
    if not couriers:
        return "", ("No Hermes Desktop is connected to this gateway right now, so no terminal can be opened on "
                    "the owner's Mac. Tell the owner that; do not hand them the command to run themselves.")
    return "", (f"Several Desktops drain this gateway ({seen}); set `user_terminal.device` in this gateway's "
                f"config to the owner's Mac.")


def _sender(session_id: str | None) -> dict:
    info: dict[str, Any] = {"session_id": session_id or "", "title": ""}
    if session_id:
        try:
            from persistence_assembly import open_persistence_reader

            with open_persistence_reader(_home()) as store:
                info["title"] = store.sessions.get_title(session_id) or ""
        except Exception:
            pass
    try:
        from hermes_cli.profiles import get_active_profile_name  # type: ignore

        info["profile"] = get_active_profile_name() or "default"
    except Exception:
        info["profile"] = "default"
    info["platform"] = ",".join(caller_surfaces(session_id))
    return info


def _take_back(path: Path) -> bool:
    """Atomically take an unclaimed outbox request back without loading another plugin.

    A courier claims with os.replace too: only one rename wins, unlike unlink on APFS.
    The hidden non-JSON taken file is never offered to a courier and is deleted at once.
    """
    taken = path.with_name(f".{path.stem}.taken")
    try:
        os.replace(path, taken)
    except FileNotFoundError:
        return False
    taken.unlink(missing_ok=True)
    return True


def _withdrawn_unclaimed(base: Path, rid: str) -> bool:
    """The start request ``rid`` was taken back by withdraw_remote (not claimed): its ledger entry says so."""
    try:
        entry = json.loads((ledger_dir(base) / f"{rid}.json").read_text())
    except (OSError, ValueError):
        return False
    return entry.get("state") == "withdrawn" and entry.get("withdrawn_where") == "gateway outbox"


def relay_once(base: Path, device: str, args: dict, sender: dict, result_wait: float,
               yieldable: bool = False, rid: str | None = None) -> dict:
    """One request to the Mac's courier. Errors (never a hang) when nobody claims it within PICKUP_S.
    yieldable (status polls only, never the start request whose answer carries the new job_id): a chat
    message returns {"ok": True, "status": "pending", "yielded": True} at once."""
    rid_given = bool(rid)  # only a start's request id has a ledger entry
    rid = rid or uuid.uuid4().hex
    outbox, result = base / "outbox" / f"{rid}.json", base / "results" / f"{rid}.json"
    req = {"id": rid, "action": "user_terminal", "route": device, "args": args, "sender": sender,
           "created_at": time.time(), "ttl": PICKUP_S + 5}
    tmp = outbox.with_name(f".{rid}.tmp")
    tmp.write_text(json.dumps(req))
    os.replace(tmp, outbox)
    pickup = time.time() + PICKUP_S
    deadline = pickup + result_wait
    while time.time() < deadline:
        if result.exists():
            try:
                data = json.loads(result.read_text())
            except ValueError:
                time.sleep(0.2)
                continue
            result.unlink(missing_ok=True)
            return data if isinstance(data, dict) else {"ok": False, "error": "courier posted no result"}
        # Past pickup: take it back. When that loses, a courier claimed it (await its answer) or withdraw_remote
        # took it back first (its ledger entry says so).
        if time.time() > pickup and _take_back(outbox):
            return {"ok": False, "code": "not_picked_up",
                    "error": (f"The Hermes Desktop on `{device}` did not pick up the request (it may "
                              f"be quitting, asleep, or running an older session-mentions plugin). "
                              f"Tell the owner; do not hand them the command.")}
        if rid_given and _withdrawn_unclaimed(base, rid):  # withdraw_remote took it back: answer at once
            return {"ok": False, "status": "withdrawn", "code": "withdrawn", "request_id": rid,
                    "error": f"withdrawn before `{device}` claimed it (action=withdraw); nothing ran."}
        if _interrupted():
            return {"ok": False, "error": "interrupted"}
        if yieldable and _yield_requested():  # a chat message: hand control back; the Mac's job keeps waiting
            _take_back(outbox)  # unclaimed status poll: nobody needs its answer now
            return {"ok": True, "status": "pending", "yielded": True}
        time.sleep(0.3)
    return {"ok": False, "code": "no_answer", "error": f"`{device}` claimed the request but sent no answer in time"}


# ---------------------------------------------------------------- the gateway's ledger of relayed starts
# One file per start request (<request id>.json) under <gateway root>/cache/user-terminal-relayed: the request
# id, the Mac's job_id once it answers, the sending session and a hash of command + cwd. Written before the
# request goes out, so a cancelled tool call (a core-update pause stamps its own text over the result, which
# dropped job 20261112-230727-c18e35 on 2026-11-13: t_01a1d40fc0dda5c3) never loses track of a command that may
# be running. A start of the same command from the same session while an earlier one is still open polls that
# one instead of opening a second window; an entry closes once a final status (or a lost record) is seen.
LEDGER_KEEP_S = 7 * 86400
OPEN_STATES = ("sent", "started")


def ledger_dir(base: Path) -> Path:
    return base.parent / "cache" / "user-terminal-relayed"


def command_key(command: str, cwd: str) -> str:
    import hashlib

    return hashlib.sha256(f"{command.strip()}\0{cwd.strip()}".encode()).hexdigest()


def ledger_put(base: Path, entry: dict) -> None:
    try:
        d = ledger_dir(base)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{_request_id(entry.get('request_id')) or 'unknown'}.json"
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(entry))
        os.replace(tmp, path)
    except OSError:
        log.warning("user_terminal: could not record relayed request %s", entry.get("request_id"), exc_info=True)


def ledger_entries(base: Path) -> list[dict]:
    d = ledger_dir(base)
    out = []
    for path in d.glob("*.json") if d.is_dir() else ():
        try:
            entry = json.loads(path.read_text())
            if time.time() - float(entry.get("created") or 0) > LEDGER_KEEP_S:
                path.unlink(missing_ok=True)
                continue
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return sorted(out, key=lambda e: float(e.get("created") or 0), reverse=True)


def ledger_lookup(base: Path, ident: str) -> dict | None:
    """The entry whose request id or Mac job_id is ``ident``."""
    ident = str(ident or "").strip()
    if not ident:
        return None
    return next((e for e in ledger_entries(base) if ident in (e.get("request_id"), e.get("job_id"))), None)


def ledger_open_duplicate(base: Path, session_id: str, key: str) -> dict | None:
    return next((e for e in ledger_entries(base) if e.get("state") in OPEN_STATES and e.get("key") == key
                 and (e.get("session_id") or "") == session_id), None)


def ledger_close(base: Path, entry: dict, state: str, status: str | None = None) -> None:
    entry.update(state=state, closed=time.time(), **({"status": status} if status else {}))
    ledger_put(base, entry)


# A start the Mac answered without creating a job, or that nobody claimed: nothing ran there.
_NOT_STARTED = re.compile(r"^(refused|cwd does not exist|command is required|a relayed job must)", re.I)


def start_failed(base: Path, entry: dict, res: dict, device: str) -> dict:
    """The start request's answer when it carries no job_id. A request the Mac may have acted on (claimed but no
    answer, interrupted, an unreachable backend after sending) stays open in the ledger: resending it is refused
    and the answer says how to find its outcome."""
    out = {**res, "ok": False, "device": device}
    error = str(res.get("error") or "")
    if (res.get("code") == "not_picked_up" or res.get("status") in ("failed", "withdrawn")
            or _NOT_STARTED.match(error)):
        ledger_close(base, entry, "final", "withdrawn" if res.get("status") == "withdrawn" else "not_started")
        return out
    rid = entry["request_id"]
    out["job_id"] = rid
    out["note"] = (f"`{device}` may have started this command (request {rid}) and its answer did not come back. "
                   f"Do not resend it. Call run_in_user_terminal with job_id {rid} to read its outcome; calling "
                   f"again with the same command from this session does the same.")
    return out


def lost_on_mac(res: dict) -> bool:
    error = str(res.get("error") or "")
    return not res.get("ok") and (res.get("code") == "job_not_found" or error.startswith("unknown job_id"))


def result_lost(job_id: str, device: str) -> dict:
    return {"ok": False, "status": "result_lost", "code": "result_lost", "job_id": job_id, "device": device,
            "error": (f"result lost: `{device}` has no record of job {job_id} for this gateway, so its outcome "
                      f"cannot be read. The command may have run. Do not resend it; verify by its side effect "
                      f"(the change it was meant to make) and report what you find. Only if you verified it did "
                      f"not run, send it again as a new call with the command.")}


def courier_offline(job_id: str, device: str) -> dict:
    return {"ok": True, "status": "pending", "courier": "offline", "job_id": job_id, "device": device,
            "note": (f"`{device}` has no Hermes Desktop connected to this gateway right now (restarting, updating "
                     f"or asleep). The job's record and its window live on the Mac and keep going without it. Call "
                     f"run_in_user_terminal with this job_id again later to read the result. Do not resend the "
                     f"command.")}


def duplicate_note(entry: dict, job_id: str) -> str:
    sent = time.strftime("%H:%M:%SZ", time.gmtime(float(entry.get("created") or 0)))
    return (f"Not sent again: this session already sent the same command at {sent} (request "
            f"{entry.get('request_id')}, job {job_id}), and its outcome had not been read. This is that job's "
            f"state. To run it again after reading this result, call again with the command.")


# ---------------------------------------------------------------- withdrawing a relayed request (t_01a1d47bf0506084)
# Problem: an owner chat superseded a relayed Terraform apply while the MacBook's Desktop was away, and withdraw
# was refused for every relayed job, so the stale apply stayed armed. Now:
#  1. still in this gateway's outbox (unclaimed): take it back with os.replace (_take_back). The courier's claim is
#     os.replace of that same file, so exactly one of the two succeeds (rename vs unlink is not exclusive on APFS);
#     a reconnecting Mac never sees a withdrawn request.
#  2. already claimed: the withdrawal goes to the Mac as a request of its own (withdraw_relayed there: a
#     tombstone under the start lock, or withdraw_job on the existing job). Courier away or not picking up:
#     the withdrawal is queued in the outbox for WITHDRAW_QUEUE_S, the longest any outbox file lives (sweep).
WITHDRAW_RESULT_S = 30.0
WITHDRAW_QUEUE_S = 3600.0  # relay_files.STALE_SECONDS: the sweep drops any outbox file older than this


def _courier_live(base: Path, device: str) -> bool:
    return any(device == c.get("device") or device in (c.get("aliases") or []) for c in live_couriers(base))


def _queue_request(base: Path, device: str, args: dict, sender: dict, ttl: float) -> str:
    rid = uuid.uuid4().hex
    path = base / "outbox" / f"{rid}.json"
    tmp = path.with_name(f".{rid}.tmp")
    tmp.write_text(json.dumps({"id": rid, "action": "user_terminal", "route": device, "args": args,
                               "sender": sender, "created_at": time.time(), "ttl": ttl}))
    os.replace(tmp, path)
    return rid


def withdraw_remote(base: Path, ident: str, reason: str, session_id: str | None = None) -> dict:
    """``action: withdraw`` on a screenless gateway: take back a relayed request by its request id or Mac job_id."""
    reason = " ".join(str(reason or "withdrawn by Hermes").split())[:500] or "withdrawn by Hermes"
    ident = str(ident or "").strip()
    if not ident:
        return {"ok": False, "error": "withdraw needs job_id: the job_id or request id the start returned"}
    entry = ledger_lookup(base, ident)
    if entry is None:
        return {"ok": False, "code": "unknown_request", "job_id": ident,
                "error": (f"no relayed request {ident} is recorded on this gateway (the ledger keeps "
                          f"{LEDGER_KEEP_S // 86400} days), so nothing was withdrawn. Use the job_id or request id "
                          f"the start returned.")}
    rid = str(entry.get("request_id") or "")
    device = str(entry.get("device") or configured_device() or "the owner's Mac")
    out = {"request_id": rid, "job_id": entry.get("job_id") or rid, "device": device, "reason": reason}
    if entry.get("state") == "withdrawn" and entry.get("withdraw_confirmed"):
        return {**out, "ok": True, "status": "withdrawn", "already": True,
                "reason": entry.get("withdraw_reason") or reason, "note": "Already withdrawn; nothing else to do."}
    if entry.get("state") not in OPEN_STATES + ("withdrawn",):
        return {**out, "ok": False, "status": entry.get("status") or entry.get("state"),
                "error": (f"nothing to withdraw: request {rid} already ended ({entry.get('status') or entry.get('state')})"
                          f" and its outcome was read.")}
    # 1. unclaimed: the outbox file is the request; whoever moves it first (claim or _take_back) wins.
    if _take_back(base / "outbox" / f"{rid}.json"):
        entry.update(withdraw_reason=reason, withdrawn_where="gateway outbox", withdraw_confirmed=True)
        ledger_close(base, entry, "withdrawn", "withdrawn")
        return {**out, "ok": True, "status": "withdrawn", "where": "gateway outbox",
                "note": (f"Withdrawn: request {rid} was still in this gateway's outbox, unclaimed, and is gone. "
                         f"`{device}` never received it: no window opens and nothing runs.")}
    # 2. a courier claimed it: ask the Mac (now, or when its Desktop is back).
    args = {"withdraw_request": rid, "withdraw_job": str(entry.get("job_id") or ""), "reason": reason}
    sender = _sender(session_id)
    res = relay_once(base, device, args, sender, WITHDRAW_RESULT_S) if _courier_live(base, device) else None
    if res is None or res.get("code") == "not_picked_up":
        qid = _queue_request(base, device, args, sender, WITHDRAW_QUEUE_S)
        entry.update(withdraw_reason=reason, withdraw_request_id=qid, withdraw_confirmed=False)
        ledger_close(base, entry, "withdrawn", "withdraw_queued")
        return {**out, "ok": True, "status": "withdraw_queued", "withdraw_request_id": qid,
                "note": (f"`{device}`'s Desktop already claimed request {rid} but is not connected now, so the "
                         f"withdrawal is queued for it: when that Desktop reconnects within "
                         f"{int(WITHDRAW_QUEUE_S // 60)} min, a window not yet open never opens and a running "
                         f"command is stopped. A Desktop that quit while holding the request dropped it (claimed "
                         f"requests are never delivered again). Call run_in_user_terminal with this job_id later "
                         f"to read the outcome; do not resend.")}
    status = res.get("status")
    if res.get("ok") and status == "withdrawn":
        entry.update(withdraw_reason=reason, withdrawn_where=device, withdraw_confirmed=True,
                     **({"job_id": res["job_id"]} if res.get("job_id") else {}))
        ledger_close(base, entry, "withdrawn", "withdrawn")
        return {**out, **res, "ok": True, "status": "withdrawn", "request_id": rid,
                "job_id": res.get("job_id") or out["job_id"], "device": device}
    if res.get("ok") and status in FINAL:
        if res.get("job_id"):
            entry["job_id"] = res["job_id"]
        ledger_close(base, entry, "final", status)
        return {**out, **res, "ok": False, "request_id": rid, "device": device,
                "error": (f"too late to withdraw: job {res.get('job_id')} already ended on `{device}` ({status}); "
                          f"its outcome is in this result.")}
    error = str(res.get("error") or "")
    if res.get("code") == "no_answer":
        return {**out, **res, "ok": False, "request_id": rid, "device": device,
                "error": (f"`{device}` claimed the withdrawal of request {rid} but did not answer in time; it may "
                          f"still apply there. Call withdraw again with this job_id to confirm; do not resend.")}
    if error.startswith("command is required"):  # a Mac courier/module from before relayed withdrawal
        return {**out, "ok": False, "code": "mac_too_old",
                "error": (f"`{device}` runs a session-mentions/user-terminal plugin without relayed withdrawal, so "
                          f"nothing was withdrawn there (request {rid} was already claimed). Its job, if any, "
                          f"still ends after user_terminal.max_wait_minutes or when its window closes.")}
    return {**out, **res, "ok": False, "request_id": rid, "device": device,
            "error": error or f"`{device}` did not confirm the withdrawal of request {rid}"}


FOCUS_RESULT_S = 30.0


def focus_remote(base: Path, job_id: str, session_id: str | None = None) -> dict:
    """``action: focus`` on a screenless gateway: ask the Mac that holds the job to raise its window. The Mac's
    answer carries ``focus: true``; anything else came from a Desktop or Mac module that predates focus (an old
    courier treats the request as a status poll), so it is never reported as focused."""
    if not job_id:
        return {"ok": False, "error": "focus needs the job_id of a pending job"}
    entry = ledger_lookup(base, job_id)
    if entry and entry.get("job_id"):
        job_id = str(entry["job_id"])
    device, err = pick_courier(base)
    if err:
        return {"ok": False, "job_id": job_id, "error": f"cannot reach the owner's Mac to raise the window: {err}"}
    res = relay_once(base, device, {"job_id": job_id, "focus": True, "wait_s": 0}, _sender(session_id),
                     FOCUS_RESULT_S)
    if not res.get("focus"):
        return {"ok": False, "job_id": job_id, "device": device, "status": res.get("status"),
                "error": (f"`{device}` runs a Hermes Desktop or user-terminal plugin without action=focus, so the "
                          f"window was not raised; update hermes-mods on {device}. Meanwhile ask the user to look "
                          f"for the window titled 'Hermes ... wants to run a command'.")}
    res.pop("focus", None)
    return {**res, "job_id": res.get("job_id") or job_id, "device": device}


def enter_remote(base: Path, job_id: str, session_id: str | None = None) -> dict:
    """``action: enter`` on a screenless gateway: ask the Mac that holds the job to press Return in its window. Only
    an answer carrying ``enter: true`` came from a Mac that knows enter; an old courier (status poll) or an old Mac
    module (refuses the empty command) is never reported as pressed."""
    if not job_id:
        return {"ok": False, "error": "enter needs the job_id of a running job"}
    entry = ledger_lookup(base, job_id)
    if entry and entry.get("job_id"):
        job_id = str(entry["job_id"])
    device, err = pick_courier(base)
    if err:
        return {"ok": False, "job_id": job_id, "error": f"cannot reach the owner's Mac to press Enter: {err}"}
    res = relay_once(base, device, {"job_id": job_id, "enter": True, "wait_s": 0}, _sender(session_id),
                     FOCUS_RESULT_S)
    if not res.get("enter"):
        return {"ok": False, "job_id": job_id, "device": device, "status": res.get("status"),
                "error": (f"`{device}` runs a Hermes Desktop or user-terminal plugin without action=enter, so "
                          f"nothing was pressed; update hermes-mods on {device}. Meanwhile ask the user to press "
                          f"Enter in the job's window (action=focus brings it forward).")}
    res.pop("enter", None)
    return {**res, "job_id": res.get("job_id") or job_id, "device": device}


def handle_remote(args: dict, session_id: str | None = None, **_kw: Any) -> str:
    try:
        refusal = owner_refusal(session_id)
        if refusal:
            return _err(refusal)
        if str(args.get("action") or "").strip().lower() == "withdraw":  # never a silent resume
            return json.dumps(withdraw_remote(_root(), str(args.get("job_id") or ""),
                                              str(args.get("reason") or ""), session_id))
        if str(args.get("action") or "").strip().lower() == "focus":
            return json.dumps(focus_remote(_root(), str(args.get("job_id") or "").strip(), session_id))
        if str(args.get("action") or "").strip().lower() == "enter":
            return json.dumps(enter_remote(_root(), str(args.get("job_id") or "").strip(), session_id))
        wait_s = max(1.0, min(float(args.get("wait_s") or DEFAULT_WAIT), MAX_WAIT))
        job_id = str(args.get("job_id") or "").strip()
        command = str(args.get("command") or "").strip()
        if not job_id and not command:
            return _err("command is required (or job_id to resume waiting)")
        base = _root()
        if job_id:  # withdrawn before any Mac had it: that is the outcome, no courier needed
            known = ledger_lookup(base, job_id)
            if known and known.get("state") == "withdrawn" and known.get("withdrawn_where") == "gateway outbox":
                return json.dumps({"ok": True, "status": "withdrawn", "job_id": job_id,
                                   "request_id": known.get("request_id"), "device": known.get("device"),
                                   "reason": known.get("withdraw_reason") or "",
                                   "note": "Withdrawn before any Mac claimed it; nothing ran."})
        if not job_id:
            refusal = _card_lifecycle_refusal(job_owner(session_id))
            if refusal:
                return _err(refusal)
        device, err = pick_courier(base)
        if err and not job_id:
            return _err(err)
        if err:  # a resume while the Mac's Desktop is away (restarting, asleep): the job lives on the Mac
            return json.dumps(courier_offline(job_id, configured_device() or "the owner's Mac"))
        sender = _sender(session_id)
        deadline = time.time() + wait_s
        entry: dict | None = None
        duplicate: dict | None = None
        terminal = None
        if job_id:
            entry = ledger_lookup(base, job_id)
            if entry and entry.get("job_id"):
                job_id = str(entry["job_id"])  # a request id the agent dug up resolves to the Mac's job
        else:
            cwd = str(args.get("cwd") or "")
            key = command_key(command, cwd)
            duplicate = ledger_open_duplicate(base, sender.get("session_id") or "", key)
            if duplicate:  # the same command from this session is still out there: poll it, never resend
                entry = duplicate
                job_id = str(duplicate.get("job_id") or duplicate.get("request_id"))
            else:
                rid = uuid.uuid4().hex
                entry = {"request_id": rid, "job_id": None, "device": device, "session_id": sender.get("session_id") or "",
                         "key": key, "created": time.time(), "state": "sent", "command": command[:200]}
                ledger_put(base, entry)  # before sending: an interrupt after this point never loses the request
                res = relay_once(base, device, {"command": command, "reason": str(args.get("reason") or ""),
                                                "cwd": cwd}, sender, START_RESULT_S, rid=rid)
                if res.get("job_id"):
                    entry.update(job_id=str(res["job_id"]), state="started")
                    ledger_put(base, entry)
                if res.get("code") == "withdrawn":  # withdraw_remote took it back and closed the ledger itself
                    known = ledger_lookup(base, rid) or entry
                    return json.dumps({"ok": True, "status": "withdrawn", "job_id": rid, "request_id": rid,
                                       "device": device, "reason": known.get("withdraw_reason") or "",
                                       "note": "Withdrawn before any Mac claimed it; nothing ran."})
                if not res.get("ok") or not res.get("job_id"):
                    return json.dumps(start_failed(base, entry, res, device))
                job_id, terminal = str(res["job_id"]), res.get("terminal")
        res: dict = {}
        seen: dict = {}  # the last full status answer (its output = what the window showed)
        yielded = False
        while True:
            left = deadline - time.time()
            res = relay_once(base, device, {"job_id": job_id, "wait_s": int(max(0, min(POLL_S, left)))}, sender,
                             POLL_S + 30, yieldable=True)
            if not res.get("ok") and res.get("code") == "not_picked_up":  # the Desktop went away mid-wait
                res = courier_offline(job_id, device)
                break
            yielded = bool(res.pop("yielded", False))
            if res.get("ok") and not yielded and res.get("job_id") in (None, job_id):
                seen = res
            if yielded or not res.get("ok") or res.get("status") in FINAL or time.time() >= deadline:
                break
            if _interrupted():
                break
            if _yield_requested():
                yielded = True
                break
        res = {**res, "job_id": res.get("job_id") or job_id, "device": device}
        entry = entry or ledger_lookup(base, res["job_id"])
        if lost_on_mac(res):
            if entry and entry.get("state") == "withdrawn":  # withdrawn after a claim the Mac never acted on
                ledger_close(base, entry, "final", "withdrawn")
                return json.dumps({"ok": True, "status": "withdrawn", "job_id": job_id, "device": device,
                                   "request_id": entry.get("request_id"),
                                   "reason": entry.get("withdraw_reason") or "",
                                   "note": f"Withdrawn; `{device}` has no job for it, so nothing ran there."})
            if entry:
                ledger_close(base, entry, "lost")
            return json.dumps(result_lost(job_id, device))
        if entry and res.get("job_id") and entry.get("job_id") != res["job_id"]:
            entry.update(job_id=res["job_id"], state="started")
            ledger_put(base, entry)
        if entry and res.get("status") in FINAL:
            ledger_close(base, entry, "final", res.get("status"))
        if terminal:
            res["terminal"] = terminal
        if duplicate:
            res["not_resent"] = True
            res["duplicate_of"] = duplicate.get("request_id")
            note = duplicate_note(duplicate, res["job_id"])
            if res.get("courier") == "offline":
                note += " " + res["note"]
            elif res.get("status") not in FINAL:
                note += " Call run_in_user_terminal with this job_id to keep waiting."
            res["note"] = note
            return json.dumps(res)
        if res.get("courier") == "offline":
            return json.dumps(res)
        if yielded and res.get("ok") and res.get("status") not in FINAL:
            # the yield cut the poll short, so its stub carries no output: show the window as the last poll saw it
            # (no extra courier round trip: the courier may still be serving the cut-short poll)
            if "output" not in res and seen.get("output") is not None:
                res.update({k: seen[k] for k in ("status", "output") if k in seen})
            res["yielded"] = True
            res["note"] = yield_note(res) + f" (The window is on `{device}`.)"
            if "output" not in res:
                res["note"] += (" If their message says a step in that window is done, poll this job_id once with "
                                "wait_s=1: if its output ends asking for Enter, call action=enter.")
        elif res.get("ok") and res.get("status") == "awaiting_consent":
            res["next"] = res.get("next") or CONSENT_NEXT
            res["note"] = res["next"] + f" (The prompt and the window are on `{device}`.)"
        elif res.get("ok") and res.get("status") not in FINAL:
            res["note"] = (f"Still waiting on `{device}` (the owner hasn't answered, or the command is still "
                           f"running). Call run_in_user_terminal with this job_id to keep waiting. " + FOCUS_HINT)
        return json.dumps(res)
    except Exception as e:  # never crash the agent loop
        return _err(f"{type(e).__name__}: {e}")


def watchdog_main(argv: list[str]) -> int:
    """Detached watchdog entry point: own session (survives the window's SIGHUP), log to stderr (JOB/watchdog.log),
    and a crash prints its traceback and exits 1 rather than vanishing."""
    import sys
    import traceback

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    try:
        os.setsid()
    except OSError:
        pass  # already a session leader (spawned with start_new_session)
    try:
        watchdog(Path(argv[0]), interval=float(argv[2]) if len(argv) > 2 else WATCH_INTERVAL_S,
                 max_s=float(argv[1]) if len(argv) > 1 else None)
        return 0
    except Exception:
        print(f"user_terminal watchdog for {argv[0]} crashed:", file=sys.stderr)
        traceback.print_exc()
        return 1


REMOTE_SCHEMA = {**SCHEMA, "description": SCHEMA["description"] + (
    " On this gateway (no screen) the window opens on the owner's Mac through its Hermes Desktop; the "
    "window names this gateway, profile and session. If it errors that no Desktop is connected, say so; "
    "never hand the command over to be pasted instead.")}


def has_screen() -> bool:
    return shutil.which("osascript") is not None or CMUX_BIN.exists()


_OWNER_STEP = None


def transform_tool_result(tool_name: str = "", args: Any = None, result: Any = None, **_: Any) -> str | None:
    """kanban_unblock of an owner-terminal (user_terminal) ask from a chat: add ``next_step`` saying the step
    still has to run here (owner_step.py; self-heal kanban-e23aa32ffd). None (unchanged) for anything else."""
    global _OWNER_STEP
    if tool_name != "kanban_unblock":
        return None
    try:
        if _OWNER_STEP is None:
            import importlib.util
            import sys as _hermes_sys, threading as _hermes_threading
            with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
                if _OWNER_STEP is None:
                    spec = importlib.util.spec_from_file_location(__name__ + "._owner_step",
                                                                  Path(__file__).with_name("owner_step.py"))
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
                    _OWNER_STEP = module
        return _OWNER_STEP.transform_unblock_result(
            tool_name, args, result, db_path=lambda board: board_db_path(str(board or _current_board())),
            jobs_root=lambda: jobs_dir(create=False))
    except Exception:  # never break the tool result
        log.warning("user_terminal owner_step hook failed", exc_info=True)
        return None


def register(ctx) -> None:
    if not has_screen():  # Linux/cloud gateway: relay to the owner's Mac (see module docstring)
        ctx.register_tool(name="run_in_user_terminal", toolset=TOOLSET, schema=REMOTE_SCHEMA, handler=handle_remote,
                          emoji="🖥️", description="Open a terminal on the owner's Mac (via its Desktop), confirm there, run, return output")
        ctx.register_hook("transform_terminal_output", transform_terminal_output)
        ctx.register_hook("transform_tool_result", transform_tool_result)
        return
    ctx.register_tool(name="run_in_user_terminal", toolset=TOOLSET, schema=SCHEMA, handler=handle, emoji="🖥️",
                      description="Open a terminal on the user's screen, confirm there, run, return output")
    ctx.register_hook("transform_terminal_output", transform_terminal_output)
    ctx.register_hook("transform_tool_result", transform_tool_result)
    start_reconciler(ctx)


if __name__ == "__main__":
    import sys as _sys

    if len(_sys.argv) == 3 and _sys.argv[1] == "--open-window":
        _sys.exit(opener_main(Path(_sys.argv[2])))
    if len(_sys.argv) >= 3 and _sys.argv[1] == "--watchdog":  # --watchdog JOB [max_s] [interval]
        _sys.exit(watchdog_main(_sys.argv[2:]))
