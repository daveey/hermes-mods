"""File protocol shared by the cross_session tool and the dashboard API.

<HERMES_HOME>/session_mentions/
  outbox/<id>.json    request written by the tool (or forwarded by another Desktop's courier)
  claimed/<id>.json   moved here by the Desktop courier's drain (GET /outbox)
  results/<id>.json   written by POST /result; the tool polls for it
  results/home-courier.json
                      heartbeat from THIS gateway's own Desktop (the "home" courier)

Why a home courier: every Desktop with the session-mentions plugin drains every gateway it is
connected to. Another Mac's Desktop reaches this gateway through a separate (SSH-isolated) serve
process, and core refuses a submit from there into a chat this Mac's Desktop holds open ("This
chat is open in another Hermes window/terminal"). So while the home courier is alive, remote
drainers get nothing; the home courier sends through the socket that owns the open chat.

Targeted requests. Every Desktop connected to a gateway drains its outbox, so a request has to be
able to name the Mac it is for. The tool stamps ``route`` = the gateway part of its target
(``@session:p@<gateway>/<id>`` -> ``<gateway>``). A courier drains with ``courier=<its device
name>`` and ``reach=<every gateway name it can resolve>``, and is registered under
``couriers/<device>.json`` with its aliases. Claim rule (``may_claim``):
  - no route: anyone;
  - ``this-device`` / ``local``: only this gateway's own (home) courier — from anywhere else the
    name is ambiguous (each Desktop calls its own Mac that);
  - a route naming a live courier's device: only that courier (the Mac answers for itself even
    when another Desktop can reach it through a registry connection);
  - otherwise: a courier whose ``reach`` has it. A legacy drain (no ``reach``) keeps the old
    claim-everything behaviour except for the two cases above.
"""
from __future__ import annotations

import fcntl
from contextlib import contextmanager
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

STALE_SECONDS = 3600
HOME_COURIER_ID = "home-courier"
HOME_FRESH_SECONDS = 20.0  # the home Desktop beats every ~10s (from a worker, so hidden windows keep it)
ACTIONS = ("list", "read", "send")
LOCAL_ALIASES = ("this-device", "local")
COURIER_FRESH_SECONDS = 20.0  # couriers drain (or, when pushes reach them, ping) well inside this

# Idle-drain caches (per process; a hot reload of this file starts them empty). Every courier drains
# every ~3s, so on an idle gateway the drain must not re-list empty dirs, re-read courier records or
# re-sweep unchanged dirs. A directory's identity is (dev, ino, mtime_ns, ctime_ns): adding, removing or
# renaming an entry changes mtime and ctime. A key is trusted only when the dir was already older than
# DIR_SETTLE_SECONDS when listed (a coarse timestamp, e.g. 1-2s on HFS+/FAT, could otherwise hide a
# same-tick change) and only for a bounded time (filesystems that do not update dir times at all).
DIR_SETTLE_SECONDS = 2.0
OUTBOX_RECHECK_SECONDS = 30.0  # longest an unchanged, cached-empty outbox goes unlisted
SWEEP_RECHECK_SECONDS = 60.0   # longest a sweep skip lasts (in-place backdating does not touch the dir)

_CACHE_LOCK = threading.Lock()
_EMPTY_DIRS: dict = {}      # dir -> (key, listed_at): the dir held no *.json when listed
_SWEEP_STATE: dict = {}     # dir -> (key, earliest expiry deadline of its files, swept_at)



def _dir_key(path: Path) -> tuple | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)


def _settled(key: tuple | None, at: float) -> bool:
    return key is not None and at - max(key[2], key[3]) / 1e9 >= DIR_SETTLE_SECONDS


def _list_json(path: Path) -> list[Path]:
    """``path.glob('*.json')``, skipping the listing while ``path`` is a settled dir already seen empty."""
    at = time.time()
    key = _dir_key(path)  # taken BEFORE listing: an entry added after it changes the next key
    if key is None:
        return []
    name = str(path)
    with _CACHE_LOCK:
        seen = _EMPTY_DIRS.get(name)
    if seen is not None and seen[0] == key and 0 <= at - seen[1] < OUTBOX_RECHECK_SECONDS:
        return []
    found = list(path.glob("*.json"))
    with _CACHE_LOCK:
        if not found and _settled(key, at):
            _EMPTY_DIRS[name] = (key, at)
        else:
            _EMPTY_DIRS.pop(name, None)
    return found


def norm_name(raw: Any) -> str:
    """Gateway / device names compare as slugs (`MacBook Pro` == `macbook-pro`)."""
    out, dash = [], False
    for ch in str(raw or "").strip().lower():
        if ch.isalnum():
            out.append(ch)
            dash = False
        elif not dash and out:
            out.append("-")
            dash = True
    return "".join(out).strip("-")


def names(raw: Any) -> list[str]:
    items = raw.split(",") if isinstance(raw, str) else (raw if isinstance(raw, (list, tuple, set)) else [])
    return sorted({n for n in (norm_name(x) for x in items) if n})


def route_of_target(target: Any) -> str:
    """The gateway a session/task ref names: `@session:p@gw/id`, `@task:b@gw/t_..`, `gw:id`. '' = origin."""
    text = str(target or "").strip().strip("`\"'")
    for prefix in ("@session:", "@task:"):
        while text.startswith(prefix):
            text = text[len(prefix):].strip("`\"'")
    if "/" in text:
        head = text.split("/", 1)[0]
        return norm_name(head.rsplit("@", 1)[1]) if "@" in head else ""
    if ":" in text:
        return norm_name(text.split(":", 1)[0])
    return ""


def root() -> Path:
    try:
        from hermes_constants import get_hermes_home
        base = Path(str(get_hermes_home()))
    except Exception:
        base = Path(os.path.expanduser("~/.hermes"))
    # A named profile (<root>/profiles/<name>) shares the gateway root's outbox: the Desktop
    # courier drains only the root dashboard, so a profile-local outbox would never be picked up.
    if base.parent.name == "profiles":
        base = base.parent.parent
    path = base / "session_mentions"
    for sub in ("outbox", "claimed", "results"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def atomic_write(path: Path, payload: Any) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload))
    os.replace(tmp, path)


SEND_DEDUPE_SECONDS = 7 * 86400


@contextmanager
def _send_ledger(base: Path):
    """One gateway-wide OS lock: includes publication, never the courier/network wait.

    A corrupt ledger fails closed rather than silently delivering a decision twice.
    The lock inode is permanent; only the JSON data is atomically replaced.
    """
    with (base / "send-dedupe.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = base / "send-dedupe.json"
        ledger = json.loads(path.read_text()) if path.exists() else {}
        now = time.time()
        ledger = {k: v for k, v in ledger.items() if now - v["created_at"] < SEND_DEDUPE_SECONDS}
        try:
            yield ledger
        finally:
            atomic_write(path, ledger)


def _send_target(target: Any) -> str:
    text = str(target or "").strip().strip("`\"'")
    while text.startswith("@session:"):
        text = text[len("@session:"):].strip("`\"'")
    profile = text.split("/", 1)[0].split("@", 1)[0] if "/" in text else "default"
    return json.dumps([route_of_target(target), profile or "default", session_id_of(target)])


def queue_send(base: Path, req: dict, key: str) -> dict | None:
    """Atomically find/reserve an identity and publish exactly one outbox request."""
    identity = json.dumps([_send_target(req["args"].get("target")), key])
    with _send_ledger(base) as ledger:
        original = ledger.get(identity)
        if original:
            return {"ok": True, "status": "duplicate_pending" if original["state"] == "pending" else "duplicate",
                    "delivered": False, "original": {"request_id": original["request_id"],
                    "sender": original["sender"], "sent_at": original["created_at"], "state": original["state"]}}
        ledger[identity] = {"request_id": req["id"], "sender": req["sender"],
                            "created_at": req["created_at"], "state": "pending"}
        # Persist reservation first: after a crash, uncertainty must not permit a second send.
        atomic_write(base / "send-dedupe.json", ledger)
        try:
            atomic_write(base / "outbox" / f"{req['id']}.json", req)
        except BaseException:
            ledger.pop(identity, None)
            raise
    return None


def finish_send(base: Path, rid: str, result: dict | None = None) -> None:
    """A definite no-delivery releases the key; uncertain/in-flight sends remain pending."""
    if not (base / "send-dedupe.json").exists():
        return
    try:
        with _send_ledger(base) as ledger:
            for identity, entry in list(ledger.items()):
                if entry["request_id"] != rid:
                    continue
                if result is None or (result.get("ok") is False and result.get("retry_safe") is True):
                    del ledger[identity]
                elif result.get("delivered") is True or (result.get("ok") is True and result.get("status") in ("queued", "delivered", "completed")):
                    entry["state"] = result.get("status") or "delivered"
    except Exception:
        # Settlement is shared by unkeyed sends, reads and terminal requests too.
        # Keep the old pending reservation on failure; queue_send still fails closed.
        log.warning("session-mentions: dedupe settlement failed for %s; retaining uncertainty", rid, exc_info=True)


def device_info() -> dict:
    """This machine's courier name: config `session_mentions.device_name`, else $HERMES_DEVICE_NAME,
    else the short hostname. Aliases always include the hostname so either name reaches it."""
    import socket
    configured = os.environ.get("HERMES_DEVICE_NAME", "")
    try:
        from hermes_cli.config import load_config  # type: ignore
        configured = str(((load_config() or {}).get("session_mentions") or {}).get("device_name") or configured)
    except Exception:
        pass
    host = norm_name(socket.gethostname().split(".")[0])
    device = norm_name(configured) or host or "this-device"
    # `gateway` rides here (not only in /ping) because /ping is mounted once per backend while this
    # file hot-reloads: a running backend's old ping spreads device_info() and so reports it too.
    return {"device": device, "aliases": sorted({device, host} - {""}), "gateway": gateway_name()}


def gateway_name() -> str:
    """This gateway's hermes-hub registry name (``self_gateway()``), slugged; '' when unknown.
    Hermes writes cross-gateway links with it (``@task:default@hub/t_..``), and a Desktop may know
    the gateway under another connection label (``hub-ec2``), so /ping reports it for the courier."""
    try:
        from hermes_cli.kanban_capability_registry import self_gateway  # type: ignore
        return norm_name(self_gateway())
    except Exception:
        return ""


def safe_id(raw: Any) -> str:
    text = str(raw or "")
    return text if text and all(c.isalnum() or c in "-_" for c in text) and len(text) <= 64 else ""


def home_courier_alive(base: Path | None = None) -> bool:
    base = base or root()
    try:
        return time.time() - (base / "results" / f"{HOME_COURIER_ID}.json").stat().st_mtime < HOME_FRESH_SECONDS
    except OSError:
        return False


def plugin_stamp(loaded: Any = "", disk: Any = "", loaded_at: Any = None) -> dict | None:
    """The courier's plugin.js stamp (git blob shas, see the Desktop plugin), or None when absent/bad."""
    def sha(raw: Any) -> str:
        s = str(raw or "").strip().lower()
        return s if re.fullmatch(r"[0-9a-f]{40}", s) else ""
    if not sha(loaded):
        return None
    try:
        at = float(loaded_at) if loaded_at not in (None, "") else None
    except (TypeError, ValueError):
        at = None
    return {"loaded": sha(loaded), "disk": sha(disk), "loaded_at": at}


def register_courier(base: Path, courier: Any, aliases: Any = (), reach: Any = (), home: bool = False,
                     plugin: dict | None = None) -> str:
    """Record a draining Desktop courier (its device name + aliases, and which plugin.js it runs).
    Returns the device name."""
    device = norm_name(courier)
    if not device or not safe_id(device):
        return ""
    (base / "couriers").mkdir(exist_ok=True)
    record = {"device": device, "aliases": sorted(set(names(aliases)) | {device}), "reach": names(reach),
              "home": bool(home), "at": time.time()}
    if plugin:
        record["plugin"] = plugin
    atomic_write(base / "couriers" / f"{device}.json", record)
    return device


def live_couriers(base: Path | None = None) -> list[dict]:
    base = base or root()
    out = []
    for path in sorted((base / "couriers").glob("*.json")) if (base / "couriers").is_dir() else ():
        try:
            if time.time() - path.stat().st_mtime < COURIER_FRESH_SECONDS:
                out.append(json.loads(path.read_text()))
        except Exception:
            continue
    return out


def may_claim(req: dict, *, home: bool, courier: str = "", reach: list[str] | None = None,
              couriers: list[dict] | None = None) -> bool:
    route = norm_name(req.get("route"))
    if not route:
        return True
    if route in LOCAL_ALIASES:
        return home
    for c in couriers or ():
        if route in (c.get("aliases") or [c.get("device")]):
            return c.get("device") == courier  # that Mac answers for itself
    if reach is None:
        return True  # legacy courier: no reach list
    return route in reach


TERMINAL_REPLAY_S = 60.0  # bounded pickup recovery, never a delayed offline queue


def _terminal_replays(base: Path, device: str) -> list[dict]:
    """Only starts are idempotent by (gateway, request_id) on the Mac. Never replay Enter/send.

    These are persisted freshness stamps, not a process-liveness timer. Refuse future stamps and
    stop at the original claim's recovery horizon; retries never extend that horizon.
    """
    out = []
    now = time.time()
    for path in _list_json(base / "claimed"):
        try:
            req = json.loads(path.read_text())
            args = req.get("args") or {}
            age = now - float(req.get("claimed_at") or 0)
            rid = str(req.get("id") or "")
            if (req.get("claimed_by") != device or req.get("result_recorded")
                    or not 0 <= age < TERMINAL_REPLAY_S or req.get("action") != "user_terminal"
                    or not isinstance(args, dict) or not args.get("command")
                    or set(args) - {"command", "reason", "cwd"}
                    or len(rid) != 32 or any(c not in "0123456789abcdef" for c in rid)
                    or (base / "results" / f"{rid}.json").exists()):
                continue
            out.append({k: v for k, v in req.items()
                        if k not in {"claimed_by", "claimed_at", "claimed_plugin", "result_recorded"}})
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return out


def claim_pending(base: Path | None = None, home: bool = True, courier: Any = "", reach: Any = None,
                  aliases: Any = (), plugin: dict | None = None,
                  replay_user_terminal: bool = False) -> list[dict]:
    """Claim every pending request this courier may serve (see ``may_claim``). A non-home drainer
    (another Mac's Desktop) gets nothing while this gateway's own Desktop courier is alive."""
    base = base or root()
    device = register_courier(base, courier, aliases, reach or (), home, plugin) if courier else ""
    home_alive = (not home) and home_courier_alive(base)
    if home_alive and not device:
        sweep(base)
        return []
    reach_list = None if reach is None else sorted(set(names(reach)) | set(names(aliases)) | ({device} - {""}))
    replays = _terminal_replays(base, device) if replay_user_terminal and device else []
    pending = _list_json(base / "outbox")
    if not pending:  # idle: nothing to route, so no courier records to read
        sweep(base)
        return replays
    couriers = live_couriers(base)
    # While this gateway's own Desktop courier is alive, another Mac's Desktop may still claim a request
    # that ONLY it can serve: addressed to that Mac itself, or to a gateway the home courier cannot reach.
    # Otherwise the home courier skips it ("that Mac answers for itself") and the request is stranded.
    home_names = set()
    if home_alive:
        for c in couriers:
            if c.get("home"):
                home_names |= set(names(c.get("reach") or ())) | set(names(c.get("aliases") or ())) | {norm_name(c.get("device"))}
        home_names.discard("")
    out = list(replays)
    now = time.time()

    def _mtime(p: Path) -> float:  # a request withdrawn (unlinked) after the listing sorts first, then is skipped
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    for path in sorted(pending, key=_mtime):
        try:
            peek = json.loads(path.read_text())
        except Exception:
            peek = {}
        if isinstance(peek, dict) and not may_claim(peek, home=home, courier=device, reach=reach_list, couriers=couriers):
            continue
        if home_alive:
            route = norm_name(peek.get("route")) if isinstance(peek, dict) else ""
            mine = set(names(aliases)) | ({device} - {""})
            if not route or route in LOCAL_ALIASES or not (route in mine or route not in home_names):
                continue
        target = base / "claimed" / path.name
        try:
            os.replace(path, target)  # atomic claim: a second drainer loses the race
        except OSError:
            continue
        try:
            req = json.loads(target.read_text())
        except Exception:
            continue
        if now - float(req.get("created_at") or now) > float(req.get("ttl") or 600):
            write_result(req.get("id"), {"ok": False, "delivered": False, "retry_safe": True,
                                       "error": "request expired before the Desktop picked it up"}, base)
            continue
        if device:
            # Which Desktop took it, running which plugin.js: the trail for "who answered that?".
            stamp = {"claimed_by": device, "claimed_at": now, **({"claimed_plugin": plugin["loaded"]} if plugin else {})}
            try:
                atomic_write(target, {**req, **stamp})
            except OSError:
                pass
        out.append(req)
    sweep(base)
    return out


# ── outbox push (plugin.session-mentions.outbox) ─────────────────────────────
# The Desktop courier used to find new requests only by draining every gateway every 3 s. Now a write to the
# outbox also pushes a small notice on the gateway's event stream, and a Desktop that receives this gateway's
# pushes drains it at once (plus a 60 s safety poll). The notice never carries the requests: the Desktop still
# claims them with GET /outbox, so the claim rule and the ownership checks are unchanged. ``feed`` names the
# gateway's outbox, not the process (the turn-isolation child and every serve process of one gateway share it), so
# the Desktop can map it to its connections from the ``feed`` that /ping and /outbox return.
OUTBOX_EVENT = "outbox"  # wire name: plugin.session-mentions.outbox
_SEQ_LOCK = threading.Lock()
_SEQ = [0]


def feed_id(base: Path | None = None) -> str:
    """``<host>:<12 hex of the outbox root path>``: one id per gateway outbox, the same in every process."""
    import hashlib
    import socket
    path = str((base or root()).resolve())
    return f"{socket.gethostname()}:{hashlib.sha1(path.encode()).hexdigest()[:12]}"


_EMIT_WARNED = [False]


def notify_outbox(base: Path | None = None, heartbeat: bool = False, pending: bool | None = None) -> bool:
    """Push ``plugin.session-mentions.outbox`` {feed, seq[, heartbeat, pending]} to this process's Desktop clients.

    Never raises: a process with no Desktop client (``hermes gateway run``, cron, a worker) or no core at all
    is a no-op, and the request still waits in the outbox for the next drain. The first failure in a process is
    logged at warning, later ones at debug. True when the broadcast call ran."""
    try:
        with _SEQ_LOCK:
            _SEQ[0] += 1
            seq = _SEQ[0]
        payload: dict = {"feed": feed_id(base), "seq": seq}
        if heartbeat:
            payload["heartbeat"] = True
        if pending is not None:
            payload["pending"] = bool(pending)
        from hermes_cli.plugin_events import broadcast_plugin_event  # type: ignore
        broadcast_plugin_event("session-mentions", OUTBOX_EVENT, payload)
        return True
    except Exception as exc:
        import logging
        log = logging.getLogger("session-mentions")
        level = logging.DEBUG if _EMIT_WARNED[0] else logging.WARNING
        _EMIT_WARNED[0] = True
        log.log(level, "session-mentions: outbox push not sent (%s); the courier finds the request on its next drain", exc)
        return False


def write_result(req_id: Any, result: dict, base: Path | None = None) -> bool:
    base = base or root()
    rid = safe_id(req_id)
    if not rid:
        return False
    claimed = base / "claimed" / f"{rid}.json"
    if claimed.is_file():
        req = json.loads(claimed.read_text())
        # Suppress execution replay BEFORE publishing a consumable result. If this write fails,
        # fail the POST so the courier retries; never expose a failure and then re-arm its start.
        atomic_write(claimed, {**req, "result_recorded": True})
    finish_send(base, rid, result)
    atomic_write(base / "results" / f"{rid}.json", result)
    return True


# Human chats a Kanban worker must not inject a turn into. Worker/kanban sessions (and anything
# else we can identify) stay sendable; an unknown target fails closed so a missed lookup cannot
# land in the owner's open conversation.
HUMAN_CHAT_SOURCES = frozenset({"desktop", "cli"})


def session_id_of(target: Any) -> str:
    """Session id from `@session:profile@gw/id`, `@session:profile/id`, `gw:id`, or a bare id."""
    text = str(target or "").strip().strip("`\"'")
    for prefix in ("@session:", "@task:"):
        while text.startswith(prefix):
            text = text[len(prefix):].strip("`\"'")
    if "/" in text:
        text = text.split("/", 1)[1]
    elif ":" in text:
        text = text.split(":", 1)[1]
    return text.strip()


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


def _ro_connect(path: Path, timeout: float = 2.0):
    """Read-only open via shared ``plugins/sqlite_ro.py``."""
    return _sqlite_ro_connect(path, timeout=timeout)


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(str(get_hermes_home()))
    except Exception:
        return Path(os.path.expanduser("~/.hermes"))


def replica_db() -> Path:
    return Path.home() / ".local/state/hermes-hub/hub.db"


def _query_source(db: Path, sql: str, params: tuple) -> str | None:
    if not db.is_file():
        return None
    try:
        con = _ro_connect(db)
    except sqlite3.OperationalError:
        return None
    try:
        row = con.execute(sql, params).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if not row or row[0] is None:
        return None
    text = str(row[0]).strip().lower()
    return text or None


def session_source(target: Any) -> str | None:
    """Source of the target session: this gateway's state.db, else the hermes-hub replica."""
    sid = session_id_of(target)
    if not sid:
        return None
    local = _query_source(
        _hermes_home() / "state.db",
        "SELECT source FROM sessions WHERE id = ?",
        (sid,),
    )
    if local:
        return local
    gw = route_of_target(target)
    if gw:
        return _query_source(
            replica_db(),
            "SELECT json_extract(data, '$.source') FROM replica "
            "WHERE coll = 'sessions' AND gw = ? AND key GLOB ?",
            (gw, f"*/{sid}"),
        )
    return _query_source(
        replica_db(),
        "SELECT json_extract(data, '$.source') FROM replica "
        "WHERE coll = 'sessions' AND key GLOB ?",
        (f"*/{sid}",),
    )


def worker_task_from_env() -> str:
    return os.environ.get("HERMES_KANBAN_TASK", "").strip()


def worker_send_refusal(target: Any, *, kanban_task: str | None = None, source_lookup=None) -> str | None:
    """Refusal text when a Kanban worker would inject into a human chat; None when the send may proceed.

    ``kanban_task=None`` reads HERMES_KANBAN_TASK (the tool). An explicit string, including ``""``,
    is the caller's identity and does not consult the process env (the REST route, which runs in
    the dashboard, not the worker).
    """
    task = worker_task_from_env() if kanban_task is None else str(kanban_task).strip()
    if not task:
        return None
    lookup = source_lookup or session_source
    try:
        source = lookup(target)
    except Exception:
        source = None
    source_l = str(source or "").strip().lower()
    if source_l and source_l not in HUMAN_CHAT_SOURCES:
        return None
    gw = route_of_target(target) or "the target gateway"
    where = (
        f"{target} (source={source_l})"
        if source_l
        else f"{target} (source could not be confirmed as a worker session)"
    )
    head = f"Refused: a Kanban worker (HERMES_KANBAN_TASK={task}) cannot send into a human chat {where}. "
    sub = subscribe_refused_chat(target, task) if source_l else None
    if sub:
        return (
            head
            + f"That injects a turn into the owner's conversation. This chat is now subscribed ({sub}) to YOUR card "
            f"{task} in notify mode, so it receives the standard done notice when you complete. Put the message in "
            f"your kanban_complete summary instead of sending it; to deliver exact text, add a line "
            f"`FINAL SEND for {_ref_of(target)}: <text>` and that text replaces the summary in the notice. "
            f"Do NOT create a relay card for this: a worker on it would be refused the same way. "
            f"If the work itself must run on {gw}, place a card there (hermes-hub create-task {gw} or kanban_create "
            f"with placement on that gateway); if that gateway's executor is down, kanban_block with blocker_id "
            f"for the outage (MacBook: hermes-desktop-gateway-unavailable)."
        )
    return (
        head
        + f"That injects a turn into the owner's conversation. Place a card on {gw} instead "
        f"(hermes-hub create-task {gw} or kanban_create with placement on that gateway). "
        f"If that gateway's executor is down, kanban_block with blocker_id for the outage "
        f"(MacBook: hermes-desktop-gateway-unavailable) — do not message the chat."
    )


_REF = re.compile(
    r"^(?:@session:)+(?:(?P<profile>[A-Za-z0-9_.-]+)(?:@(?P<gw>[A-Za-z0-9_.-]+))?/)?(?P<sid>[A-Za-z0-9_.-]+)$"
)


def parse_session_ref(target: Any) -> tuple[str, str, str] | None:
    """(profile, gateway or '', session id) from `@session:p@gw/id`, `@session:p/id` or `gw:id`; else None."""
    text = str(target or "").strip().strip("`\"'")
    m = _REF.match(text)
    if m:
        if m.group("profile") is None:
            return ("default", "", m.group("sid"))
        return (m.group("profile"), norm_name(m.group("gw") or ""), m.group("sid"))
    m = re.match(r"^(?P<gw>[A-Za-z0-9_.-]+):(?P<sid>[A-Za-z0-9_.-]+)$", text)
    if m:
        return ("default", norm_name(m.group("gw")), m.group("sid"))
    return None


def _ref_of(target: Any) -> str:
    parsed = parse_session_ref(target)
    if not parsed:
        return str(target)
    profile, gw, sid = parsed
    return f"@session:{profile}" + (f"@{gw}" if gw else "") + f"/{sid}"


def _this_gateway() -> str:
    try:
        from hermes_cli import kanban_origin

        return norm_name(kanban_origin.gateway_names()[0])
    except Exception:
        return ""


def _default_add_sub(**kw: Any) -> None:
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli import kanban_db_notify as kbn

    with kbc.connect_closing() as conn:
        # A forwarded request (enqueue) names a card owned by another gateway; never write an
        # orphan row for a task this board does not have.
        if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (kw["task_id"],)).fetchone() is None:
            raise LookupError(f"task {kw['task_id']} is not on this board")
        kbn.add_notify_sub(conn, **kw)


def _subscription_owner(profile: str, gw: str, sid: str, me: str) -> tuple[str, str] | None:
    """``(profile, gateway)`` a refused chat's subscription must route to, or None when unknown.

    An explicit other-gateway ref keeps its route. A chat in this gateway's ``profile`` state.db is local.
    A bare ref absent here resolves through the hermes-hub replica only when exactly one OTHER gateway holds
    ``profile/sid`` (not moved). Missing, unreadable, ambiguous or self-only replica rows return None, so no
    local ``tui`` row is ever written for a chat this gateway does not have. [daveey]
    """
    if gw and gw != me:
        return profile, gw
    home = _hermes_home()
    root = home.parent.parent if home.parent.name == "profiles" else home
    local = root if profile == "default" else root / "profiles" / profile
    if _query_source(local / "state.db", "SELECT id FROM sessions WHERE id = ?", (sid,)):
        return (profile, me) if me else None
    if gw:  # explicitly this gateway, but no such chat here
        return None
    path = replica_db()
    if not path.is_file():
        return None
    try:
        conn = _ro_connect(path)
        try:
            rows = conn.execute(
                "SELECT gw, key, data FROM replica WHERE coll = 'sessions' AND key GLOB ?", (f"*/{sid}",)
            ).fetchall()
        finally:
            conn.close()
        owners = set()
        for row_gw, key, raw in rows:
            data = json.loads(raw)
            if (data.get("profile") or str(key).split("/", 1)[0]) == profile and not data.get("moved_to"):
                owners.add(norm_name(row_gw))
    except Exception:
        return None
    if len(owners) != 1:
        return None
    owner = next(iter(owners))
    return (profile, owner) if owner and owner != me else None


def subscribe_refused_chat(target: Any, task: str, *, add_sub=None, this_gateway: str | None = None) -> str | None:
    """Subscribe the chat a worker was refused into to the worker's OWN card, notify mode. Idempotent
    (add_notify_sub keys on task+platform+chat). Same-gateway chat -> ``tui:<sid>``; chat on another gateway
    -> the cross-gateway row hub cards use, ``hub:<gw>/<profile>/<sid>``. Returns a short description, or
    None when the target is not a session ref or the card DB could not be written (never raises)."""
    parsed = parse_session_ref(target)
    if not parsed or not task:
        return None
    profile, gw, sid = parsed
    me = norm_name(this_gateway if this_gateway is not None else _this_gateway())
    # Source discovery (session_source) also finds a bare id on ANOTHER gateway; never turn that into a
    # source-local tui row nothing here can drain. Unknown/ambiguous ownership subscribes nothing.
    resolved = _subscription_owner(profile, gw, sid, me)
    if resolved is None:
        return None
    profile, gw = resolved
    add = add_sub or _default_add_sub
    try:
        if gw and gw != me:
            add(task_id=task, platform="hub", chat_id=f"{gw}/{profile}/{sid}", notifier_profile=profile,
                delivery_metadata={"reason": "send_refused"})
            return f"hub:{gw}/{profile}/{sid}"
        add(task_id=task, platform="tui", chat_id=sid, notifier_profile=profile,
            delivery_metadata={"reason": "send_refused"})
        return f"tui:{sid}"
    except Exception:
        return None


def enqueue(req: Any, base: Path | None = None) -> bool:
    """Queue a request forwarded by another Desktop's courier for this gateway's home courier."""
    base = base or root()
    if not isinstance(req, dict):
        return False
    if req.get("action") == "send":
        sender = req.get("sender")
        args = req.get("args")
        sender_task = sender.get("kanban_task") if isinstance(sender, dict) else ""
        target = args.get("target") if isinstance(args, dict) else None
        if worker_send_refusal(target, kanban_task=str(sender_task or "")):
            return False
    rid = safe_id(req.get("id"))
    if not rid or rid == HOME_COURIER_ID or req.get("action") not in ACTIONS:
        return False
    if any((base / sub / f"{rid}.json").exists() for sub in ("outbox", "claimed", "results")):
        return False
    try:
        ttl = min(float(req.get("ttl") or 600), 600.0)
    except (TypeError, ValueError):
        ttl = 600.0
    atomic_write(base / "outbox" / f"{rid}.json", {**req, "id": rid, "created_at": time.time(), "ttl": ttl})
    notify_outbox(base)
    return True


def request_status(req_id: Any, base: Path | None = None) -> dict:
    """pending | claimed | done (the result is popped exactly once) | unknown."""
    base = base or root()
    rid = safe_id(req_id)
    if not rid or rid == HOME_COURIER_ID:
        return {"state": "unknown"}
    result = base / "results" / f"{rid}.json"
    if result.exists():
        try:
            data = json.loads(result.read_text())
        except Exception:
            return {"state": "claimed"}  # mid-write; poll again
        for path in (result, base / "claimed" / f"{rid}.json"):
            try:
                path.unlink()
            except OSError:
                pass
        return {"state": "done", "result": data}
    claimed = base / "claimed" / f"{rid}.json"
    if claimed.exists():
        out: dict = {"state": "claimed"}
        try:
            req = json.loads(claimed.read_text())
            if req.get("cancelled"):
                out["cancelled"] = True
            if req.get("retry_busy") and req.get("created_at") is not None:
                # For the courier's busy retry: how old the request is on THIS gateway's clock (both ends).
                out["age"] = max(0.0, time.time() - float(req["created_at"]))
        except Exception:
            pass  # mid-write or gone: plain "claimed", the courier asks again
        return out
    if (base / "outbox" / f"{rid}.json").exists():
        return {"state": "pending"}
    return {"state": "unknown"}


def mark_cancelled(req_id: Any, base: Path | None = None) -> bool:
    """The sender of a CLAIMED request stopped waiting: flag it, so ``request_status`` says ``cancelled`` and the
    courier stops re-submitting a send the target keeps refusing. Stops nothing already submitted. False when the
    request is not claimed (unclaimed ones are withdrawn with ``cancel`` / ``take_back``) or cannot be rewritten."""
    base = base or root()
    rid = safe_id(req_id)
    if not rid or rid == HOME_COURIER_ID:
        return False
    claimed = base / "claimed" / f"{rid}.json"
    try:
        req = json.loads(claimed.read_text())
        if not isinstance(req, dict):
            return False
        atomic_write(claimed, {**req, "cancelled": True})
        return True
    except (OSError, ValueError):
        return False


def cancel(req_id: Any, base: Path | None = None) -> bool:
    """Withdraw a still-unclaimed request. False once any courier has claimed it, or when it could not be taken
    back (an OSError other than not-found, logged): then it may still be delivered, never a 500 for POST /cancel."""
    base = base or root()
    rid = safe_id(req_id)
    if not rid:
        return False
    try:
        return take_back(base / "outbox" / f"{rid}.json")
    except OSError as exc:
        log.warning("cancel %s: could not take the request back from the outbox: %s", rid, exc)
        return False


def take_back(path: Path) -> bool:
    """Take an unclaimed request back out of the outbox. True only when this call took it, so no courier did.

    A courier's claim is os.replace of the same file, and the take-back must use os.replace too: on APFS a
    concurrent unlink(outbox/x) can return success after the claim's rename already moved x (both "won" in
    about 1 of 5 races in a probe), whereas two renames of one name never both succeed. The taken copy gets a
    hidden, non-.json name, so no outbox listing sees it, and is deleted at once (``sweep`` drops a leftover)."""
    taken = path.with_name(f".{path.stem}.taken")
    try:
        os.replace(path, taken)
    except FileNotFoundError:
        return False
    finish_send(path.parent.parent, path.stem)
    taken.unlink(missing_ok=True)
    return True


# Hidden in-flight files: atomic_write's / a request writer's temp file and take_back's taken copy. A process
# that died between writing and renaming/deleting one leaves it behind; nothing reads them, so they only age out.
_HIDDEN_LEFTOVERS = (".tmp", ".taken")


def sweep(base: Path) -> None:
    """Delete protocol files (and hidden .tmp/.taken leftovers) older than STALE_SECONDS.

    A dir is skipped while its identity is unchanged (no entry added, removed or renamed in), it was
    settled when last swept, ``now`` is before the earliest expiry deadline of the files that sweep kept,
    and for at most SWEEP_RECHECK_SECONDS. Aging and in-place edits do not change the directory: the
    deadline ends the skip exactly when the oldest kept file expires, and the bounded recheck catches a
    file backdated in place. Moving an old file in changes the directory and forces a full pass."""
    now = time.time()
    cutoff = now - STALE_SECONDS
    for sub in ("claimed", "results", "outbox", "couriers"):
        d = base / sub
        key = _dir_key(d)  # BEFORE listing, as in _list_json
        if key is None:
            continue
        name = str(d)
        with _CACHE_LOCK:
            state = _SWEEP_STATE.get(name)
        if state is not None and state[0] == key and now < state[1] and 0 <= now - state[2] < SWEEP_RECHECK_SECONDS:
            continue
        deadline, complete = float("inf"), True
        leftovers = [p for p in d.glob(".*") if p.name.endswith(_HIDDEN_LEFTOVERS)]
        for path in [*d.glob("*.json"), *leftovers]:
            try:
                mtime = path.stat().st_mtime
                if mtime < cutoff:
                    if sub == "outbox" and path.suffix == ".json":
                        take_back(path)  # Never claimed: release its reservation without racing a claim.
                    else:
                        path.unlink()
                else:
                    deadline = min(deadline, mtime + STALE_SECONDS)
            except FileNotFoundError:
                pass  # claimed, popped or swept by someone else: no longer ours to age
            except OSError:
                complete = False  # unknown age: never skip on a partial view
        with _CACHE_LOCK:
            if complete and _settled(key, now):
                _SWEEP_STATE[name] = (key, deadline, now)
            else:
                _SWEEP_STATE.pop(name, None)


# ── loaded plugin version per Desktop ────────────────────────────────────────

def git_blob_sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def checkout_plugin_sha(path: Path | None = None) -> str:
    """Blob sha of the session-mentions Desktop plugin in THIS gateway's hermes-mods checkout
    (``<mods>/desktop-plugins/session-mentions/plugin.js`` beside this agent plugin), or ''."""
    path = path or Path(__file__).resolve().parents[2] / "desktop-plugins" / "session-mentions" / "plugin.js"
    try:
        return git_blob_sha(path.read_bytes())
    except OSError:
        return ""


def courier_versions(base: Path | None = None, expected: str | None = None, now: float | None = None) -> list[dict]:
    """One row per courier this gateway has seen: which session-mentions plugin.js its Desktop runs.

    status: ``stale`` = the Desktop runs code other than its own disk copy (a missed reload);
    ``behind`` = its disk copy differs from this gateway's checkout (that Mac has not pulled yet, or
    this gateway is behind it); ``ok``; ``unknown`` = the Desktop predates the stamp. ``live`` is
    whether it drained in the last COURIER_FRESH_SECONDS."""
    base = base or root()
    expected = checkout_plugin_sha() if expected is None else expected
    now = time.time() if now is None else now
    rows = []
    for path in sorted((base / "couriers").glob("*.json")) if (base / "couriers").is_dir() else ():
        try:
            rec = json.loads(path.read_text())
            age = now - path.stat().st_mtime
        except Exception:
            continue
        plugin = rec.get("plugin") if isinstance(rec.get("plugin"), dict) else {}
        loaded, disk = plugin.get("loaded") or "", plugin.get("disk") or ""
        if not loaded:
            status = "unknown"
        elif disk and loaded != disk:
            status = "stale"
        elif expected and (disk or loaded) != expected:
            status = "behind"
        else:
            status = "ok"
        rows.append({"device": rec.get("device") or path.stem, "live": age < COURIER_FRESH_SECONDS,
                     "age_s": round(age), "loaded": loaded, "disk": disk, "checkout": expected,
                     "loaded_at": plugin.get("loaded_at"), "status": status})
    return rows


def main(argv: list[str] | None = None) -> int:
    """``python3 relay_files.py couriers [--json]``: the loaded plugin version per Desktop.
    Exit 1 when a live courier is ``stale`` (its Desktop missed a reload)."""
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "couriers":
        print("usage: relay_files.py couriers [--json]", file=sys.stderr)
        return 2
    rows = courier_versions()
    if "--json" in args:
        print(json.dumps(rows, indent=2))
    else:
        print(f"{'device':<14} {'live':<5} {'age':>7}  {'loaded':<8} {'disk':<8} {'checkout':<8} status")
        for r in rows:
            print(f"{r['device']:<14} {'yes' if r['live'] else 'no':<5} {r['age_s']:>6}s  {r['loaded'][:8] or '-':<8} "
                  f"{r['disk'][:8] or '-':<8} {r['checkout'][:8] or '-':<8} {r['status']}")
    return 1 if any(r["live"] and r["status"] == "stale" for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
