"""Remote mode (screenless gateway): owner authorization, Desktop courier relay, job ledger, and remote actions."""
from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

_ut: Any = globals().get('_ut')

# ---------------------------------------------------------------- remote mode (gateway with no screen)

# Surfaces where the session's user is the owner. Anything else (slack, telegram, discord, cron, ...)
# may be another person or nobody, so the tool refuses rather than open a window on the owner's Mac.
OWNER_SURFACES = frozenset({"desktop", "api_server", "tui", "cli", "local"})
# Local Kanban card workers spawned by hermes-worker-daemon run `hermes chat --oneshot`,
# so their canonical session source is "oneshot" (legacy dispatchers used "kanban").
CARD_WORKER_SURFACES = frozenset({"kanban", "oneshot"})
PICKUP_S = 15.0       # couriers drain on the outbox push (re-sent every 5 s), else every ~3 s
START_RESULT_S = 60.0  # the Mac opens the window and answers
POLL_S = 20            # each status request waits this long on the Mac


def _session_env(name: str) -> str:
    try:
        from gateway.session_context import get_session_env  # type: ignore

        return str(get_session_env(name, "") or "")
    except Exception:
        return os.environ.get(name, "")


def _cp_persistence_reader(home):
    """Admit the canonical backend before any core persistence object opens."""
    from persistence_assembly import open_persistence_reader, profile_scope, store_location
    scope = profile_scope(home=Path(home).resolve())
    target = scope.profile_dir
    # Core selects SQLite for explicit file targets regardless of provider.
    if target.name == 'state.db' or target.is_file() or store_location(scope) is not None:
        raise RuntimeError('Aurora persistence is required; local session readers retired')
    if not target.is_dir():
        raise FileNotFoundError(target)
    return open_persistence_reader(target)


def caller_surfaces(session_id: str | None) -> list[str]:
    """Every identity this turn has: process platform, session platform/source, the session row's source."""
    ids = [os.environ.get("HERMES_PLATFORM", ""), _ut._session_env("HERMES_SESSION_PLATFORM"),
           _ut._session_env("HERMES_SESSION_SOURCE")]
    if session_id:
        try:
            with _ut._cp_persistence_reader(_ut._home()) as store:
                row = store.sessions.get(session_id)
                if row is not None and str(row.source or '').strip():
                    ids.append(str(row.source))
                else:
                    ids.append('canonical_source_unavailable')
        except Exception:
            # Missing canonical evidence is not proof of an owner surface. Keep
            # an explicit veto rather than silently dropping a possible source.
            ids.append('canonical_source_unavailable')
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
    return (_ut._session_env("HERMES_SESSION_PLATFORM").lower() == "slack"
            and _ut._session_env("HERMES_SESSION_CHAT_TYPE").lower() in ("dm", "im")
            and _ut._session_env("HERMES_SESSION_CHAT_ID").startswith("D")
            and _ut._session_env("HERMES_SESSION_USER_ID") in {str(i) for i in ids})


def owner_refusal(session_id: str | None, *, local_card_worker: bool = False) -> str | None:
    """Default-deny; local card workers retain the documented card-owned job flow."""
    surfaces = _ut.caller_surfaces(session_id)
    # Only the local handler admits a dispatcher worker. A card identity alone
    # never overrides messaging/unknown surfaces or grants remote Mac access.
    if (local_card_worker and any(x in _ut.CARD_WORKER_SURFACES for x in surfaces)
            and all(x in _ut.OWNER_SURFACES or x in _ut.CARD_WORKER_SURFACES for x in surfaces)
            and _ut.job_owner(session_id).get("kind") == "card"):
        return None
    others = [x for x in surfaces if x not in _ut.OWNER_SURFACES]
    if surfaces and not others:
        return None
    where = ", ".join(others) or "an unknown surface"
    if _ut._owner_slack_dm():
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
    base = _ut._home()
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
            if _ut.time.time() - path.stat().st_mtime < _ut.COURIER_FRESH_S:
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
    return _ut._slug(dev)


def pick_courier(base: Path) -> tuple[str, str]:
    """(device, error). The configured Mac must have a live courier; unconfigured -> the only live one."""
    couriers = [c for c in _ut.live_couriers(base) if c.get("device")]
    seen = ", ".join(sorted(c["device"] for c in couriers)) or "none"
    want = _ut.configured_device()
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
            with _ut._cp_persistence_reader(_ut._home()) as store:
                info["title"] = store.sessions.get_title(session_id) or ""
        except Exception:
            pass
    try:
        from hermes_cli.profiles import get_active_profile_name  # type: ignore

        info["profile"] = get_active_profile_name() or "default"
    except Exception:
        info["profile"] = "default"
    info["platform"] = ",".join(_ut.caller_surfaces(session_id))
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
        entry = json.loads((_ut.ledger_dir(base) / f"{rid}.json").read_text())
    except (OSError, ValueError):
        return False
    return entry.get("state") == "withdrawn" and entry.get("withdrawn_where") == "gateway outbox"


@_ut._control_scope
def relay_once(base: Path, device: str, args: dict, sender: dict, result_wait: float,
               yieldable: bool = False, rid: str | None = None) -> dict:
    """One request to the Mac's courier. Errors (never a hang) when nobody claims it within PICKUP_S.
    yieldable (status polls only, never the start request whose answer carries the new job_id): a chat
    message returns {"ok": True, "status": "pending", "yielded": True} at once."""
    rid_given = bool(rid)  # only a start's request id has a ledger entry
    rid = rid or uuid.uuid4().hex
    outbox, result = base / "outbox" / f"{rid}.json", base / "results" / f"{rid}.json"
    req = {"id": rid, "action": "user_terminal", "route": device, "args": args, "sender": sender,
           "created_at": _ut.time.time(), "ttl": _ut.PICKUP_S + 5}
    tmp = outbox.with_name(f".{rid}.tmp")
    tmp.write_text(json.dumps(req))
    os.replace(tmp, outbox)
    pickup = _ut.time.time() + _ut.PICKUP_S
    deadline = pickup + result_wait
    while _ut.time.time() < deadline:
        if result.exists():
            try:
                data = json.loads(result.read_text())
            except ValueError:
                _ut.time.sleep(0.2)
                continue
            result.unlink(missing_ok=True)
            return data if isinstance(data, dict) else {"ok": False, "error": "courier posted no result"}
        # Past pickup: take it back. When that loses, a courier claimed it (await its answer) or withdraw_remote
        # took it back first (its ledger entry says so).
        if _ut.time.time() > pickup and _ut._take_back(outbox):
            return {"ok": False, "code": "not_picked_up",
                    "error": (f"The Hermes Desktop on `{device}` did not pick up the request (it may "
                              f"be quitting, asleep, or running an older session-mentions plugin). "
                              f"Tell the owner; do not hand them the command.")}
        if rid_given and _ut._withdrawn_unclaimed(base, rid):  # withdraw_remote took it back: answer at once
            return {"ok": False, "status": "withdrawn", "code": "withdrawn", "request_id": rid,
                    "error": f"withdrawn before `{device}` claimed it (action=withdraw); nothing ran."}
        control = _ut._tool_control(yieldable=yieldable)
        if control == "stop":
            return {"ok": False, "error": "interrupted"}
        if yieldable and control == "yield":  # a chat message: hand control back; the Mac's job keeps waiting
            _ut._take_back(outbox)  # unclaimed status poll: nobody needs its answer now
            return {"ok": True, "status": "pending", "yielded": True}
        _ut.time.sleep(0.3)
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
        d = _ut.ledger_dir(base)
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{_ut._request_id(entry.get('request_id')) or 'unknown'}.json"
        tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(entry))
        os.replace(tmp, path)
    except OSError:
        _ut.log.warning("user_terminal: could not record relayed request %s", entry.get("request_id"), exc_info=True)


def ledger_entries(base: Path) -> list[dict]:
    d = _ut.ledger_dir(base)
    out = []
    for path in d.glob("*.json") if d.is_dir() else ():
        try:
            entry = json.loads(path.read_text())
            if _ut.time.time() - float(entry.get("created") or 0) > _ut.LEDGER_KEEP_S:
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
    return next((e for e in _ut.ledger_entries(base) if ident in (e.get("request_id"), e.get("job_id"))), None)


def ledger_open_duplicate(base: Path, session_id: str, key: str) -> dict | None:
    return next((e for e in _ut.ledger_entries(base) if e.get("state") in _ut.OPEN_STATES and e.get("key") == key
                 and (e.get("session_id") or "") == session_id), None)


def ledger_close(base: Path, entry: dict, state: str, status: str | None = None) -> None:
    entry.update(state=state, closed=_ut.time.time(), **({"status": status} if status else {}))
    _ut.ledger_put(base, entry)


# A start the Mac answered without creating a job, or that nobody claimed: nothing ran there.
_NOT_STARTED = re.compile(r"^(refused|cwd does not exist|command is required|a relayed job must)", re.I)


def start_failed(base: Path, entry: dict, res: dict, device: str) -> dict:
    """The start request's answer when it carries no job_id. A request the Mac may have acted on (claimed but no
    answer, interrupted, an unreachable backend after sending) stays open in the ledger: resending it is refused
    and the answer says how to find its outcome."""
    out = {**res, "ok": False, "device": device}
    error = str(res.get("error") or "")
    if (res.get("code") == "not_picked_up" or res.get("status") in ("failed", "withdrawn")
            or _ut._NOT_STARTED.match(error)):
        _ut.ledger_close(base, entry, "final", "withdrawn" if res.get("status") == "withdrawn" else "not_started")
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
    sent = _ut.time.strftime("%H:%M:%SZ", _ut.time.gmtime(float(entry.get("created") or 0)))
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
    return any(device == c.get("device") or device in (c.get("aliases") or []) for c in _ut.live_couriers(base))


def _queue_request(base: Path, device: str, args: dict, sender: dict, ttl: float) -> str:
    rid = uuid.uuid4().hex
    path = base / "outbox" / f"{rid}.json"
    tmp = path.with_name(f".{rid}.tmp")
    tmp.write_text(json.dumps({"id": rid, "action": "user_terminal", "route": device, "args": args,
                               "sender": sender, "created_at": _ut.time.time(), "ttl": ttl}))
    os.replace(tmp, path)
    return rid


def withdraw_remote(base: Path, ident: str, reason: str, session_id: str | None = None) -> dict:
    """``action: withdraw`` on a screenless gateway: take back a relayed request by its request id or Mac job_id."""
    reason = " ".join(str(reason or "withdrawn by Hermes").split())[:500] or "withdrawn by Hermes"
    ident = str(ident or "").strip()
    if not ident:
        return {"ok": False, "error": "withdraw needs job_id: the job_id or request id the start returned"}
    entry = _ut.ledger_lookup(base, ident)
    if entry is None:
        return {"ok": False, "code": "unknown_request", "job_id": ident,
                "error": (f"no relayed request {ident} is recorded on this gateway (the ledger keeps "
                          f"{_ut.LEDGER_KEEP_S // 86400} days), so nothing was withdrawn. Use the job_id or request id "
                          f"the start returned.")}
    rid = str(entry.get("request_id") or "")
    device = str(entry.get("device") or _ut.configured_device() or "the owner's Mac")
    out = {"request_id": rid, "job_id": entry.get("job_id") or rid, "device": device, "reason": reason}
    if entry.get("state") == "withdrawn" and entry.get("withdraw_confirmed"):
        return {**out, "ok": True, "status": "withdrawn", "already": True,
                "reason": entry.get("withdraw_reason") or reason, "note": "Already withdrawn; nothing else to do."}
    if entry.get("state") not in _ut.OPEN_STATES + ("withdrawn",):
        return {**out, "ok": False, "status": entry.get("status") or entry.get("state"),
                "error": (f"nothing to withdraw: request {rid} already ended ({entry.get('status') or entry.get('state')})"
                          f" and its outcome was read.")}
    # 1. unclaimed: the outbox file is the request; whoever moves it first (claim or _take_back) wins.
    if _ut._take_back(base / "outbox" / f"{rid}.json"):
        entry.update(withdraw_reason=reason, withdrawn_where="gateway outbox", withdraw_confirmed=True)
        _ut.ledger_close(base, entry, "withdrawn", "withdrawn")
        return {**out, "ok": True, "status": "withdrawn", "where": "gateway outbox",
                "note": (f"Withdrawn: request {rid} was still in this gateway's outbox, unclaimed, and is gone. "
                         f"`{device}` never received it: no window opens and nothing runs.")}
    # 2. a courier claimed it: ask the Mac (now, or when its Desktop is back).
    args = {"withdraw_request": rid, "withdraw_job": str(entry.get("job_id") or ""), "reason": reason}
    sender = _ut._sender(session_id)
    res = _ut.relay_once(base, device, args, sender, _ut.WITHDRAW_RESULT_S) if _ut._courier_live(base, device) else None
    if res is None or res.get("code") == "not_picked_up":
        qid = _ut._queue_request(base, device, args, sender, _ut.WITHDRAW_QUEUE_S)
        entry.update(withdraw_reason=reason, withdraw_request_id=qid, withdraw_confirmed=False)
        _ut.ledger_close(base, entry, "withdrawn", "withdraw_queued")
        return {**out, "ok": True, "status": "withdraw_queued", "withdraw_request_id": qid,
                "note": (f"`{device}`'s Desktop already claimed request {rid} but is not connected now, so the "
                         f"withdrawal is queued for it: when that Desktop reconnects within "
                         f"{int(_ut.WITHDRAW_QUEUE_S // 60)} min, a window not yet open never opens and a running "
                         f"command is stopped. A Desktop that quit while holding the request dropped it (claimed "
                         f"requests are never delivered again). Call run_in_user_terminal with this job_id later "
                         f"to read the outcome; do not resend.")}
    status = res.get("status")
    if res.get("ok") and status == "withdrawn":
        entry.update(withdraw_reason=reason, withdrawn_where=device, withdraw_confirmed=True,
                     **({"job_id": res["job_id"]} if res.get("job_id") else {}))
        _ut.ledger_close(base, entry, "withdrawn", "withdrawn")
        return {**out, **res, "ok": True, "status": "withdrawn", "request_id": rid,
                "job_id": res.get("job_id") or out["job_id"], "device": device}
    if res.get("ok") and status in _ut.FINAL:
        if res.get("job_id"):
            entry["job_id"] = res["job_id"]
        _ut.ledger_close(base, entry, "final", status)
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
    entry = _ut.ledger_lookup(base, job_id)
    if entry and entry.get("job_id"):
        job_id = str(entry["job_id"])
    device, err = _ut.pick_courier(base)
    if err:
        return {"ok": False, "job_id": job_id, "error": f"cannot reach the owner's Mac to raise the window: {err}"}
    res = _ut.relay_once(base, device, {"job_id": job_id, "focus": True, "wait_s": 0}, _ut._sender(session_id),
                     _ut.FOCUS_RESULT_S)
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
    entry = _ut.ledger_lookup(base, job_id)
    if entry and entry.get("job_id"):
        job_id = str(entry["job_id"])
    device, err = _ut.pick_courier(base)
    if err:
        return {"ok": False, "job_id": job_id, "error": f"cannot reach the owner's Mac to press Enter: {err}"}
    res = _ut.relay_once(base, device, {"job_id": job_id, "enter": True, "wait_s": 0}, _ut._sender(session_id),
                     _ut.FOCUS_RESULT_S)
    if not res.get("enter"):
        return {"ok": False, "job_id": job_id, "device": device, "status": res.get("status"),
                "error": (f"`{device}` runs a Hermes Desktop or user-terminal plugin without action=enter, so "
                          f"nothing was pressed; update hermes-mods on {device}. Meanwhile ask the user to press "
                          f"Enter in the job's window (action=focus brings it forward).")}
    res.pop("enter", None)
    return {**res, "job_id": res.get("job_id") or job_id, "device": device}


@_ut._control_scope
def handle_remote(args: dict, session_id: str | None = None, **_kw: Any) -> str:
    try:
        refusal = _ut.owner_refusal(session_id)
        if refusal:
            return _ut._err(refusal)
        if str(args.get("action") or "").strip().lower() == "withdraw":  # never a silent resume
            return json.dumps(_ut.withdraw_remote(_ut._root(), str(args.get("job_id") or ""),
                                              str(args.get("reason") or ""), session_id))
        if str(args.get("action") or "").strip().lower() == "focus":
            return json.dumps(_ut.focus_remote(_ut._root(), str(args.get("job_id") or "").strip(), session_id))
        if str(args.get("action") or "").strip().lower() == "enter":
            return json.dumps(_ut.enter_remote(_ut._root(), str(args.get("job_id") or "").strip(), session_id))
        wait_s = max(1.0, min(float(args.get("wait_s") or _ut.DEFAULT_WAIT), _ut.MAX_WAIT))
        job_id = str(args.get("job_id") or "").strip()
        command = str(args.get("command") or "").strip()
        if not job_id and not command:
            return _ut._err("command is required (or job_id to resume waiting)")
        base = _ut._root()
        if job_id:  # withdrawn before any Mac had it: that is the outcome, no courier needed
            known = _ut.ledger_lookup(base, job_id)
            if known and known.get("state") == "withdrawn" and known.get("withdrawn_where") == "gateway outbox":
                return json.dumps({"ok": True, "status": "withdrawn", "job_id": job_id,
                                   "request_id": known.get("request_id"), "device": known.get("device"),
                                   "reason": known.get("withdraw_reason") or "",
                                   "note": "Withdrawn before any Mac claimed it; nothing ran."})
        if not job_id:
            refusal = _ut._card_lifecycle_refusal(_ut.job_owner(session_id))
            if refusal:
                return _ut._err(refusal)
        device, err = _ut.pick_courier(base)
        if err and not job_id:
            return _ut._err(err)
        if err:  # a resume while the Mac's Desktop is away (restarting, asleep): the job lives on the Mac
            return json.dumps(_ut.courier_offline(job_id, _ut.configured_device() or "the owner's Mac"))
        sender = _ut._sender(session_id)
        deadline = _ut.time.time() + wait_s
        entry: dict | None = None
        duplicate: dict | None = None
        terminal = None
        if job_id:
            entry = _ut.ledger_lookup(base, job_id)
            if entry and entry.get("job_id"):
                job_id = str(entry["job_id"])  # a request id the agent dug up resolves to the Mac's job
        else:
            cwd = str(args.get("cwd") or "")
            key = _ut.command_key(command, cwd)
            duplicate = _ut.ledger_open_duplicate(base, sender.get("session_id") or "", key)
            if duplicate:  # the same command from this session is still out there: poll it, never resend
                entry = duplicate
                job_id = str(duplicate.get("job_id") or duplicate.get("request_id"))
            else:
                rid = uuid.uuid4().hex
                entry = {"request_id": rid, "job_id": None, "device": device, "session_id": sender.get("session_id") or "",
                         "key": key, "created": _ut.time.time(), "state": "sent", "command": command[:200]}
                _ut.ledger_put(base, entry)  # before sending: an interrupt after this point never loses the request
                res = _ut.relay_once(base, device, {"command": command, "reason": str(args.get("reason") or ""),
                                                "cwd": cwd}, sender, _ut.START_RESULT_S, rid=rid)
                if res.get("job_id"):
                    entry.update(job_id=str(res["job_id"]), state="started")
                    _ut.ledger_put(base, entry)
                if res.get("code") == "withdrawn":  # withdraw_remote took it back and closed the ledger itself
                    known = _ut.ledger_lookup(base, rid) or entry
                    return json.dumps({"ok": True, "status": "withdrawn", "job_id": rid, "request_id": rid,
                                       "device": device, "reason": known.get("withdraw_reason") or "",
                                       "note": "Withdrawn before any Mac claimed it; nothing ran."})
                if not res.get("ok") or not res.get("job_id"):
                    return json.dumps(_ut.start_failed(base, entry, res, device))
                job_id, terminal = str(res["job_id"]), res.get("terminal")
        res: dict = {}
        seen: dict = {}  # the last full status answer (its output = what the window showed)
        yielded = False
        while True:
            left = deadline - _ut.time.time()
            res = _ut.relay_once(base, device, {"job_id": job_id, "wait_s": int(max(0, min(_ut.POLL_S, left)))}, sender,
                             _ut.POLL_S + 30, yieldable=True)
            if not res.get("ok") and res.get("code") == "not_picked_up":  # the Desktop went away mid-wait
                res = _ut.courier_offline(job_id, device)
                break
            yielded = bool(res.pop("yielded", False))
            if res.get("ok") and not yielded and res.get("job_id") in (None, job_id):
                seen = res
            if yielded or not res.get("ok") or res.get("status") in _ut.FINAL or _ut.time.time() >= deadline:
                break
            control = _ut._tool_control()
            if control == "stop":
                break
            if control == "yield":
                yielded = True
                break
        res = {**res, "job_id": res.get("job_id") or job_id, "device": device}
        entry = entry or _ut.ledger_lookup(base, res["job_id"])
        if _ut.lost_on_mac(res):
            if entry and entry.get("state") == "withdrawn":  # withdrawn after a claim the Mac never acted on
                _ut.ledger_close(base, entry, "final", "withdrawn")
                return json.dumps({"ok": True, "status": "withdrawn", "job_id": job_id, "device": device,
                                   "request_id": entry.get("request_id"),
                                   "reason": entry.get("withdraw_reason") or "",
                                   "note": f"Withdrawn; `{device}` has no job for it, so nothing ran there."})
            if entry:
                _ut.ledger_close(base, entry, "lost")
            return json.dumps(_ut.result_lost(job_id, device))
        if entry and res.get("job_id") and entry.get("job_id") != res["job_id"]:
            entry.update(job_id=res["job_id"], state="started")
            _ut.ledger_put(base, entry)
        if entry and res.get("status") in _ut.FINAL:
            _ut.ledger_close(base, entry, "final", res.get("status"))
        if terminal:
            res["terminal"] = terminal
        if duplicate:
            res["not_resent"] = True
            res["duplicate_of"] = duplicate.get("request_id")
            note = _ut.duplicate_note(duplicate, res["job_id"])
            if res.get("courier") == "offline":
                note += " " + res["note"]
            elif res.get("status") not in _ut.FINAL:
                note += " Call run_in_user_terminal with this job_id to keep waiting."
            res["note"] = note
            return json.dumps(res)
        if res.get("courier") == "offline":
            return json.dumps(res)
        if yielded and res.get("ok") and res.get("status") not in _ut.FINAL:
            # the yield cut the poll short, so its stub carries no output: show the window as the last poll saw it
            # (no extra courier round trip: the courier may still be serving the cut-short poll)
            if "output" not in res and seen.get("output") is not None:
                res.update({k: seen[k] for k in ("status", "output") if k in seen})
            res["yielded"] = True
            res["note"] = _ut.yield_note(res) + f" (The window is on `{device}`.)"
            if "output" not in res:
                res["note"] += (" If their message says a step in that window is done, poll this job_id once with "
                                "wait_s=1: if its output ends asking for Enter, call action=enter.")
        elif res.get("ok") and res.get("status") == "awaiting_consent":
            res["next"] = res.get("next") or _ut.CONSENT_NEXT
            res["note"] = res["next"] + f" (The prompt and the window are on `{device}`.)"
        elif res.get("ok") and res.get("status") not in _ut.FINAL:
            res["note"] = (f"Still waiting on `{device}` (the owner hasn't answered, or the command is still "
                           f"running). Call run_in_user_terminal with this job_id to keep waiting. " + _ut.FOCUS_HINT)
        return json.dumps(res)
    except Exception as e:  # never crash the agent loop
        return _ut._err(f"{type(e).__name__}: {e}")


_EXPORTS = (
    "OWNER_SURFACES",
    "CARD_WORKER_SURFACES",
    "PICKUP_S",
    "START_RESULT_S",
    "POLL_S",
    "_session_env",
    "_cp_persistence_reader",
    "caller_surfaces",
    "_owner_slack_dm",
    "owner_refusal",
    "_root",
    "_slug",
    "live_couriers",
    "configured_device",
    "pick_courier",
    "_sender",
    "_take_back",
    "_withdrawn_unclaimed",
    "relay_once",
    "LEDGER_KEEP_S",
    "OPEN_STATES",
    "ledger_dir",
    "command_key",
    "ledger_put",
    "ledger_entries",
    "ledger_lookup",
    "ledger_open_duplicate",
    "ledger_close",
    "_NOT_STARTED",
    "start_failed",
    "lost_on_mac",
    "result_lost",
    "courier_offline",
    "duplicate_note",
    "WITHDRAW_RESULT_S",
    "WITHDRAW_QUEUE_S",
    "_courier_live",
    "_queue_request",
    "withdraw_remote",
    "FOCUS_RESULT_S",
    "focus_remote",
    "enter_remote",
    "handle_remote",
)
