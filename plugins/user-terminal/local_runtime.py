"""Local run_in_user_terminal tool handler, wait loop, terminal-output hints, and relayed-job server endpoints."""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

_ut: Any = globals().get('_ut')

def fail_job(job: Path, error: str, diagnosis: dict | None = None) -> dict:
    """Declare the job ``failed`` only if Hermes wins the single-start gate (``mkdir start.lock``, the same gate
    runner.sh takes right before it runs or records a decline). Winning proves no window started or declined the
    command, and any window that opens later refuses to run it. Losing means a runner owns the job: its status
    (running/ran/declined) is left untouched and returned. The failed status is written atomically (tmp + rename)
    so waits and resumes end at once instead of polling a job no window will ever answer."""
    try:
        (job / "start.lock").mkdir()
    except FileExistsError:
        return _ut.read_status(job)
    (job / "start.lock" / "owner").write_text(f"fail_job {os.getpid()}\n")
    st: dict[str, Any] = {"status": "failed", "error": error, "job_id": job.name}
    if diagnosis:
        st["diagnosis"] = diagnosis
    if not _ut._take_final(job, st):
        return _ut.read_status(job)
    return st


def _open_or_fail(job: Path, prefix: str) -> tuple[str | None, dict | None]:
    """(terminal, None) or (None, failed result) with the failure already on disk. If a runner took the job
    while the openers were failing, fail_job leaves it alone and this reports the window as opened."""
    try:
        return _ut.open_window(job), None
    except _ut.OpenTimedOut as e:
        if not _ut.window_started(job):
            _ut.mark_awaiting_consent(job, e)  # the job's watchdog retries; the user's click is the only step
            return "pending macOS consent", None
        try:
            (job / "open_warning.txt").write_text(str(e))
        except OSError:
            pass
        return "unknown (a window started although its opener reported an error)", None
    except Exception as e:
        st = _ut.fail_job(job, f"{prefix}: {e}", getattr(e, "diagnosis", None))
        if st.get("status") != "failed":
            try:
                (job / "open_warning.txt").write_text(str(e))
            except OSError:
                pass
            return "unknown (a window started although its opener reported an error)", None
        return None, _ut.wait_for(job, 0)


def _reconcile(job: Path) -> None:
    try:
        _ut.watch_once(job, {})
    except Exception as exc:
        if _ut._is_board_busy(exc):
            _ut.log.debug("user_terminal: reconciling %s: board busy (%s); retry next pass", job, exc)
        else:
            _ut.log.exception("user_terminal: reconciling %s failed", job)


def _card_note(job: Path) -> str:
    """Blocked-ask guidance for a card-owned pending request."""
    try:
        meta, owner = _ut._job_meta_owner(job)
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
    grace = _ut._valid_minutes(meta.get("reattach_grace_minutes")) or _ut.reattach_grace_minutes()
    return (f"Card {owner.get('task_id') or owner.get('task')} names a historical local board. "
            "SQLite completion mutation is unsupported; putting a job ID in a block reason does not authorize "
            "automatic resume or hold release. Read-only lifetime/grace observations remain available: "
            f"a resumed run must re-attach within {grace:g} min or the request is withdrawn. "
            "Do not retrospectively enroll this job by inferring CP provenance.")


@_ut._control_scope
def wait_for(job: Path, wait_s: float, reconcile: bool = False, *, tool_control: bool = True) -> dict:
    """Wait for a final status. reconcile=True (poll/resume) also runs a watchdog pass now and every
    WATCH_INTERVAL_S, so a job whose watchdog never started (or died) still ends.
    tool_control=False is only the bounded REST/courier observation path: it has
    no tool invocation and must not inspect or consume another turn's signals.
    It does not authorize execution or suppress lifetime/final-gate checks."""
    deadline = _ut.time.time() + wait_s
    if reconcile:
        _ut._reconcile(job)
    next_check = _ut.time.time() + _ut.WATCH_INTERVAL_S
    st = _ut.read_status(job)
    yielded = False
    while st.get("status") not in _ut.FINAL and _ut.time.time() < deadline:
        control = _ut._tool_control() if tool_control else "continue"
        if control == "stop":
            break
        if control == "yield":
            yielded = True
            break
        _ut.time.sleep(0.5)
        if reconcile and _ut.time.time() >= next_check:
            _ut._reconcile(job)
            next_check = _ut.time.time() + _ut.WATCH_INTERVAL_S
        st = _ut.read_status(job)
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
        result["note"] = _ut.WITHDRAW_MSG.format(reason=st.get("reason") or "withdrawn") + (
            " The window was told; do not re-ask unless the work still needs it.")
    elif st.get("status") == "abandoned":
        result["ok"] = False
        result["note"] = ("The terminal window went away before the command finished (abandoned). Nothing more "
                          "will happen for this job_id; start a new request if it is still needed.")
    elif st.get("status") not in ("ran", "declined") and _ut.awaiting_consent(job):
        consent = _ut.awaiting_consent(job) or {}
        result.update({"status": "awaiting_consent", "next": _ut.CONSENT_NEXT, "note": _ut.CONSENT_NEXT,
                       "consent_error": consent.get("error"), "consent_attempts": consent.get("attempts")})
        if yielded:
            result["yielded"] = True
            result["note"] = _ut.YIELD_NOTE + " " + _ut.CONSENT_NEXT
        card_note = _ut._card_note(job)
        if card_note:
            result["note"] += " " + card_note
    elif st.get("status") not in ("ran", "declined"):
        result["status"] = "pending" if st.get("status") != "running" else "running"
        result["note"] = ("Still waiting (user hasn't answered, or the command is still running). Call "
                          "run_in_user_terminal with this job_id to keep waiting. If it is no longer needed, "
                          "withdraw it immediately (action=withdraw, this job_id, a reason). " + _ut.FOCUS_HINT)
        if yielded:
            result["yielded"] = True
            result["note"] = _ut.YIELD_NOTE
        card_note = _ut._card_note(job)
        if card_note:
            result["note"] += " " + card_note
    log = job / "output.log"
    if log.exists():
        out = _ut.clean_output(log.read_text(errors="replace"))
        if len(out) > _ut.OUTPUT_TAIL:
            out = f"[… {len(out) - _ut.OUTPUT_TAIL} chars trimmed; full log {log}]\n" + out[-_ut.OUTPUT_TAIL:]
        result["output"] = out
    if yielded and result["status"] == "running" and result.get("note", "").startswith(_ut.YIELD_NOTE):
        result["note"] = _ut.yield_note(result) + result["note"][len(_ut.YIELD_NOTE):]  # now that the output is attached
    if result["status"] == "declined":
        result["note"] = "The user declined in the terminal. Do not re-run it unasked; ask what they want instead."
    return result


@_ut._control_scope
def handle(args: dict, session_id: str | None = None, **_kw: Any) -> str:
    try:
        refusal = _ut.owner_refusal(session_id, local_card_worker=True)
        if refusal:
            return _ut._err(refusal)
        attached: dict = {}
        if args.get("action") == "enroll":
            job_id = str(args.get("job_id") or "")
            job = _ut.jobs_dir() / Path(job_id or "x").name
            if not job_id or not job.is_dir() or not isinstance(args.get("enrollment"), dict):
                return _ut._err("enroll requires an existing pending job_id and all exact enrollment fences")
            return json.dumps({"ok": True, "binding": _ut.enroll_terminal_job(job, args["enrollment"])})
        withdraw = str(args.get("action") or "").strip().lower() == "withdraw"
        if str(args.get("action") or "").strip().lower() == "focus":
            job_id = str(args.get("job_id") or "").strip()
            job = _ut.jobs_dir() / Path(job_id or "x").name
            if not job_id or not job.is_dir():
                return _ut._err(f"focus needs the job_id of a pending job; unknown job_id {job_id}")
            return json.dumps(_ut.focus_window(job))
        if str(args.get("action") or "").strip().lower() == "enter":
            job_id = str(args.get("job_id") or "").strip()
            job = _ut.jobs_dir() / Path(job_id or "x").name
            if not job_id or not job.is_dir():
                return _ut._err(f"enter needs the job_id of a running job; unknown job_id {job_id}")
            return json.dumps(_ut.press_enter(job))
        resume_id = str(args.get("job_id") or "").strip()
        if resume_id and not withdraw and (_ut.jobs_dir() / Path(resume_id).name).is_dir():
            # before the sweep and the job's own check: a resumed owning run never withdraws its own request
            attached = _ut.attach_job(_ut.jobs_dir() / Path(resume_id).name, session_id)
        _ut.sweep_jobs(skip=_ut.jobs_dir() / Path(str(args.get("job_id") or "x")).name)
        if withdraw:
            job_id = str(args.get("job_id") or "").strip()
            job = _ut.jobs_dir() / Path(job_id).name
            if not job_id or not job.is_dir():
                return _ut._err(f"unknown job_id {job_id}")
            st = _ut.withdraw_job(job, str(args.get("reason") or "withdrawn by Hermes"))
            return json.dumps({"ok": "error" not in st, "job_id": job.name, **st})
        wait_s = float(args.get("wait_s") or _ut.DEFAULT_WAIT)
        wait_s = max(1.0, min(wait_s, _ut.MAX_WAIT))
        job_id = str(args.get("job_id") or "").strip()
        if job_id:
            job = _ut.jobs_dir() / Path(job_id).name
            if not job.is_dir():
                return _ut._err(f"unknown job_id {job_id}")
            if (job / 'terminal-structural-request.json').exists():
                flow = _ut._cp_flow_module()
                structural = flow.module('structural_enrollment')
                if ((job / structural.CANCEL).exists() or
                        ((job / 'final.lock').exists()
                         and not (job / 'terminal-enrollment-confirmed.json').exists())):
                    structural.compensate_setup(job, _ut._home().resolve(), save=_ut._completion_module().save)
                elif (not (job / 'final.lock').exists() and not (job / 'supervision.json').exists()):
                    from types import SimpleNamespace
                    try:
                        flow.setup(SimpleNamespace(**globals()), job, env=dict(os.environ))
                    except flow.StructuralRequestPending:
                        return json.dumps({'ok': False, 'job_id': job.name, 'status': 'structural_setup_pending',
                            'error': 'Structural request outcome requires exact public recovery; retry this job_id only.'})
            res = _ut.wait_for(job, wait_s, reconcile=True)
            if attached:
                res["attachment"] = attached
            return json.dumps(res)
        command = str(args.get("command") or "").strip()
        if not command:
            return _ut._err("command is required (or job_id to resume waiting)")
        cwd = os.path.expanduser(str(args.get("cwd") or "").strip() or "~")
        if not os.path.isdir(cwd):
            return _ut._err(f"cwd does not exist: {cwd}")
        owner = _ut.job_owner(session_id)
        if owner.get("kind") == "card":
            try:
                from persistence_assembly import profile_scope, store_location
            except ImportError:
                pass
            else:
                if store_location(profile_scope(home=_ut._home().resolve())) is None:
                    try:
                        owner = _ut._card_lifecycle_module().prepare(owner, _ut._home().resolve())
                    except Exception:
                        return _ut._err(_ut.CP_CARD_LIFECYCLE_UNAVAILABLE)
        refusal = _ut._card_lifecycle_refusal(owner)
        if refusal:
            return _ut._err(refusal)
        if owner.get('board_backend') == 'cp' and (
                not os.environ.get('HERMES_CONTROL_PLANE_LEASE_TOKEN')
                or os.environ.get('HERMES_CONTROL_PLANE_RUN_ID') != owner.get('run_id')):
            return _ut._err('CP terminal execution unavailable: authenticated origin lease and live runner supervision required')
        job = _ut.create_job(command, str(args.get("reason") or ""), cwd, owner=owner)
        if owner.get("board_backend") == "cp":
            attached = _ut.attach_job(job, session_id)
            if not attached.get('attached'):
                return json.dumps(_ut.fail_job(job, 'authenticated current-run attachment refused'))
            from types import SimpleNamespace
            flow = _ut._cp_flow_module()
            try:
                flow.setup(SimpleNamespace(**globals()), job, env=dict(os.environ))
            except flow.StructuralRequestPending:
                return json.dumps({'ok': False, 'job_id': job.name, 'status': 'structural_setup_pending',
                    'error': 'Structural request outcome requires exact public recovery. Resume this job_id; do not create another job.'})
            return json.dumps({**_ut.wait_for(job, 0), 'structural_ask': json.loads(
                (job / 'terminal-structural-ask.json').read_text()),
                'note': 'Exact terminal ask recorded. The supervised opener waits for origin settlement and typed enrollment; do not create another hold or job.'})
        _ut.spawn_watchdog(job)
        where, failed = _ut._open_or_fail(job, "could not open a terminal window")
        if failed:
            return json.dumps(failed)
        res = _ut.wait_for(job, wait_s)
        res["terminal"] = where
        return json.dumps(res)
    except Exception as e:  # never crash the agent loop
        return _ut._err(f"{type(e).__name__}: {e}")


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
    if not isinstance(output, str) or _ut._MARK in output:
        return None
    if _ut._NEEDS_SUDO.search(output):
        return _ut.HINT
    if _ut._NEEDS_SSH.search(output):
        return _ut.SSH_HINT
    if _ut._NEEDS_OTHER.search(output):
        return _ut.OTHER_HINT
    return None


def transform_terminal_output(command: str = "", output: str = "", **_: Any) -> str | None:
    hint = _ut.needs_user(output)
    if hint is None:
        return None
    return _ut._CORE_SUDO_TIP.sub("", output).rstrip() + hint


# ---------------------------------------------------------------- relayed jobs (Mac side)

def start_relayed(command: str, reason: str, cwd: str, origin: dict) -> dict:
    """Open the run window for a job relayed from another gateway (dashboard ``POST /start``).

    ``origin.withdraw`` (a reason string) makes it a withdrawal of request ``origin.request_id`` instead (the
    courier sends it on this same route, so a Mac backend whose routes were mounted before /withdraw existed
    still serves it; see withdraw_relayed). A Mac module from before that checks ``command`` first and
    refuses the empty command, so an old Mac never opens a window for a withdrawal."""
    if isinstance(origin, dict) and origin.get("withdraw") is not None:
        return _ut.withdraw_relayed(str(origin.get("request_id") or ""), str(origin.get("gateway") or ""),
                                str(origin.get("withdraw") or ""), str(origin.get("job_id") or ""))
    if isinstance(origin, dict) and origin.get("focus"):  # action=focus rides /start too (a mounted-earlier route)
        return _ut.relayed_focus(str(origin.get("job_id") or ""), str(origin.get("gateway") or ""))
    if isinstance(origin, dict) and origin.get("enter"):  # action=enter rides /start the same way (agent-7e5ac22ea5)
        return _ut.relayed_enter(str(origin.get("job_id") or ""), str(origin.get("gateway") or ""))
    command = str(command or "").strip()
    if not command:
        return {"ok": False, "error": "command is required"}
    if not isinstance(origin, dict) or not str(origin.get("gateway") or "").strip():
        return {"ok": False, "error": "a relayed job must name its origin gateway"}
    origin = dict(origin)
    rid = _ut._request_id(origin.get("request_id"))
    origin.pop("request_id", None)
    gateway = str(origin.get("gateway") or "")
    cwd = os.path.expanduser(str(cwd or "").strip() or "~")
    with _ut._relayed_lock():  # one of start / withdraw of the same request wins (withdraw_relayed)
        if rid:
            origin["request_id"] = rid
            tomb = _ut.relayed_withdrawn(rid, gateway)
            if tomb is not None:  # its gateway took it back before it opened here: never a window
                return {"ok": False, "status": "withdrawn", "code": "withdrawn", "request_id": rid,
                        "reason": tomb.get("reason") or "",
                        "error": f"refused: request {rid} was withdrawn by {gateway} before it opened; nothing ran"}
            prior = _ut.find_relayed_by_request(rid, gateway)
            if prior is not None:  # the same courier request again (a retried POST): never a second window
                return {**_ut.wait_for(prior, 0), "ok": True, "job_id": prior.name, "duplicate_request": True}
        if not os.path.isdir(cwd):
            return {"ok": False, "error": f"cwd does not exist on the Mac: {cwd}"}
        job = _ut.create_job(command, str(reason or ""), cwd, origin, owner={"kind": "relayed", "gateway": gateway})
    if (job / "withdraw").exists():  # withdrawn between create_job and here: no window at all
        # The marker precedes the final result; status.json may still say waiting_for_user.
        return {**_ut.read_status(job), "status": "withdrawn", "ok": False, "job_id": job.name, "code": "withdrawn",
                "error": f"refused: request {rid} was withdrawn by {gateway} before its window opened; nothing ran"}
    _ut.spawn_watchdog(job)  # max age + dead runner; the remote card's board is not readable here
    where, failed = _ut._open_or_fail(job, "could not open a terminal window on the Mac")
    if failed:
        return failed
    res = _ut.wait_for(job, 0)  # usually waiting_for_user -> pending; running/ran when the opener erred late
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
    return rid if _ut._REQUEST_ID.match(rid) else ""


def find_relayed_by_request(request_id: str, gateway: str) -> Path | None:
    """The relayed job a courier request created (meta origin.request_id), for that origin gateway only.

    A gateway that lost the job_id of a start it sent (its tool call was cancelled after the Mac answered)
    still knows the request id, so a poll by that id finds the job and its real result (t_01a1d40fc0dda5c3)."""
    rid = _ut._request_id(request_id)
    if not rid or not gateway:
        return None
    d = _ut.jobs_dir(create=False)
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
    job = _ut.jobs_dir() / Path(str(job_id or "")).name
    if not job_id or not job.is_dir() or not gateway or _ut.job_origin_gateway(job) != gateway:
        job = _ut.find_relayed_by_request(str(job_id or ""), gateway)
    if job is None:
        tomb = _ut.relayed_withdrawn(str(job_id or ""), gateway)
        if tomb is not None:  # withdrawn before any job existed here: that is its outcome, not "not found"
            return {"ok": True, "status": "withdrawn", "job_id": str(job_id), "reason": tomb.get("reason") or "",
                    "note": "withdrawn before a window opened on this Mac; nothing ran"}
        return {"ok": False, "code": "job_not_found",
                "error": f"no job {job_id} on this Mac for gateway {gateway or '(none)'}"}
    return _ut.wait_for(job, max(0.0, min(float(wait_s or 0), 25.0)), reconcile=True, tool_control=False)


def relayed_focus(job_id: str, gateway: str) -> dict:
    """action=focus for a relayed job: same lookup and same origin-gateway rule as relayed_status."""
    job = _ut.jobs_dir() / Path(str(job_id or "x")).name
    if not job_id or not job.is_dir() or not gateway or _ut.job_origin_gateway(job) != gateway:
        job = _ut.find_relayed_by_request(str(job_id or ""), gateway)
    if job is None:
        return {"ok": False, "code": "job_not_found", "focus": True,
                "error": f"no job {job_id} on this Mac for gateway {gateway or '(none)'}"}
    return {**_ut.focus_window(job), "focus": True}


def relayed_enter(job_id: str, gateway: str) -> dict:
    """action=enter for a relayed job: same lookup and same origin-gateway rule as relayed_focus."""
    job = _ut.jobs_dir() / Path(str(job_id or "x")).name
    if not job_id or not job.is_dir() or not gateway or _ut.job_origin_gateway(job) != gateway:
        job = _ut.find_relayed_by_request(str(job_id or ""), gateway)
    if job is None:
        return {"ok": False, "code": "job_not_found", "enter": True,
                "error": f"no job {job_id} on this Mac for gateway {gateway or '(none)'}"}
    return {**_ut.press_enter(job), "enter": True}


# Withdrawal of a relayed request (t_01a1d47bf0506084). The gateway takes an unclaimed request out of its own
# outbox; once a courier claimed it, the withdrawal travels to the Mac like any other request and lands here.
# A tombstone per (gateway, request id) is written under the same lock start_relayed holds while it checks for
# one and creates the job, so exactly one wins: a start that comes later (a courier retry, a slow /start) is
# refused before create_job, and a job that already exists is withdrawn with withdraw_job (marker + final gate,
# its command killed if it runs).
RELAYED_WITHDRAWN_KEEP_S = 7 * 86400


def _relayed_tomb_dir() -> Path:
    d = _ut.jobs_dir().parent / "user-terminal-relayed-withdrawn"  # beside the job dirs, never one of them
    d.mkdir(parents=True, exist_ok=True)
    return d


class _relayed_lock:
    """Exclusive flock serialising start_relayed's create and withdraw_relayed's check (threads + processes)."""

    def __enter__(self):
        import fcntl

        self._f = open(_ut._relayed_tomb_dir() / ".lock", "a+")
        fcntl.flock(self._f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self._f.close()  # closing the descriptor releases the flock
        return False


def _tomb_path(request_id: str, gateway: str) -> Path | None:
    rid, gw = _ut._request_id(request_id), _ut._slug(gateway)
    return _ut._relayed_tomb_dir() / f"{gw}--{rid}.json" if rid and gw else None


def relayed_withdrawn(request_id: str, gateway: str) -> dict | None:
    """The tombstone of a request its gateway withdrew before a job existed here, else None."""
    path = _ut._tomb_path(request_id, gateway)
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
    rid = _ut._request_id(request_id)
    if not gateway or not (rid or job_id):
        return {"ok": False, "error": "a relayed withdrawal must name its origin gateway and request id"}
    with _ut._relayed_lock():
        job = None
        if job_id:
            cand = _ut.jobs_dir() / Path(job_id).name
            if cand.is_dir() and _ut.job_origin_gateway(cand) == gateway:
                job = cand
        if job is None and rid:
            job = _ut.find_relayed_by_request(rid, gateway)
        if job is None:
            path = _ut._tomb_path(rid, gateway)
            if path is None:
                return {"ok": False, "code": "job_not_found",
                        "error": f"no job {job_id} on this Mac for gateway {gateway}"}
            for old in path.parent.glob("*.json"):
                try:
                    if _ut.time.time() - old.stat().st_mtime > _ut.RELAYED_WITHDRAWN_KEEP_S:
                        old.unlink()
                except OSError:
                    pass
            tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps({"request_id": rid, "gateway": gateway, "reason": reason, "at": _ut.time.time()}))
            os.replace(tmp, path)
            return {"ok": True, "status": "withdrawn", "request_id": rid, "job_id": None, "reason": reason,
                    "note": "no window had opened for it on this Mac, and none will"}
    st = _ut.withdraw_job(job, reason)
    out = {**st, "job_id": job.name, "job_dir": str(job), "request_id": rid or None}
    if st.get("withdraw") == "unsupported":
        out.update(ok=False, error=f"{st.get('error')} (Mac job dir {job})")
    else:
        out["ok"] = True
    return out


_EXPORTS = (
    "fail_job",
    "_open_or_fail",
    "_reconcile",
    "_card_note",
    "wait_for",
    "handle",
    "_NEEDS_SUDO",
    "_NEEDS_SSH",
    "_NEEDS_OTHER",
    "_NEEDS_USER",
    "_CORE_SUDO_TIP",
    "_MARK",
    "_HEAD",
    "HINT",
    "SSH_HINT",
    "OTHER_HINT",
    "needs_user",
    "transform_terminal_output",
    "start_relayed",
    "_REQUEST_ID",
    "_request_id",
    "find_relayed_by_request",
    "relayed_status",
    "relayed_focus",
    "relayed_enter",
    "RELAYED_WITHDRAWN_KEEP_S",
    "_relayed_tomb_dir",
    "_relayed_lock",
    "_tomb_path",
    "relayed_withdrawn",
    "withdraw_relayed",
)
