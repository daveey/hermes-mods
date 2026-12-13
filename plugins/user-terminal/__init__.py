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


from contextvars import ContextVar
from functools import wraps

# A non-yieldable courier start must finish learning the remote job identity.
# Retain a consumed coalesced yield only within this handler call, never globally
# or across resumptions. Every observation still validates the public invocation.
_control_wait: ContextVar[dict | None] = ContextVar('user_terminal_control_wait', default=None)


def _control_scope(fn):
    @wraps(fn)
    def invoke(*args, **kwargs):
        if _control_wait.get() is not None:
            return fn(*args, **kwargs)
        token = _control_wait.set({'yield': False})
        try:
            return fn(*args, **kwargs)
        finally:
            _control_wait.reset(token)
    return invoke


def _tool_control(yieldable: bool = True) -> str:
    """Stop interrupts waiting, not the job; yield preserves the pending job.

    Missing/unbound runtime fails closed. Stop persists and wins over a deferred
    yield; this local handoff bit grants no runtime/execution authority.
    """
    from hermes_cli.plugin_runtime import poll_tool_control
    control = poll_tool_control()
    if control == 'stop':
        return control
    state = _control_wait.get()
    if state is None:
        return control
    state['yield'] = state['yield'] or control == 'yield'
    if yieldable and state['yield']:
        state['yield'] = False
        return 'yield'
    return 'continue'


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


def _load_helper_module(path):
    """Attribute access for authority helpers; execution uses the canonical loader."""
    from types import SimpleNamespace
    return SimpleNamespace(**_load_helper_vars(path))
COURIER_FRESH_S = 20.0


class _ModuleProxy:
    """Live view over this module's globals so submodules observe monkeypatches on ``__init__``."""

    def __init__(self, ns: dict[str, Any]) -> None:
        object.__setattr__(self, "_ns", ns)

    def __getattr__(self, name: str) -> Any:
        try:
            return self._ns[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: Any) -> None:
        self._ns[name] = value


_SUBMODULES = (
    "window_ops",
    "job_store",
    "reconcile",
    "idle_sweep",
    "local_runtime",
    "remote_relay",
)


def _bind_submodules() -> None:
    import importlib.util
    import sys

    ns = globals()
    facade = _ModuleProxy(ns)
    here = Path(__file__).parent
    for mod_name in _SUBMODULES:
        path = os.fspath(here / f"{mod_name}.py")
        unique = f"_hermes_ut_{mod_name}_{uuid.uuid4().hex}"
        spec = importlib.util.spec_from_file_location(unique, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load submodule {path}")
        sub = importlib.util.module_from_spec(spec)
        sub._ut = facade
        sys.modules[unique] = sub
        try:
            spec.loader.exec_module(sub)
        finally:
            sys.modules.pop(unique, None)
        for export in sub._EXPORTS:
            ns[export] = getattr(sub, export)


_bind_submodules()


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


def guard_command_asks(tool_name: str = "", args: Any = None, **_: Any) -> dict | None:
    """Keep owner command handoffs out of structured asks as well as chat replies."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        __name__ + "._ask_commands", Path(__file__).with_name("ask_command_guard.py"))
    assert spec is not None and spec.loader is not None
    import sys
    import threading
    with sys.__dict__.setdefault('_hermes_mods_load_lock', threading.RLock()):
        module = importlib.util.module_from_spec(spec)
        previous = sys.modules.get(spec.name)
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
            message = module.check(tool_name, args)
        finally:
            if previous is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = previous
    return {"action": "block", "message": message} if message else None


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", guard_command_asks)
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
