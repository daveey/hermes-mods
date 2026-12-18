"""tailnet — run commands on the owner's reachable tailnet machines, with credentials only from the token broker.

Tools (gateway-side: they run in the gateway process, never inside an agent sandbox):

* ``tailnet_hosts()``                         the inventory (name, os, notes, reachability); no credentials
* ``tailnet_exec(host, command, reason)``     run a shell command on a host over ssh
* ``tailnet_copy(host, direction, ...)``      scp a file to/from a staging dir on the gateway

Credentials: every call is ``token-broker exec --scope <scope> -- python runner.py``. The broker puts the ssh key
in the *runner's* environment only; the runner writes it to a 0600 tmpfs file, runs ssh with a scrubbed
environment, deletes the file, and returns capped, scrubbed JSON. The key never enters the model context, the
agent sandbox, a log, or a tool result.

Gate (decided by the gateway-bound session identity, not by anything the model passes): the owner's own Slack DM
turn uses the auto-tier scope and runs now. Any other turn (channel thread, another user, cron, CLI) opens an
approval-tier broker request (grant=once) that DMs the owner host + command + requester; the command runs only
when the model calls the tool again with that request_id after the owner approved, and it runs the command
stored with the request, not new model text. Only the same Slack user + channel (or the owner's DM) can collect
it. This plugin never approves anything. The one
exception to the request is a profile's own ``auto_hosts`` opt-in: its local turns (no remote chat user) run on the auto
scope on those hosts, audited with ``approval: auto_hosts``. Setting ``tailnet.slack_owner_dm_only: true`` hides and
refuses all tailnet tools on Slack outside the owner's verified 1:1 DM.

Approval text (shown in full, never cut; refused if over the broker's 1000-char limit): gateway-bound requester,
host and a sha256 of the exact job first, then the model-written reason/command JSON-quoted so they can't fake a
field. Non-owner uploads are pinned to a read-only content-addressed copy whose hash the runner re-checks.

Config (profile config.yaml)::

    tailnet:
      enabled: true
      hosts_file: ~/.hermes/tailnet/hosts.yaml     # default: <hermes home>/tailnet/hosts.yaml
      broker: ~/.local/bin/token-broker
      auto_hosts: [mini]     # local CLI, Desktop and automation turns; never Slack
      slack_owner_dm_only: false  # when true, hide + refuse all tailnet tools on Slack outside owner's 1:1 DM

hosts.yaml::

    owners: [U0EXAMPLE1]                  # Slack user ids whose own DM turns are "owner" turns
    scope: user/tailnet-ssh-key            # auto tier (owner turns)
    approval_scope: user/tailnet-ssh-key-approval   # approval tier, grant=once (everyone else)
    hosts:
      mini: {addr: 192.0.2.10, user: me, os: macOS, notes: "..."}
      den: {addr: den.local, user: me, via: mini}   # reached by hopping through `mini`
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

TOOLSET = "tailnet"
HERE = Path(__file__).parent
RUNNER = HERE / "runner.py"
MAX_OUT = 8000            # chars of stdout / stderr returned per call
MAX_CMD = 4000
MAX_REASON = 1000         # token broker VendRequest.reason max_length; the approval DM shows it in full
MAX_COPY_BYTES = 25 * 1024 * 1024
EXEC_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
PENDING_TTL_S = 3600
HOST_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,40}$")
ADDR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,100}$")
USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,40}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,100}$")
REQ_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27}|req_[A-Za-z0-9_-]{6,60}|[A-Za-z0-9_-]{8,64}")
AUTO = "auto_hosts"       # audit value of `approval` for a turn local_auto let through
LOCAL_USER_RE = re.compile(r"^(?:uid|sid):[A-Za-z0-9_-]+$")  # the gateway's same-user local peer ids
KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)


# ---------------------------------------------------------------- config / inventory

def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home  # type: ignore
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def _config() -> dict:
    try:
        from hermes_cli.config import load_config  # type: ignore
        return load_config() or {}
    except Exception:
        return {}


def settings() -> dict:
    return _config().get("tailnet") or {}


def _read_yaml(path: Path) -> dict:
    if path.suffix == ".json":
        return json.loads(path.read_text())
    try:
        from utils import load_yaml_file_readonly  # type: ignore
        return dict(load_yaml_file_readonly(path) or {})
    except ImportError:
        pass
    try:
        import yaml  # type: ignore
        return yaml.safe_load(path.read_text()) or {}
    except ImportError:
        from ruamel.yaml import YAML  # type: ignore
        y = YAML(typ="safe")
        return dict(y.load(path.read_text()) or {})


def hosts_file() -> Path:
    s = settings()
    p = os.environ.get("TAILNET_HOSTS_FILE") or s.get("hosts_file")
    if p:
        return Path(os.path.expanduser(str(p)))
    return _home() / "tailnet" / "hosts.yaml"


class Inventory:
    def __init__(self, raw: dict):
        self.raw = raw or {}
        self.scope = str(self.raw.get("scope") or "user/tailnet-ssh-key")
        self.approval_scope = str(self.raw.get("approval_scope") or "user/tailnet-ssh-key-approval")
        o = self.raw.get("owners") or []
        if isinstance(o, str):
            o = [x for x in re.split(r"[,\s]+", o) if x]
        self.owners = frozenset(str(x).strip() for x in o if str(x).strip())
        self.hosts: dict = {}
        for name, h in (self.raw.get("hosts") or {}).items():
            n = str(name).strip().lower()
            if not (HOST_RE.match(n) and isinstance(h, dict)):
                continue
            addr, user = str(h.get("addr") or ""), str(h.get("user") or "")
            if not (ADDR_RE.match(addr) and USER_RE.match(user)):
                continue
            self.hosts[n] = {"addr": addr, "user": user, "os": str(h.get("os") or ""),
                             "notes": str(h.get("notes") or ""), "via": str(h.get("via") or "").lower() or None,
                             "exec": h.get("exec", True) is not False}
        for n, h in self.hosts.items():  # a hop must exist, be direct, and not loop
            v = h["via"]
            if v and (v not in self.hosts or self.hosts[v]["via"] or v == n):
                h["via"] = "!invalid"

    def get(self, name: str) -> Optional[dict]:
        h = self.hosts.get(str(name or "").strip().lower())
        return h if h and h["via"] != "!invalid" else None


def load_inventory() -> Inventory:
    return Inventory(_read_yaml(hosts_file()))


# ---------------------------------------------------------------- who is asking

def _session(name: str) -> str:
    try:
        from gateway.session_context import get_session_env  # type: ignore
        return get_session_env("HERMES_SESSION_" + name, "") or ""
    except Exception:
        return os.environ.get("HERMES_SESSION_" + name, "")


def _turn_authority() -> tuple[Any, bool, bool]:
    """Return (authority_or_None, engaged, shared_session) from gateway.session_context when bound."""
    try:
        import gateway.session_context as _sc  # type: ignore
    except Exception:
        return None, False, False
    ev = _sc._SESSION_TURN_EVENT.get()
    shared = bool(getattr(getattr(ev, "source", None), "shared_session", False)) if ev is not None else False
    if _sc._SENDER_AUTHORITY.get() is not None:
        return _sc.current_sender_authority(), True, shared
    if getattr(_sc.current_sender_authority, "__module__", "") != "gateway.session_context":
        return _sc.current_sender_authority(), True, shared
    if ev is not None and hasattr(ev, "sender_id") and not ev.sender_id():
        return _sc.current_sender_authority(), True, shared
    return None, False, shared


def requester(inv: Inventory, extra_owners: frozenset = frozenset()) -> dict:
    """Who this turn is, from gateway-bound identity. owner=True only for the owner's own 1:1 Slack DM."""
    owners = inv.owners | extra_owners
    auth, auth_engaged, shared_session = _turn_authority()
    platform = ((str(getattr(auth, "platform", "") or "")) if auth_engaged else "") or _session("PLATFORM")
    ctype = _session("CHAT_TYPE")
    chat, thread = _session("CHAT_ID"), _session("THREAD_ID")
    name = _session("USER_NAME")
    if auth_engaged:
        user = str(getattr(auth, "user_id", "") or "")
        verified_owner = (
            str(getattr(auth, "platform", "") or "").lower() == "slack"
            and getattr(auth, "role", "") == "owner"
            and bool(user)
            and user in owners
        )
    else:
        user = _session("ACTOR_ID") or _session("USER_ID")
        verified_owner = (
            platform.lower() == "slack"
            and ctype.lower() in ("dm", "im")
            and bool(user)
            and user in owners
        )
    is_owner = (
        verified_owner
        and chat.startswith("D")
        and not shared_session
        and (not ctype or ctype.lower() in ("dm", "im"))
    )
    return {"owner": bool(is_owner), "user": user or "", "channel": chat, "thread": thread, "name": name,
            "platform": platform, "via": "session", "bot_home": ""}


def _is_slack_session(req: Optional[dict] = None) -> bool:
    if req is not None and (req.get("platform") or "").strip().lower() == "slack":
        return True
    auth, auth_engaged, _ = _turn_authority()
    if auth_engaged and str(getattr(auth, "platform", "") or "").strip().lower() == "slack":
        return True
    return _session("PLATFORM").strip().lower() == "slack"


def _slack_owner_dm_refusal(req: dict) -> str:
    if settings().get("slack_owner_dm_only") and _is_slack_session(req) and not req.get("owner"):
        return _jerr("tailnet tools are restricted to the owner's 1:1 Slack DM on this profile", ran=False)
    return ""


def local_auto(req: dict, host: str) -> bool:
    """True when this profile's ``tailnet.auto_hosts`` lists the host (or ``*`` for all inventory hosts) and the turn
    has no remote chat user behind it: no identity at all (CLI), the gateway's local peer in a Desktop chat,
    or a local automation chat with no user or a local peer id. Slack turns never qualify, even with missing
    or local-looking identity. The host opt-in is read per profile."""
    if (req.get("platform") or "").strip().lower() == "slack":
        return False
    hosts = {str(h).strip().lower() for h in settings().get("auto_hosts") or []}
    user, chat = req.get("user") or "", req.get("channel") or ""
    local_peer = bool(LOCAL_USER_RE.fullmatch(user))
    return (host in hosts or "*" in hosts) and (
        (not user and not chat)
        or (local_peer and chat.startswith("local-"))
        or ((not user or local_peer) and chat.startswith(("cron-", "card-", "agent-"))))


def _kanban_card_id() -> str:
    for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_CONTROL_PLANE_CARD_ID"):
        v = (os.environ.get(k) or "").strip()
        if v:
            return _sanitize_line(v[:64])
    return ""


def _short_chat(chat: str) -> str:
    if chat.startswith("local-") and len(chat) > 16:
        return chat[:16]
    return chat


def who(req: dict) -> str:
    user = req.get("user") or ""
    chat = req.get("channel") or ""
    platform = (req.get("platform") or "").strip().lower()
    is_local = bool(LOCAL_USER_RE.match(user) and chat.startswith("local-")) or (platform and platform != "slack")
    if user and not is_local:
        # the id is the gateway-bound identity; the display name is self-set, so it is quoted and comes second
        name = f" (name {_q(req['name'][:40])})" if req.get("name") else ""
        return f"slack:{user}{name} in {chat or '?'}"
    card = _kanban_card_id()
    short = _short_chat(chat)
    if card:
        return f"kanban card {card} ({short})" if short else f"kanban card {card}"
    if user and chat.startswith("local-"):
        return f"local session {short} ({user})"
    if platform and platform != "slack":
        detail = f"{user} in {short}" if (user and short) else (user or short)
        return f"{platform} ({detail})" if detail else platform
    return "local (cron/cli/other)"


# ---------------------------------------------------------------- scrubbing, audit, thread line

def scrub(text: str) -> str:
    """Remove private-key material (and any literal secret in the env of this process) from text."""
    text = KEY_BLOCK.sub("[redacted key]", text or "")
    for k in ("TAILNET_SSH_KEY",):
        v = os.environ.get(k)
        if v and len(v) > 20:
            text = text.replace(v, "[redacted]")
    return text


def cap(text: str, n: int = MAX_OUT) -> tuple:
    text = scrub(text)
    return (text[:n], True) if len(text) > n else (text, False)


def audit_path() -> Path:
    return _home() / "tailnet" / "audit.jsonl"


def audit(rec: dict) -> None:
    rec = dict(rec, ts=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    for k in ("command", "reason"):
        if k in rec:
            rec[k] = scrub(str(rec[k]))[:600]
    try:
        p = audit_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError as exc:
        logger.warning("tailnet audit write failed: %s", exc)


def _bot_token(req: dict) -> str:
    for home in (req.get("bot_home"), str(_home())):
        if not home:
            continue
        try:
            for line in (Path(home) / ".env").read_text().splitlines():
                if line.startswith("SLACK_BOT_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("'\"")
        except OSError:
            continue
    return ""


def mrkdwn_escape(text: str) -> str:
    """Slack treats only & < > as markup: escaped, agent text can't @channel, mention or hide a link."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_post(req: dict, text: str) -> None:
    tok = _bot_token(req)
    if not (tok and req.get("channel")):
        return
    params = {"channel": req["channel"], "text": text[:500]}
    if req.get("thread"):
        params["thread_ts"] = req["thread"]
    r = urllib.request.Request("https://slack.com/api/chat.postMessage", data=urllib.parse.urlencode(params).encode(),
                               headers={"Authorization": "Bearer " + tok})
    urllib.request.urlopen(r, timeout=15).read()


POST: Callable[[dict, str], None] = slack_post


def thread_line(req: dict, text: str) -> None:
    try:
        POST(req, mrkdwn_escape(text))
    except Exception as exc:  # the audit jsonl is the record; the thread line is a courtesy
        logger.info("tailnet thread audit not posted: %s", exc)


# ---------------------------------------------------------------- broker

def broker_bin() -> str:
    b = settings().get("broker")
    if b:
        return os.path.expanduser(str(b))
    return shutil.which("token-broker") or os.path.expanduser("~/.local/bin/token-broker")


def _q(text: str) -> str:
    """JSON-quote agent-written text: newlines, quotes and non-ASCII (bidi overrides etc.) come out escaped,
    so it can't fake another field of the approval text."""
    return json.dumps(str(text), ensure_ascii=True)


def _sanitize_line(text: str) -> str:
    """Make model-written text safe for a single labeled line in the approval DM: escape newlines, tabs,
    ASCII control chars, and Unicode control/format/bidi/separator chars so it cannot spoof another line,
    while keeping normal quotes readable without JSON backslash noise."""
    out = []
    for ch in str(text):
        if ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        else:
            cp = ord(ch)
            cat = unicodedata.category(ch)
            if cp < 0x20 or cp == 0x7F or cat.startswith("C") or cat in ("Zl", "Zp"):
                out.append(f"\\u{cp:04x}" if cp <= 0xFFFF else f"\\U{cp:08x}")
            else:
                out.append(ch)
    return "".join(out)


def fingerprint(payload: dict) -> str:
    """sha256 prefix of the exact job that will run (target, mode, command / paths / content hash)."""
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def _reason(kind: str, host: str, what: str, req: dict, why: str, fp: str, extra: str = "") -> str:
    """Human-readable multi-line approval/vend text for Slack. Gateway-bound lines (action/host, From, Ref)
    are separate from model-written lines (Why, Cmd), and model text has all newlines/control/bidi chars
    escaped so it cannot forge another labeled line. Callers must check MAX_REASON; never silently cut."""
    verb = "Run" if kind == "exec" else "Copy" if kind == "copy" else f"Tailnet {kind}"
    lines = [
        f"{verb} on {host} (tailnet {kind})",
        f"From: {who(req)}",
        f"Why: {_sanitize_line(why)}",
        f"Cmd: {_sanitize_line(what)}",
    ]
    if extra:
        lines.append(f"File: {extra}")
    lines.append(f"Ref: sha256 {fp}")
    return "\n".join(lines)


def run_via_broker(scope: str, reason: str, job: dict, *, request_id: str = "", timeout: int) -> dict:
    """token-broker exec --scope S -- runner. The job (no credentials) goes in on stdin; JSON comes back."""
    argv = [broker_bin(), "exec", "--scope", scope, "--reason", reason]
    if request_id:
        argv += ["--request-id", request_id]
    argv += ["--", sys.executable, str(RUNNER)]
    env = {k: v for k, v in os.environ.items() if k != "TAILNET_SSH_KEY"}
    try:
        p = subprocess.run(argv, input=json.dumps(job), capture_output=True, text=True, timeout=timeout + 45, env=env)
    except subprocess.TimeoutExpired:
        return {"ran": False, "error": "broker/ssh call timed out"}
    except OSError as exc:
        return {"ran": False, "error": f"cannot start token-broker: {exc}"}
    lines = [ln for ln in (p.stdout or "").strip().splitlines() if ln.strip().startswith("{")]
    if lines:
        try:
            out = json.loads(lines[-1])
            if isinstance(out, dict) and "rc" in out:
                out.setdefault("ran", True)
                return out
        except ValueError:
            pass
    return {"ran": False, "error": "no result from runner (broker refused or not approved yet)",
            "detail": scrub((p.stderr or p.stdout or "")[-400:]), "broker_rc": p.returncode}


def open_request(scope: str, reason: str) -> dict:
    """Non-blocking approval request. Returns {request_id} or {error}. Never approves."""
    try:
        p = subprocess.run([broker_bin(), "request", "--scope", scope, "--reason", reason],
                           capture_output=True, text=True, timeout=60, env={k: v for k, v in os.environ.items()
                                                                           if k != "TAILNET_SSH_KEY"})
    except (subprocess.TimeoutExpired, OSError) as exc:
        return {"error": f"cannot open approval request: {exc}"}
    text = (p.stdout or "") + "\n" + (p.stderr or "")
    rid = ""
    for src in (p.stdout or "", p.stderr or ""):
        try:
            j = json.loads(src)
            rid = str(j.get("request_id") or j.get("id") or "")
        except ValueError:
            m = re.search(r"request[_ ]id\W+([A-Za-z0-9_-]{6,64})", src, re.I)
            rid = m.group(1) if m else ""
        if rid:
            break
    if p.returncode != 0 or not rid:
        return {"error": "approval request failed: " + scrub(text)[-300:]}
    return {"request_id": rid}


# ---------------------------------------------------------------- pending approvals

def _pending_path() -> Path:
    return _home() / "tailnet" / "pending.json"


def _pending_load() -> dict:
    try:
        d = json.loads(_pending_path().read_text())
    except (OSError, ValueError):
        d = {}
    now = time.time()
    return {k: v for k, v in d.items() if isinstance(v, dict) and now - v.get("at", 0) < PENDING_TTL_S}


def _pending_save(d: dict) -> None:
    p = _pending_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".pending.{uuid.uuid4().hex}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(d))
    os.replace(tmp, p)


def _same_requester(stored: dict, req: dict) -> bool:
    """An approved request's output goes back only to the turn that asked for it (same Slack user + channel), or
    to the owner's own DM. Anyone else who learns the request_id (it is posted in the requester's thread) gets
    nothing."""
    if req.get("owner"):
        return True
    ident = stored.get("ident") or {}
    # (cron/CLI turns have no Slack identity: they match only each other, and no Slack turn has an empty one)
    return "ident" in stored and all((ident.get(k) or "") == (req.get(k) or "") for k in ("user", "channel", "platform"))


# ---------------------------------------------------------------- tools

def _jerr(msg: str, **kw: Any) -> str:
    return json.dumps({"ok": False, "error": msg, **kw})


def staging_dir() -> Path:
    d = _home() / "tailnet" / "files"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _job_base(inv: Inventory, host: str, timeout: int) -> dict:
    h = inv.get(host) or {}
    job: dict = {"target": {"addr": h["addr"], "user": h["user"]}, "timeout": timeout, "cap": MAX_OUT,
           "known_hosts": str(_home() / "tailnet" / "known_hosts")}
    if h["via"]:
        v = inv.hosts[h["via"]]
        job["via"] = {"addr": v["addr"], "user": v["user"]}
    return job


def _finish(kind: str, host: str, what: str, req: dict, why: str, scope: str, res: dict, approval: str = "") -> str:
    rc = res.get("rc")
    out, t1 = cap(str(res.get("stdout") or ""))
    err, t2 = cap(str(res.get("stderr") or ""))
    rec = {"kind": kind, "host": host, "command": what, "requester": who(req), "owner_turn": req["owner"],
           "scope": scope, "rc": rc, "ran": bool(res.get("ran")), "reason": why, "approval": approval or None}
    if not res.get("ran"):
        rec["error"] = scrub(str(res.get("error") or ""))[:300]
    audit(rec)
    status = "rc=%s" % rc if res.get("ran") else "did not run"
    thread_line(req, f"tailnet {kind} on {host}: `{what[:160]}` -> {status} "
                     f"({'owner DM' if req['owner'] else approval if approval == AUTO else 'approved'}; scope {scope})")
    if not res.get("ran"):
        return json.dumps({"ok": False, "ran": False, "error": res.get("error"), "detail": res.get("detail")})
    return json.dumps({"ok": rc == 0, "ran": True, "host": host, "rc": rc, "stdout": out, "stderr": err,
                       "truncated": t1 or t2, "seconds": res.get("seconds")})


def _gate(inv: Inventory, req: dict, kind: str, host: str, what: str, why: str, payload: dict,
          args: dict, timeout: int, extra: str = "", prepare: Optional[Callable[[dict], dict]] = None) -> str:
    """Owner DM turn, or a local turn on an auto_hosts host -> run now on the auto scope. Otherwise open (or
    collect) a per-command approval.

    ``prepare`` (non-owner new requests only) may pin request-specific state into the payload, e.g. a
    content-addressed copy of a file to upload, before it is fingerprinted and shown to the owner."""
    rid = str(args.get("request_id") or "").strip()
    if prepare and not rid and not req["owner"]:
        try:
            payload = prepare(payload)
        except Exception as exc:
            return _jerr(f"cannot stage the request: {type(exc).__name__}", ran=False)
    auto = not rid and not req["owner"] and local_auto(req, host)
    if (req["owner"] or auto) and not rid:
        fp = fingerprint(payload)
        res = run_via_broker(inv.scope, _reason(kind, host, what, req, why, fp, extra)[:MAX_REASON], payload,
                             timeout=timeout)
        return _finish(kind, host, what, req, why, inv.scope, res, approval=AUTO if auto else "")
    pending = _pending_load()
    if rid:
        p = pending.get(rid)
        if not p:
            return _jerr("unknown or expired request_id; make a new request")
        if not _same_requester(p, req):
            audit({"kind": p.get("kind"), "host": p.get("host"), "command": p.get("what"), "requester": who(req),
                   "owner_turn": req["owner"], "ran": False, "approval": rid,
                   "error": f"collect refused: request belongs to {p.get('requester')}"})
            return _jerr("this request_id belongs to another requester or conversation; nothing ran. Only the "
                         "turn that asked for it can collect it.", ran=False)
        if p.get("fp") != fingerprint(p.get("payload") or {}) or not re.search(
                rf"\bsha256 {re.escape(str(p.get('fp') or ''))}\b", p.get("reason", "")):
            audit({"kind": p.get("kind"), "host": p.get("host"), "command": p.get("what"), "requester": who(req),
                   "owner_turn": req["owner"], "ran": False, "approval": rid,
                   "error": "stored request does not match what was approved"})
            pending.pop(rid, None)
            _pending_save(pending)
            return _jerr("stored request no longer matches what the owner was shown; nothing ran. Make a new request.",
                         ran=False)
        # run exactly what was requested, for the requester that asked for it
        res = run_via_broker(inv.approval_scope, p["reason"], p["payload"], request_id=rid, timeout=p["timeout"])
        if res.get("ran") or res.get("blocked"):
            pending.pop(rid, None)
            _pending_save(pending)
        else:
            audit({"kind": kind, "host": p["host"], "command": p["what"], "requester": p["requester"],
                   "owner_turn": False, "scope": inv.approval_scope, "ran": False, "approval": rid,
                   "error": "not approved yet or denied"})
            return json.dumps({"ok": False, "ran": False, "status": "waiting_for_approval", "request_id": rid,
                               "message": "Not approved yet (or denied). Nothing was run. Tell the requester it is "
                                          "waiting on the owner, and do not retry in a loop.",
                               "detail": res.get("detail")})
        return _finish(p["kind"], p["host"], p["what"], dict(req, owner=False), p["why"], inv.approval_scope, res,
                       approval=rid)
    fp = fingerprint(payload)
    reason = _reason(kind, host, what, req, why, fp, extra)
    if len(reason) > MAX_REASON:
        return _jerr(f"command too long to show the owner in full ({len(reason)} chars of approval text, max "
                     f"{MAX_REASON}); nothing was requested. Shorten it (e.g. put a script on the host with "
                     f"tailnet_copy first, then run that).", ran=False)
    r = open_request(inv.approval_scope, reason)
    if r.get("error"):
        audit({"kind": kind, "host": host, "command": what, "requester": who(req), "owner_turn": False,
               "ran": False, "error": r["error"]})
        return _jerr(r["error"], ran=False)
    rid = r["request_id"]
    pending[rid] = {"kind": kind, "host": host, "what": what, "why": why, "payload": payload, "timeout": timeout,
                    "reason": reason, "fp": fp, "requester": who(req), "at": time.time(),
                    "ident": {"user": req.get("user") or "", "channel": req.get("channel") or "",
                              "platform": req.get("platform") or ""}}
    _pending_save(pending)
    audit({"kind": kind, "host": host, "command": what, "requester": who(req), "owner_turn": False,
           "scope": inv.approval_scope, "ran": False, "approval": rid, "status": "approval requested"})
    thread_line(req, f"tailnet {kind} on {host}: `{what[:160]}` needs the owner's approval (request {rid}); "
                     f"nothing has run.")
    result = {"ok": False, "ran": False, "status": "approval_requested", "request_id": rid,
              "message": "The owner got a Slack DM with the host, command and requester. Nothing has run. "
                         "Tell the requester it is waiting for approval; after the owner approves, call "
                         "this tool again with this request_id (and nothing else changed)."}
    # An identity-free turn on an auto host already returned above. Diagnose the
    # missing opt-in here, without changing the approval request or its scope.
    if not req.get("user") and not req.get("channel"):
        home = _home()
        result["hint"] = f"add host to tailnet.auto_hosts in {home / 'config.yaml'}"
        logger.warning("tailnet local approval request: HERMES_HOME=%s host=%s; hint: %s",
                       home, host, result["hint"])
    return json.dumps(result)


def _gc_pinned(d: Path) -> None:
    """Drop pinned upload copies no pending request can still use (older than the request TTL)."""
    cutoff = time.time() - PENDING_TTL_S - 60
    for f in d.iterdir():
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def _common(args: dict) -> tuple:
    try:
        inv = load_inventory()
    except Exception as exc:
        return None, None, "", _jerr(f"tailnet inventory unavailable: {type(exc).__name__}")
    req = requester(inv)
    refusal = _slack_owner_dm_refusal(req)
    if refusal:
        return None, None, "", refusal
    host = str(args.get("host") or "").strip().lower()
    entry = inv.get(host)
    if not entry:
        return None, None, host, _jerr(f"unknown host {host!r}; known: {', '.join(sorted(inv.hosts)) or 'none'}")
    if not entry["exec"]:
        return None, None, host, _jerr(
            f"host {host!r} is discovery-only (exec: false); do not use tailnet_exec/tailnet_copy on it — "
            f"use your host's dedicated SSH slot key or Aurora CP API instead.",
            ran=False,
        )
    return inv, req, host, ""


def tool_hosts(args: dict, **_: Any) -> str:
    try:
        inv = load_inventory()
    except Exception as exc:
        return _jerr(f"tailnet inventory unavailable: {type(exc).__name__}")
    refusal = _slack_owner_dm_refusal(requester(inv))
    if refusal:
        return refusal
    rows = [{"host": n, "os": h["os"], "via": h["via"], "exec": h["exec"], "notes": h["notes"]}
            for n, h in sorted(inv.hosts.items()) if h["via"] != "!invalid"]
    return json.dumps({"ok": True, "hosts": rows})


def _timeout(args: dict) -> int:
    try:
        return max(5, min(int(args.get("timeout") or EXEC_TIMEOUT_S), MAX_TIMEOUT_S))
    except (TypeError, ValueError):
        return EXEC_TIMEOUT_S


def tool_exec(args: dict, **_: Any) -> str:
    inv, req, host, err = _common(args)
    if err:
        return err
    rid = str(args.get("request_id") or "").strip()
    command = str(args.get("command") or "")
    why = str(args.get("reason") or "").strip()
    if not rid:
        if not command.strip() or len(command) > MAX_CMD or "\x00" in command:
            return _jerr(f"command is required (at most {MAX_CMD} chars)")
        if len(why) < 5:
            return _jerr("reason is required (at least 5 characters): why this is being run")
    timeout = _timeout(args)
    payload = dict(_job_base(inv, host, timeout), mode="exec", command=command)
    sid = _session("ID")
    if sid:  # runner.py sends it as LC_HERMES_AGENT, attributing the remote command to this agent session
        payload["agent_session"] = sid
    return _gate(inv, req, "exec", host, command, why, payload, args, timeout)


def tool_copy(args: dict, **_: Any) -> str:
    inv, req, host, err = _common(args)
    if err:
        return err
    rid = str(args.get("request_id") or "").strip()
    direction = str(args.get("direction") or "").strip().lower()
    remote = str(args.get("remote_path") or "")
    name = str(args.get("local_name") or "")
    why = str(args.get("reason") or "").strip()
    content = args.get("content")
    if not rid:
        if direction not in ("put", "get"):
            return _jerr("direction must be put or get")
        if not remote or len(remote) > 500 or "\x00" in remote or "\n" in remote:
            return _jerr("remote_path is required (one line)")
        if not NAME_RE.match(name) or name in (".", ".."):
            return _jerr("local_name must be a plain file name in the gateway staging dir (no slashes)")
        if len(why) < 5:
            return _jerr("reason is required (at least 5 characters)")
    local = staging_dir() / (name or "unnamed")
    data = None
    if not rid and direction == "put":
        if content is not None:
            data = str(content).encode()
            if len(data) > 1024 * 1024:
                return _jerr("content over 1 MB; stage large files on the gateway host instead")
            # Only the owner's own turn writes the shared staging file. A non-owner's content goes only into its
            # pinned per-request copy: otherwise a stranger could replace staging/<name> and a later owner-DM
            # put of that name (auto, no approval DM) would ship the stranger's bytes.
            if req["owner"]:
                local.write_bytes(data)
        if data is None:
            if not local.is_file():
                return _jerr("put needs content, or a file already in the staging dir named local_name")
            if local.stat().st_size > MAX_COPY_BYTES:
                return _jerr("file over 25 MB")
    timeout = _timeout(args)
    payload: dict = dict(_job_base(inv, host, timeout), mode=direction, remote=remote, local=str(local),
                         max_bytes=MAX_COPY_BYTES)
    what = f"{direction} {remote} {'<-' if direction == 'put' else '->'} staging/{name}"
    extra, prepare = "", None
    if not rid and direction == "put":
        if data is None:
            data = local.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        payload["sha256"] = digest  # the runner refuses to upload anything else
        extra = f"content sha256 {digest[:16]} size {len(data)} bytes"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        extra += f" content {_q(text)}" if text is not None and len(_q(text)) <= 400 else " (content not shown)"

        def prepare(pl: dict, _data=data, _digest=digest) -> dict:
            # per-request, content-addressed, read-only copy: a later call reusing local_name can't swap it
            d = staging_dir() / ".pending"
            d.mkdir(mode=0o700, exist_ok=True)
            _gc_pinned(d)
            pinned = d / _digest
            if pinned.exists():
                os.utime(pinned)  # reused by a new request: keep it past that request's TTL
            else:
                tmp = d / f".{_digest}.{uuid.uuid4().hex}"
                tmp.write_bytes(_data)
                tmp.chmod(0o400)
                tmp.replace(pinned)
            if hashlib.sha256(pinned.read_bytes()).hexdigest() != _digest:
                raise ValueError("pinned copy does not match")
            return dict(pl, local=str(pinned))
    return _gate(inv, req, "copy", host, what, why, payload, args, timeout, extra=extra, prepare=prepare)


SCHEMAS = {
    "tailnet_hosts": ("List the owner's machines reachable over the tailnet (name, OS, notes). Use before "
                      "tailnet_exec. Lists names only; no credentials.", {}, [], tool_hosts),
    "tailnet_exec": ("Run a shell command on one of the owner's tailnet machines over ssh. Credentials come from the "
                     "token broker per call and never reach you. In the owner's own Slack DM it runs now. For anyone "
                     "else, or any other context (unless this profile lists the host in auto_hosts), it opens an approval request that DMs the owner the host, command "
                     "and requester and returns a request_id; nothing runs until the owner approves, then call again "
                     "with request_id. Use this instead of refusing or handing someone a command to paste.",
                     {"host": {"type": "string"}, "command": {"type": "string"},
                      "reason": {"type": "string", "description": "why this is being run (shown to the owner)"},
                      "timeout": {"type": "integer", "description": "seconds, default 120, max 600"},
                      "request_id": {"type": "string", "description": "approved request to collect; omit otherwise"}},
                     ["host"], tool_exec),
    "tailnet_copy": ("Copy a file to (put) or from (get) a tailnet machine. Local side is the gateway's staging "
                     "dir (local_name, a plain file name; or content= for a small text put). Same gate as "
                     "tailnet_exec.",
                     {"host": {"type": "string"}, "direction": {"type": "string", "enum": ["put", "get"]},
                      "remote_path": {"type": "string"}, "local_name": {"type": "string"},
                      "content": {"type": "string", "description": "put only: small text to write first"},
                      "reason": {"type": "string"}, "timeout": {"type": "integer"},
                      "request_id": {"type": "string"}}, ["host"], tool_copy),
}


def enabled() -> bool:
    return bool(settings().get("enabled", True))


# ---------------------------------------------------------------- terminal guard

SHELL_TOOLS = {"terminal"}


def _terminal_guard():
    import importlib.util
    spec = importlib.util.spec_from_file_location("tailnet_terminal_guard", HERE / "terminal_guard.py")
    if spec is None or spec.loader is None:
        raise ImportError("missing terminal_guard.py")
    mod = importlib.util.module_from_spec(spec)
    import threading as _hermes_threading
    with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
        mod._hermes_loading = True
        _prev_mod = sys.modules.get(spec.name)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            if _prev_mod is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = _prev_mod
            raise
        finally:
            mod.__dict__.pop('_hermes_loading', None)
    return mod


def _terminal_refusal(tool_name: str, args: Any) -> Optional[str]:
    args = args if isinstance(args, dict) else {}
    if tool_name in SHELL_TOOLS:
        command = str(args.get("command") or "")
        if not re.search(r"ssh|scp|sftp|rsync", command):
            return None
        try:
            return _terminal_guard().check_command(command)
        except Exception as exc:  # the policy file may exist: never let a broken guard wave a command through
            logger.warning("tailnet terminal guard failed: %s", exc, exc_info=True)
            policy = Path.home() / ".hermes" / "tailnet" / "workload-policy.json"
            if not (policy.exists() or policy.is_symlink()):
                return None
            return "tailnet workload policy: terminal guard unavailable; use tailnet_exec/tailnet_copy instead"
    if tool_name in {"tool_call", "mcp__tool_call"}:
        for call in args.get("calls") or []:
            if isinstance(call, dict):
                msg = _terminal_refusal(str(call.get("name") or ""), call.get("arguments"))
                if msg:
                    return msg
    return None


def pre_tool_call(tool_name: str = "", args: Any = None, **_: Any) -> Optional[dict]:
    """Apply the machine-wide workload policy to ssh/scp/sftp/rsync run through the terminal tool: the same
    protected machines the tailnet runner guards, reached by another path."""
    msg = _terminal_refusal(tool_name, args)
    if not msg:
        return None
    logger.info("tailnet workload policy blocked %s", tool_name)
    return {"action": "block", "message": msg}


def _expire_tool_defs_verdict() -> None:
    """Prevent tools.schemas._tool_defs_cache from memoizing per-turn owner-DM visibility across turns."""
    try:
        from tools import registry as _treg  # type: ignore
        note = getattr(_treg, "_note_verdict_expiry", None)
        if callable(note):
            note(0.0)
    except Exception:
        pass


def _tool_available() -> bool:
    if not hosts_file().is_file():
        return False
    if settings().get("slack_owner_dm_only"):
        _expire_tool_defs_verdict()
        if _is_slack_session():
            try:
                inv = load_inventory()
            except Exception:
                return False
            return bool(requester(inv).get("owner"))
    return True


def _wrap_no_cache_check(fn: Callable) -> Callable:
    try:
        from tools.registry import no_cache_check_fn  # type: ignore
        return no_cache_check_fn(fn)
    except Exception:
        return fn


def register(ctx) -> None:
    # The workload policy is machine-wide: guard the terminal path even where the tailnet tools are off.
    if hasattr(ctx, "register_hook"):
        ctx.register_hook("pre_tool_call", pre_tool_call)
    if not enabled():
        return
    check_fn = _wrap_no_cache_check(_tool_available)
    for name, (desc, props, required, fn) in SCHEMAS.items():
        def handler(args, _fn=fn, **kw):
            try:
                return _fn(dict(args or {}), **kw)
            except Exception as exc:
                logger.warning("tailnet tool failed: %s", exc, exc_info=True)
                return _jerr(f"{type(exc).__name__}: {scrub(str(exc))[:200]}")
        schema = {"name": name, "description": desc,
                  "parameters": {"type": "object", "properties": props, "required": required}}
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handler, description=desc,
                          check_fn=check_fn)
