"""slack-workspace — give a Hermes Slack bot workspace awareness and safe use of its scopes.

* Observes every Events API payload the bot receives (Socket Mode middleware) into the profile's
  namespaced workspace store, including messages it was not @-mentioned in.
* ``pre_llm_call``: on a Slack turn in a channel, injects what was said in that channel since this
  session last looked (the adapter already supplies the current thread).
* Tools (toolset ``slack_workspace``): ``slack_recent``, ``slack_join``, ``slack_api``,
  ``slack_request``. Methods are tiered read / act / admin across three Slack audiences:
  1. Verified 1:1 owner/admin DM (``trusted=True``): full read/act/admin access.
  2. Verified internal workspace member in a non-externally-shared channel (``trusted=False``,
     ``external=False``): reads of other private conversations refused; acts outside the current
     conversation and admin methods go to admins as one approval DM.
  3. External Slack Connect / guest / unverified turn (``external=True``, fail-closed): restricted
     strictly to an explicit same-channel read/reply/react allowlist; ``slack_join``,
     ``slack_request``, cross-channel reads, workspace metadata reads, and approval escalations are
     refused immediately.

Outside the Slack gateway process (Desktop/CLI/cron chats of a Slack bot profile) there is no adapter: the tools
then use the profile's own ``SLACK_BOT_TOKEN`` (env, else ``<HERMES_HOME>/.env``) and the operator is trusted.

Admins = ``platforms.slack.extra.{allow_owner_from,allow_admin_from,group_allow_admin_from}`` plus
``admins`` in ``policy.json``. Turns from non-Slack surfaces (desktop, CLI, cron) are trusted.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

if __package__:
    from . import awareness, core
else:  # imported outside a package (e.g. pytest collecting this dir)
    import importlib.util as _ilu
    import sys as _sys

    def _sib(name, file):
        mod = _sys.modules.get(name)
        if mod is None or getattr(mod, "_hermes_loading", False):
            import threading as _hermes_threading
            with _sys.__dict__.setdefault("_hermes_mods_load_lock", _hermes_threading.RLock()):
                mod = _sys.modules.get(name)
                if mod is None or getattr(mod, "_hermes_loading", False):
                    spec = _ilu.spec_from_file_location(name, Path(__file__).with_name(file))
                    mod = _ilu.module_from_spec(spec)  # type: ignore[arg-type]
                    mod._hermes_loading = True
                    _prev_mod = _sys.modules.get(name)
                    _sys.modules[name] = mod
                    try:
                        spec.loader.exec_module(mod)  # type: ignore[union-attr]
                    except BaseException:
                        if _prev_mod is None:
                            _sys.modules.pop(name, None)
                        else:
                            _sys.modules[name] = _prev_mod
                        raise
                    finally:
                        mod.__dict__.pop("_hermes_loading", None)
        return mod
    core = _sib("slack_workspace_core", "core.py")
    awareness = _sib("slack_workspace_awareness", "awareness.py")

logger = logging.getLogger(__name__)

TOOLSET = "slack_workspace"
MAX_RESULT_CHARS = 14000
CONTEXT_MAX_CHARS = 6000
CONTEXT_FIRST_LOOKBACK_S = 3 * 86400

EXTERNAL_CHANNEL_METHODS = frozenset({
    "conversations.history",
    "conversations.replies",
    "conversations.info",
    "pins.list",
    "bookmarks.list",
    "chat.getPermalink",
    "chat.postMessage",
    "chat.update",
    "reactions.add",
    "reactions.remove",
})


CACHE_SCHEMA_VERSION = 2


def _ext_shared_flag(c: dict) -> bool:
    return bool(
        c.get("is_ext_shared")
        or c.get("is_org_shared")
        or c.get("is_pending_ext_shared")
    )


def _session(name: str) -> str:
    try:
        from gateway.session_context import get_session_env
        return get_session_env("HERMES_SESSION_" + name, "") or ""
    except Exception:
        return ""


def _turn_authority() -> tuple[Any, bool, bool]:
    """Resolve bound gateway sender authority and shared_session flag.

    When gateway sender authority is bound (or explicitly patched), it is authoritative:
    mixed-sender downgrades clear ``authority.user_id`` to ``""`` and MUST NEVER fall back
    to the session route ``HERMES_SESSION_USER_ID``.
    """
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


class State:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._store = None
        self._store_lock = threading.RLock()
        self.adapter: Any = None
        self.native: Any = None
        self._chan_list: tuple[float, list] = (0.0, [])
        self._lock = threading.Lock()

    @property
    def store(self):
        # Registration and availability checks must not select a database. A
        # disabled/unreachable Aurora store fails closed on the first use, and
        # failed construction stays retryable rather than caching a fallback.
        with self._store_lock:
            if self._store is None:
                self._store = core.Store(self.root)
            return self._store

    # ---- identity / auth ---------------------------------------------------------------------
    def token(self, team: str = "") -> str:
        a = self.adapter
        if a is None:
            tok = self.standalone_token()
            if tok:
                return tok
            raise RuntimeError("Slack is not connected in this profile yet")
        clients = getattr(a, "_team_clients", None) or {}
        client = clients.get(team) if team else None
        if client is None and clients:
            client = next(iter(clients.values()))
        if client is None and self.native is not None:
            client = getattr(self.native, "client", None)
        tok = getattr(client, "token", None)
        if not tok:
            raise RuntimeError("no Slack bot token available on the adapter")
        return tok

    def standalone_token(self) -> str:
        """Bot token for processes without the Slack adapter (Desktop/CLI/cron chats of a Slack bot profile):
        this profile's own ``SLACK_BOT_TOKEN`` (env, else ``<HERMES_HOME>/.env``). Empty if none."""
        import os
        tok = (os.environ.get("SLACK_BOT_TOKEN") or "").strip()
        if not tok:
            tok = core.read_env_value(self.root.parent / ".env", "SLACK_BOT_TOKEN")
        return tok if tok.startswith("xoxb-") else ""

    def available(self) -> bool:
        return self.adapter is not None or bool(self.standalone_token())

    def api(self, method: str, params: Optional[dict] = None) -> dict:
        return core.call(self.token(_session("SCOPE_ID")), method, params)

    def download(self, url: str, max_bytes: int) -> tuple[bytes, str]:
        return core.download(self.token(_session("SCOPE_ID")), url, max_bytes)

    def bot_user_id(self) -> str:
        if self.adapter is None:
            if not getattr(self, "_standalone_uid", ""):
                try:
                    info = self.api("auth.test")
                    self._standalone_uid = str(info.get("user_id") or "")
                    self._standalone_team_id = str(info.get("team_id") or "")
                except Exception:
                    return ""
            return self._standalone_uid
        return str(getattr(self.adapter, "_bot_user_id", "") or "")

    def bot_team_id(self) -> str:
        scope = _session("SCOPE_ID")
        if scope:
            return scope
        if self.adapter is not None:
            clients = getattr(self.adapter, "_team_clients", None) or {}
            if len(clients) == 1:
                return str(next(iter(clients)) or "")
            return ""
        if not getattr(self, "_standalone_team_id", ""):
            try:
                info = self.api("auth.test")
                if not getattr(self, "_standalone_uid", ""):
                    self._standalone_uid = str(info.get("user_id") or "")
                self._standalone_team_id = str(info.get("team_id") or "")
            except Exception:
                return ""
        return str(getattr(self, "_standalone_team_id", "") or "")

    def admins(self) -> set[str]:
        out: set[str] = set()
        extra = getattr(getattr(self.adapter, "config", None), "extra", None) or {}
        for key in ("allow_owner_from", "allow_admin_from", "group_allow_admin_from"):
            v = extra.get(key) or []
            out |= set(v.split(",") if isinstance(v, str) else v)
        out |= set(self.store.policy().get("admins") or [])
        return {str(x).strip() for x in out if x and str(x).strip()}

    # ---- requester context ---------------------------------------------------------------------
    def _is_external(self, channel: str, actor: str) -> bool:
        """Fail-closed Slack Connect / guest / cross-team / unverified audience fence."""
        if not channel or not actor:
            return True
        cinfo = self.channel_info(channel)
        if cinfo.get("unknown") or cinfo.get("ext_shared"):
            return True
        uinfo = self.user_info(actor)
        if uinfo.get("unknown") or uinfo.get("guest") or uinfo.get("stranger"):
            return True
        team_id = self.bot_team_id()
        user_team = str(uinfo.get("team") or "")
        if not team_id or not user_team or user_team != team_id:
            return True
        return False

    def requester(self) -> dict:
        auth, auth_engaged, shared_session = _turn_authority()
        platform = ((str(getattr(auth, "platform", "") or "")) if auth_engaged else "") or _session("PLATFORM")
        on_slack = platform.strip().lower() == "slack"
        if auth_engaged:
            user = str(getattr(auth, "user_id", "") or "")
        else:
            user = _session("ACTOR_ID") or _session("USER_ID")
        channel = _session("CHAT_ID") if on_slack else ""
        thread = _session("THREAD_ID") if on_slack else ""
        if not on_slack:
            return {
                "platform": platform,
                "user": user,
                "channel": "",
                "thread": "",
                "trusted": True,
                "external": False,
            }
        trusted = False
        if bool(user) and user in self.admins() and channel.startswith("D") and not shared_session:
            dm_info = self.channel_info(channel)
            if dm_info.get("unknown"):
                trusted = True
            else:
                trusted = (
                    bool(dm_info.get("is_im", True))
                    and not dm_info.get("is_mpim")
                    and not dm_info.get("ext_shared")
                )
        external = False if trusted else self._is_external(channel, user)
        return {
            "platform": platform,
            "user": user,
            "channel": channel,
            "thread": thread,
            "trusted": trusted,
            "external": external,
        }

    # ---- names -----------------------------------------------------------------------------------
    def channel_info(self, cid: str) -> dict:
        if not cid:
            return {"id": "", "name": "", "private": True, "unknown": True}
        hit = self.store.cached(cid)
        if hit and hit.get("kind") == "channel":
            extra = json.loads(hit["extra"] or "{}")
            if extra.get("v") == CACHE_SCHEMA_VERSION and "ext_shared" in extra:
                return {"id": cid, "name": hit["name"], "private": bool(hit["private"]), **extra}
        try:
            c = self.api("conversations.info", {"channel": cid})["channel"]
        except Exception:
            return {"id": cid, "name": cid, "private": cid[:1] in ("D", "G"), "unknown": True}
        private = bool(c.get("is_private") or c.get("is_im") or c.get("is_mpim"))
        name = c.get("name") or (("dm:" + c.get("user", "")) if c.get("is_im") else cid)
        extra = {
            "v": CACHE_SCHEMA_VERSION,
            "is_im": bool(c.get("is_im")),
            "is_mpim": bool(c.get("is_mpim")),
            "ext_shared": _ext_shared_flag(c),
        }
        self.store.cache_name(cid, name, "channel", private, extra)
        return {"id": cid, "name": name, "private": private, **extra}

    def user_info(self, uid: str) -> dict:
        if not uid:
            return {"id": "", "name": "?", "unknown": True}
        hit = self.store.cached(uid)
        if hit and hit.get("kind") == "user":
            extra = json.loads(hit["extra"] or "{}")
            if (extra.get("v") == CACHE_SCHEMA_VERSION
                    and "stranger" in extra
                    and "team" in extra
                    and "guest" in extra):
                return {"id": uid, "name": hit["name"], **extra}
        try:
            u = self.api("users.info", {"user": uid})["user"]
        except Exception:
            return {"id": uid, "name": uid, "unknown": True}
        p = u.get("profile") or {}
        name = p.get("display_name") or u.get("real_name") or u.get("name") or uid
        extra = {
            "v": CACHE_SCHEMA_VERSION,
            "bot": bool(u.get("is_bot")),
            "team": str(u.get("team_id") or ""),
            "guest": bool(u.get("is_restricted") or u.get("is_ultra_restricted")),
            "stranger": bool(u.get("is_stranger")),
        }
        self.store.cache_name(uid, name, "user", False, extra)
        return {"id": uid, "name": name, **extra}

    def user_name(self, uid: str) -> str:
        if not uid:
            return "?"
        return self.user_info(uid).get("name") or uid

    def render_text(self, text: str, *, who: Optional[dict] = None) -> str:
        viewer = self.requester() if who is None else who
        ext = bool(viewer.get("external"))
        cur = str(viewer.get("channel") or "")

        def _fmt_user(m: re.Match) -> str:
            uid, label = m.group(1), (m.group(2) or "").lstrip("|")
            if ext:
                return ("@" + label) if label else m.group(0)
            return "@" + self.user_name(uid)

        def _fmt_chan(m: re.Match) -> str:
            cid = m.group(1)
            if ext:
                if cur and cid == cur:
                    return "#" + self.channel_info(cur).get("name", cid)
                return m.group(0)
            if (cur and cid == cur) or self.can_read(cid, viewer)[0]:
                return "#" + self.channel_info(cid).get("name", cid)
            return m.group(0)

        text = re.sub(r"<@([UW][A-Z0-9]+)(\|[^>]*)?>", _fmt_user, text or "")
        text = re.sub(r"<#([CG][A-Z0-9]+)\|([^>]+)>", r"#\2", text)
        text = re.sub(r"<#([CG][A-Z0-9]+)\|?>", _fmt_chan, text)
        text = re.sub(r"<!(here|channel|everyone)>", r"@\1", text)
        text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"\2 (\1)", text)
        return html.unescape(text)

    def public_channels(self, max_age: float = 600) -> list[dict]:
        with self._lock:
            at, chans = self._chan_list
            if chans and time.time() - at < max_age:
                return chans
        out, cursor = [], None
        while True:
            d = self.api("conversations.list", {"types": "public_channel", "exclude_archived": "true",
                                                "limit": 1000, "cursor": cursor})
            out += d.get("channels", [])
            cursor = (d.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        for c in out:
            extra = {
                "v": CACHE_SCHEMA_VERSION,
                "is_im": bool(c.get("is_im")),
                "is_mpim": bool(c.get("is_mpim")),
                "ext_shared": _ext_shared_flag(c),
            }
            self.store.cache_name(c["id"], c["name"], "channel", False, extra)
        with self._lock:
            self._chan_list = (time.time(), out)
        return out

    def can_read(self, cid: str, who: dict) -> tuple[bool, str]:
        if who.get("external"):
            if cid and cid == who.get("channel"):
                return True, ""
            return False, "external or unverified conversations may only access the current channel"
        if not cid or who["trusted"] or cid == who["channel"]:
            return True, ""
        info = self.channel_info(cid)
        if info.get("private") or info.get("unknown"):
            return False, ("that is a private or unverified conversation; its content can only be read from inside it "
                           "or by an admin")
        return True, ""


STATE: dict[str, State] = {}


# =================================================================================================
# Observation
# =================================================================================================

def _make_factory(state: State):
    def slack_workspace_wire(native, adapter):
        state.native, state.adapter = native, adapter

        async def _observe(body, next):  # noqa: A002 - slack_bolt injects by name
            try:
                if isinstance(body, dict) and body.get("type") == "event_callback":
                    ev = body.get("event") or {}
                    # Inline (a few ms), not asyncio.to_thread: a busy default executor
                    # delayed the ack past Slack's 3 s deadline and Slack redelivered the event.
                    state.store.record_event(ev, body.get("team_id") or "")
            except Exception as exc:  # never break dispatch
                logger.warning("slack-workspace observe failed: %s", exc, exc_info=True)
            await next()

        native.use(_observe)
        try:
            state.store.prune()
        except Exception:
            pass
        logger.info("slack-workspace: observing Slack events for this profile")
    return slack_workspace_wire


# =================================================================================================
# Context injection
# =================================================================================================

def _fmt_lines(state: State, rows: list[dict], cur_thread: str = "",
               who: Optional[dict] = None) -> list[str]:
    viewer = state.requester() if who is None else who
    ext = bool(viewer.get("external"))
    lines = []
    bot = state.bot_user_id()
    for r in rows:
        if bot and r["user"] == bot:
            author = "you"
        elif r["user"]:
            author = r["user"] if ext else state.user_name(r["user"])
        else:
            author = r["bot"] or "bot"
        t = time.strftime("%a %H:%M", time.localtime(float(r["ts"])))
        where = ""
        if r["thread_ts"] and r["thread_ts"] != r["ts"]:
            where = " (thread reply)" if r["thread_ts"] != cur_thread else " (this thread)"
        elif r.get("reply_count"):
            where = f" ({r['reply_count']} replies)"
        text = state.render_text(r["text"], who=viewer).replace("\n", " ⏎ ")
        if len(text) > 500:
            text = text[:500] + "…"
        lines.append(f"[{t}] {author}{where}: {text}")
    return lines


def _make_context_hook(state: State):
    def pre_llm_call(**kw):
        if (kw.get("platform") or "") != "slack":
            return None
        cid, thread, msg = _session("CHAT_ID"), _session("THREAD_ID"), _session("MESSAGE_ID")
        if not cid or cid.startswith("D"):
            return None
        try:
            info = state.channel_info(cid)
            if core.matches(state.store.policy().get("quiet_channels") or [], cid, info.get("name", "")):
                return None
            who = state.requester()
            key = f"{kw.get('session_id')}:{cid}"
            wm = state.store.watermark(key)
            since = float(wm) if wm else time.time() - CONTEXT_FIRST_LOOKBACK_S
            rows = state.store.recent(cid, since, limit=60, exclude_ts={msg} if msg else ())
            if thread:  # the adapter already injects the current thread
                rows = [r for r in rows if (r["thread_ts"] or r["ts"]) != thread]
            newest = max([r["ts"] for r in rows] + ([msg] if msg else []) + ([wm] if wm else []),
                         key=float, default=None)
            if newest:
                state.store.set_watermark(key, newest)
            if not rows:
                return None
            lines = _fmt_lines(state, rows, thread, who=who)
            while lines and sum(len(x) + 1 for x in lines) > CONTEXT_MAX_CHARS:
                lines.pop(0)
            head = ("Recent activity in #%s you observed (not addressed to you; for context only, "
                    "do not reply to it unless asked)%s:" % (
                        info.get("name", cid), "" if wm else " — last 3 days"))
            return {"context": head + "\n" + "\n".join(lines)}
        except Exception as exc:
            logger.debug("slack-workspace context failed: %s", exc)
            return None
    return pre_llm_call


# =================================================================================================
# Approvals
# =================================================================================================

def _approval_blocks(state: State, req: dict) -> list[dict]:
    who = req["requester"]
    origin = req.get("origin") or {}
    where = f" in <#{origin['channel']}>" if origin.get("channel") else ""
    joins = all(op["method"] == "conversations.join" for op in req["ops"])
    reason = html.escape((req.get("reason") or "(no reason given)")[:500], quote=False)
    reason = reason.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\n>")
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": (
        f"*{'<@' + who + '>' if who else 'The agent'}* asked me{where} to do {len(req['ops'])} thing(s)"
        f" that need your OK.\n>{reason}")}}]
    ops = req["ops"]
    for start in range(0, len(ops), 10):
        chunk = ops[start:start + 10]
        options = [{"text": {"type": "mrkdwn", "text": core.op_label(op)[:150]}, "value": str(start + i)}
                   for i, op in enumerate(chunk)]
        blocks.append({"type": "actions", "block_id": f"sw_pick_{start}", "elements": [{
            "type": "checkboxes", "action_id": f"sw_pick_{start}", "options": options,
            "initial_options": options}]})
    always = ("Approve all + auto-approve future joins" if joins
              else "Approve all + always allow these methods")
    blocks.append({"type": "actions", "block_id": "sw_buttons", "elements": [
        {"type": "button", "action_id": "sw_approve", "style": "primary", "value": req["id"],
         "text": {"type": "plain_text", "text": "Approve selected"}},
        {"type": "button", "action_id": "sw_always", "value": req["id"],
         "text": {"type": "plain_text", "text": always}},
        {"type": "button", "action_id": "sw_deny", "style": "danger", "value": req["id"],
         "text": {"type": "plain_text", "text": "Deny"}}]})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"request `{req['id']}`"}]})
    return blocks


def _send_request(state: State, req: dict) -> list[str]:
    sent = []
    blocks = _approval_blocks(state, req)
    for admin in sorted(state.admins()):
        try:
            dm = state.api("conversations.open", {"users": admin})["channel"]["id"]
            m = state.api("chat.postMessage", {"channel": dm, "blocks": blocks,
                                               "text": f"Approval needed: request {req['id']}"})
            req["dm"].append([dm, m["ts"]])
            sent.append(admin)
        except core.SlackError as exc:
            logger.warning("slack-workspace: could not DM admin %s: %s", admin, exc)
    state.store.save_request(req)
    return sent


def _execute(state: State, op: dict) -> dict:
    try:
        out = state.api(op["method"], op["params"])
        return {"op": core.op_label(op), "ok": True,
                "result": {k: out[k] for k in ("channel", "ts") if k in out and not isinstance(out[k], dict)}}
    except core.SlackError as exc:
        return {"op": core.op_label(op), "ok": False, "error": exc.error}


def _resolve(state: State, rid: str, admin: str, decision: str, picked: Optional[set[int]]) -> Optional[dict]:
    req = state.store.request(rid)
    if not req or req["status"] != "pending":
        return req
    ops = req["ops"]
    if decision == "deny":
        req["status"] = "denied"
    else:
        idx = set(range(len(ops))) if (decision == "always" or picked is None) else picked
        req["results"] = [_execute(state, ops[i]) for i in sorted(idx) if 0 <= i < len(ops)]
        req["status"] = "approved"
        if decision == "always":
            joins = [op for op in ops if op["method"] == "conversations.join"]
            others = sorted({op["method"] for op in ops if op["method"] != "conversations.join"})
            state.store.update_policy(**({"auto_join": ["*"]} if joins else {}),
                                      **({"auto_methods": others} if others else {}))
    req["decided_by"], req["decided_at"] = admin, time.time()
    state.store.save_request(req)
    # Update every admin's copy of the request.
    if req["status"] == "denied":
        summary = f"Denied by <@{admin}>."
    else:
        ok = [r["op"] for r in req["results"] if r["ok"]]
        bad = [f"{r['op']} ({r['error']})" for r in req["results"] if not r["ok"]]
        summary = f"Approved by <@{admin}>" + (" (and set to always allow)" if decision == "always" else "") + "."
        if ok:
            summary += "\n✅ " + "\n✅ ".join(ok)
        if bad:
            summary += "\n⚠️ " + "\n⚠️ ".join(bad)
    for dm, ts in req.get("dm") or []:
        try:
            state.api("chat.update", {"channel": dm, "ts": ts, "text": summary, "blocks": [
                {"type": "section", "text": {"type": "mrkdwn", "text": f"Request `{rid}`: {summary}"[:2900]}}]})
        except core.SlackError:
            pass
    origin = req.get("origin") or {}
    if origin.get("channel") and req.get("requester") != admin:
        try:
            state.api("chat.postMessage", {"channel": origin["channel"],
                                           "thread_ts": origin.get("thread") or None,
                                           "text": f"<@{req['requester']}> request `{rid}`: {summary}"[:3000]})
        except core.SlackError:
            pass
    return req


def _picked(body: dict) -> Optional[set[int]]:
    values = ((body.get("state") or {}).get("values") or {})
    found, picked = False, set()
    for block in values.values():
        for aid, v in block.items():
            if aid.startswith("sw_pick_") and v.get("type") == "checkboxes":
                found = True
                picked |= {int(o["value"]) for o in v.get("selected_options") or []}
    return picked if found else None


def _make_action_handler(state: State, decision: str):
    async def handler(ack, body, action):
        await ack()
        admin = ((body or {}).get("user") or {}).get("id", "")
        if admin not in state.admins():
            ch = ((body or {}).get("container") or {}).get("channel_id")
            if ch:
                await asyncio.to_thread(state.api, "chat.postEphemeral", {
                    "channel": ch, "user": admin, "text": "Only this bot's admins can decide requests."})
            return
        await asyncio.to_thread(_resolve, state, (action or {}).get("value", ""), admin, decision,
                                _picked(body or {}))
    return handler


async def _ack_only(ack, body, action):
    await ack()


# =================================================================================================
# Tools
# =================================================================================================

def _out(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) > MAX_RESULT_CHARS:
        s = s[:MAX_RESULT_CHARS] + f'… [truncated {len(s) - MAX_RESULT_CHARS} chars; narrow the query]'
    return s


def _resolve_channel(state: State, ref: str) -> Optional[dict]:
    ref = (ref or "").strip()
    if not ref:
        return None
    m = re.match(r"<#([CG][A-Z0-9]+)(\|[^>]*)?>", ref)
    if m:
        ref = m.group(1)
    name = ref.lstrip("#").lower()
    for c in state.public_channels():
        if c["id"] == ref or c["name"] == name:
            return c
    if re.fullmatch(r"[CGD][A-Z0-9]{6,}", ref):
        info = state.channel_info(ref)
        if info.get("unknown"):
            return None
        return {"id": ref, "name": info.get("name"), "is_private": info.get("private"),
                "is_member": None}
    return None


def tool_recent(state: State, args: dict, **_) -> str:
    who = state.requester()
    hours = float(args.get("hours") or 24)
    since = time.time() - hours * 3600
    ref = args.get("channel")
    if who.get("external"):
        cur = who.get("channel") or ""
        raw = (str(ref) if ref is not None else "").strip()
        m = re.fullmatch(r"<#([CGD][A-Z0-9]+)(?:\|[^>]*)?>", raw)
        target_id = m.group(1) if m else raw
        if not cur or not target_id or target_id != cur:
            return _out({"error": "external or unverified conversations may only read the current channel by id"})
        info = state.channel_info(cur)
        rows = state.store.recent(cur, since, limit=int(args.get("limit") or 150))
        if args.get("thread_ts"):
            rows = [r for r in rows if (r["thread_ts"] or r["ts"]) == args["thread_ts"]]
        out = {"channel": f"#{info.get('name', cur)}", "id": cur, "messages": _fmt_lines(state, rows, who=who),
               "note": "only messages since the bot joined / since observation started are stored; "
                       "use slack_api conversations.history for older"}
        if args.get("include_events"):
            out["events"] = state.store.events_since(since, cur)
        return _out(out)
    if ref:
        c = _resolve_channel(state, ref)
        if not c:
            return _out({"error": f"unknown channel {ref!r}"})
        ok, why = state.can_read(c["id"], who)
        if not ok:
            return _out({"error": why})
        rows = state.store.recent(c["id"], since, limit=int(args.get("limit") or 150))
        if args.get("thread_ts"):
            rows = [r for r in rows if (r["thread_ts"] or r["ts"]) == args["thread_ts"]]
        out = {"channel": f"#{c.get('name')}", "id": c["id"], "messages": _fmt_lines(state, rows, who=who),
               "note": "only messages since the bot joined / since observation started are stored; "
                       "use slack_api conversations.history for older"}
        if args.get("include_events"):
            out["events"] = state.store.events_since(since, c["id"])
        return _out(out)
    summary, quiet = [], []
    quiet_pats = state.store.policy().get("quiet_channels") or []
    for s in state.store.activity_summary(since):
        info = state.channel_info(s["channel"])
        if info.get("private") and not (who["trusted"] or s["channel"] == who["channel"]):
            continue
        if core.matches(quiet_pats, s["channel"], info.get("name", "")):
            quiet.append("#" + info.get("name", s["channel"]))
            continue
        summary.append({"channel": ("#" + info["name"]) if not info.get("is_im") else info["name"],
                        "id": s["channel"], "messages": s["n"], "people": s["people"],
                        "last": time.strftime("%a %H:%M", time.localtime(float(s["last_ts"])))})
    return _out({"since_hours": hours, "active_channels": summary,
                 "quiet_channels_skipped": quiet,
                 "hint": "call again with channel=… to read one (quiet channels too)"})


def _request_or_run(state: State, who: dict, ops: list[dict], reason: str) -> dict:
    req = state.store.new_request(requester=who["user"], origin={"channel": who["channel"],
                                                                 "thread": who["thread"]},
                                  ops=ops, reason=reason)
    sent = _send_request(state, req)
    if not sent:
        return {"status": "blocked", "error": "needs admin approval but no admin could be DMed",
                "request_id": req["id"]}
    return {"status": "pending_approval", "request_id": req["id"],
            "waiting_on": [f"<@{a}>" for a in sent],
            "note": "The admins got one DM with approve/deny buttons; the requester is told in this "
                    "thread when it's decided. Check with slack_request."}


def tool_join(state: State, args: dict, **_) -> str:
    who = state.requester()
    if who.get("external"):
        return _out({"error": "slack_join is not available in external or unverified conversations"})
    pol = state.store.policy()
    refs = args.get("channels") or []
    if isinstance(refs, str):
        refs = [x for x in re.split(r"[\s,]+", refs) if x]
    if refs == ["*"] or args.get("all_public"):
        refs = [c["id"] for c in state.public_channels() if not c.get("is_member")]
    joined, already, pending_ops, problems = [], [], [], []
    for ref in refs:
        c = _resolve_channel(state, ref)
        if not c:
            problems.append({"channel": ref, "error": "not found among public channels — if it is private, "
                                                      "a member has to /invite the bot"})
            continue
        name = c.get("name") or c["id"]
        if c.get("is_member"):
            already.append("#" + name)
            continue
        if c.get("is_private"):
            problems.append({"channel": "#" + name, "error": "private: a member must /invite the bot"})
            continue
        if core.matches(pol.get("never_join") or [], c["id"], name):
            problems.append({"channel": "#" + name, "error": "on the never_join list"})
            continue
        op = {"method": "conversations.join", "params": {"channel": c["id"]}, "name": name}
        if who["trusted"] or core.matches(pol.get("auto_join") or [], c["id"], name):
            r = _execute(state, op)
            (joined.append("#" + name) if r["ok"] else problems.append({"channel": "#" + name,
                                                                        "error": r.get("error")}))
        else:
            pending_ops.append(op)
    if joined:
        with state._lock:
            state._chan_list = (0.0, [])
    out: dict = {"joined": joined, "already_member": already, "problems": problems}
    if pending_ops:
        out["approval"] = _request_or_run(state, who, pending_ops, args.get("reason") or "")
    return _out(out)


def tool_api(state: State, args: dict, **_) -> str:
    who = state.requester()
    method = (args.get("method") or "").strip()
    params = args.get("params") or {}
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            return _out({"error": "params must be a JSON object"})
    if not isinstance(params, dict):
        return _out({"error": "params must be a JSON object"})
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.]+", method):
        return _out({"error": "method must look like conversations.history"})
    if who.get("external"):
        cur = who.get("channel") or ""
        if method not in EXTERNAL_CHANNEL_METHODS:
            return _out({"error": f"method {method!r} is not permitted in external or unverified conversations"})
        ch = core.target_channel(params)
        canonical = "channel_id" if method == "bookmarks.list" else "channel"
        if (not cur
                or not re.fullmatch(r"[CGD][A-Z0-9]+", ch)
                or ch != cur
                or params.get(canonical) != cur
                or any(params.get(key) not in (None, "", cur)
                       for key in ("channel", "channel_id", "channels"))):
            return _out({"error": "external or unverified conversations only permit operations on the current channel"})
        tier = core.method_tier(method)
        try:
            out = state.api(method, params)
        except core.SlackError as exc:
            return _out({"error": exc.error})
        if not (out.get("response_metadata") or {}).get("next_cursor"):
            out.pop("response_metadata", None)
        return _out({"tier": tier, **out})
    if method == "conversations.join":
        return tool_join(state, {"channels": [core.target_channel(params)], "reason": args.get("reason")})
    if method == "files.info" and not who["trusted"]:
        return _api_file_info(state, who, params)
    tier = core.method_tier(method)
    ch = core.target_channel(params)
    pol = state.store.policy()
    if tier == core.READ:
        if not who["trusted"]:
            scoped = method in core.CHANNEL_READS
            if method == "reactions.get":
                # Slack selects the file variant when file/file_comment is supplied.
                scoped = bool(params.get("timestamp")) and not any(
                    params.get(key) for key in ("file", "file_comment"))
            if method not in core.METADATA_READS:
                if not scoped:
                    return _out({"error": "this API cannot constrain private content to a conversation; "
                                          "use a channel-scoped read or ask an admin"})
                canonical = "channel_id" if method == "bookmarks.list" else "channel"
                if (not re.fullmatch(r"[CGD][A-Z0-9]+", ch)
                        or params.get(canonical) != ch
                        or any(params.get(key) not in (None, "", ch)
                               for key in ("channel", "channel_id", "channels"))):
                    return _out({"error": "a channel-scoped read requires one channel id"})
        ok, why = state.can_read(ch, who)
        if not ok:
            return _out({"error": why})
        allowed = True
    elif tier == core.ACT:
        allowed = (who["trusted"] or (ch and ch == who["channel"])
                   or (not ch and method in core.ACT_ANYWHERE) or method in (pol.get("auto_methods") or []))
    else:
        allowed = who["trusted"] or method in (pol.get("auto_methods") or [])
    if not allowed:
        op = {"method": method, "params": params}
        return _out({"tier": tier, **_request_or_run(state, who, [op], args.get("reason") or "")})
    try:
        out = state.api(method, params)
    except core.SlackError as exc:
        hint = ""
        if exc.error in ("missing_scope",):
            hint = f" (needs scope {exc.data.get('needed')}; ask an admin to add it and reinstall the app)"
        elif exc.error == "not_in_channel":
            hint = " (join it first with slack_join, or ask a member to /invite the bot if it's private)"
        return _out({"error": exc.error + hint})
    if not (out.get("response_metadata") or {}).get("next_cursor"):
        out.pop("response_metadata", None)
    return _out({"tier": tier, **out})


# ---- file reads: scoped by the file's authoritative share list ------------------------------------

FILE_READ_MAX_BYTES = 5 * 1024 * 1024
FILE_READ_DEFAULT_LIMIT = 400
FILE_READ_MAX_LIMIT = 2000
_FILE_ENVELOPE_CHARS = 1800  # reserved for the JSON wrapper around ``content``
_TEXT_MIMES = {"application/json", "application/xml", "application/x-yaml", "application/yaml",
               "application/javascript", "application/x-sh", "application/csv", "application/x-subrip"}
_TEXT_FILETYPES = {"text", "markdown", "md", "csv", "tsv", "json", "xml", "yaml", "vtt", "srt", "txt",
                   "javascript", "python", "shell", "sql", "html", "css", "log", "diff", "post", "space",
                   "quip", "canvas", "c", "cpp", "java", "go", "rust", "ruby", "php", "swift", "kotlin",
                   "typescript", "latex", "ini", "toml"}
_HTML_FILETYPES = {"html", "post", "space", "quip", "canvas"}


def _file_id(ref: Any) -> str:
    ref = str(ref or "").strip().strip("<>").split("|")[0].strip()
    if re.fullmatch(r"F[A-Z0-9]{6,}", ref):
        return ref
    m = re.search(r"/files/(?:[^/?#]+/)?(F[A-Z0-9]{6,})(?:[/?#]|$)", ref)
    return m.group(1) if m else ""


def _file_share_ids(f: dict) -> list[str]:
    """Conversations the file is shared into, from Slack's own response (never caller params)."""
    out: list[str] = []
    for key in ("channels", "groups", "ims"):
        for cid in f.get(key) or []:
            if isinstance(cid, str):
                out.append(cid)
    shares = f.get("shares") or {}
    if isinstance(shares, dict):
        for kind in ("public", "private"):
            block = shares.get(kind) or {}
            if isinstance(block, dict):
                out.extend(k for k in block if isinstance(k, str))
    return sorted({c for c in out if re.fullmatch(r"[CGD][A-Z0-9]+", c)})


def _file_authorized_channels(state: State, who: dict, share_ids: list[str]) -> list[str]:
    cur = who.get("channel") or ""
    if who.get("external"):
        return [c for c in share_ids if cur and c == cur]
    if who.get("trusted"):
        return list(share_ids)
    ok = []
    for cid in share_ids:
        if cid == cur:
            ok.append(cid)
            continue
        if not state.can_read(cid, who)[0]:
            continue
        info = state.channel_info(cid)
        if info.get("ext_shared") or info.get("private") or info.get("unknown"):
            continue
        ok.append(cid)
    return ok


def _file_fetch_authorized(state: State, who: dict, ref: Any) -> tuple[Optional[dict], list[str], Optional[str]]:
    """Return (file, authorized_channel_ids, error). On any denial nothing about the file is returned."""
    fid = _file_id(ref)
    if not fid:
        return None, [], "file must be a Slack file id (F…) or a Slack file permalink"
    try:
        f = state.api("files.info", {"file": fid}).get("file")
    except core.SlackError as exc:
        hint = " (the Slack app needs the files:read scope; ask an admin to add it and reinstall)" \
            if exc.error == "missing_scope" else ""
        return None, [], f"could not read that file: {exc.error}{hint}"
    except Exception:
        return None, [], "could not read that file"
    denied = "that file is not shared in a conversation you may read from here"
    if not isinstance(f, dict) or f.get("mode") in ("tombstone", "hidden_by_limit"):
        return None, [], denied
    shared = _file_share_ids(f)
    if not shared and not who.get("trusted"):
        return None, [], denied
    allowed = _file_authorized_channels(state, who, shared)
    if not allowed and not who.get("trusted"):
        return None, [], denied
    return f, allowed, None


def _is_text_file(f: dict) -> bool:
    mime = (f.get("mimetype") or "").lower().split(";")[0].strip()
    ft = (f.get("filetype") or "").lower()
    return (mime.startswith("text/") or mime in _TEXT_MIMES or mime.endswith("+json") or mime.endswith("+xml")
            or ft in _TEXT_FILETYPES)


def _json_len(s: str) -> int:
    return len(json.dumps(s, ensure_ascii=False))


def _page_lines(lines: list[str], offset: int, limit: int, budget: int) -> tuple[str, Optional[int], bool]:
    """Take up to ``limit`` lines from 1-based ``offset`` so the JSON-encoded text stays within ``budget``."""
    out, used, i, clipped = [], 0, offset - 1, False
    while i < len(lines) and len(out) < limit:
        cost = _json_len(lines[i])  # 2 quote chars + a 2-char escaped newline cancel out
        if used + cost > budget:
            if not out:  # one enormous line: hard-truncate it, move on
                keep = lines[i]
                while keep and used + _json_len(keep) > budget:
                    keep = keep[: max(0, int(len(keep) * 0.8) - 1)]
                out.append(keep)
                clipped = True
                i += 1
            break
        out.append(lines[i])
        used += cost
        i += 1
    return "\n".join(out), (i + 1 if i < len(lines) else None), clipped


def tool_file_read(state: State, args: dict, **_) -> str:
    who = state.requester()
    # A caller-supplied ``channel`` is deliberately ignored: authorization comes from the share list.
    f, allowed, err = _file_fetch_authorized(state, who, args.get("file"))
    if err or f is None:
        return _out({"error": err})
    try:
        offset = max(1, int(args.get("offset") or 1))
        limit = min(FILE_READ_MAX_LIMIT, max(1, int(args.get("limit") or FILE_READ_DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return _out({"error": "offset and limit must be integers"})
    shared_in = []
    for cid in allowed[:10]:
        nm = state.channel_info(cid).get("name") or cid
        shared_in.append(nm if nm.startswith("dm:") else "#" + nm)
    meta = {"file": f.get("id"), "name": str(f.get("name") or "")[:200], "title": str(f.get("title") or "")[:200],
            "filetype": f.get("filetype"), "mimetype": f.get("mimetype"), "size": f.get("size"),
            "shared_in": shared_in}
    if not _is_text_file(f):
        return _out({**meta, "note": "binary or non-text file: metadata only, content is not returned"})
    url = f.get("url_private_download") or f.get("url_private") or ""
    size = f.get("size")
    if isinstance(size, int) and size > FILE_READ_MAX_BYTES:
        return _out({**meta, "error": f"file is larger than {FILE_READ_MAX_BYTES // (1024 * 1024)} MB; not downloaded"})
    try:
        body, ctype = state.download(url, FILE_READ_MAX_BYTES)
    except core.SlackError as exc:
        hint = " (the Slack app likely needs the files:read scope)" if exc.error.startswith("http_40") else ""
        return _out({**meta, "error": f"download failed: {exc.error}{hint}"})
    except Exception as exc:
        return _out({**meta, "error": f"download failed: {type(exc).__name__}"})
    if ctype.lower().startswith("text/html") and (f.get("filetype") or "").lower() not in _HTML_FILETYPES:
        return _out({**meta, "error": "Slack returned a login page instead of the file "
                                      "(the app is missing the files:read scope; an admin must add it and reinstall)"})
    text = body.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total = len(lines)
    page, nxt, clipped = _page_lines(lines, offset, limit, MAX_RESULT_CHARS - _FILE_ENVELOPE_CHARS)
    out = {**meta, "total_lines": total, "offset": offset, "limit": limit, "next_offset": nxt}
    if clipped:
        out["note"] = "one very long line was truncated"
    out["content"] = page
    return _out(out)


def _api_file_info(state: State, who: dict, params: dict) -> str:
    extra = set(params) - {"file"}
    if extra or not params.get("file"):
        return _out({"error": "files.info takes exactly one `file` id; its audience is checked from the file's share list"})
    f, _allowed, err = _file_fetch_authorized(state, who, params.get("file"))
    if err or f is None:
        return _out({"error": err})
    return _out({"tier": core.READ, "ok": True, "file": f})


def tool_request(state: State, args: dict, **_) -> str:
    who = state.requester()
    if who.get("external"):
        return _out({"error": "slack_request is not available in external or unverified conversations"})
    rid = (args.get("request_id") or "").strip()
    if rid:
        req = state.store.request(rid)
        if not req:
            return _out({"error": "no such request"})
        return _out({k: req.get(k) for k in ("id", "status", "reason", "results", "decided_by")}
                    | {"ops": [core.op_label(o) for o in req["ops"]]})
    pol = state.store.policy()
    return _out({"policy": {k: pol.get(k) for k in ("auto_join", "never_join", "auto_methods",
                                                    "quiet_channels")},
                 "admins": sorted(state.admins())})


SCHEMAS = {
    "slack_recent": ("Read what has been happening in Slack channels the bot is in, from the bot's own "
                     "observation log (includes messages that did not mention it). No channel → list of "
                     "active channels with counts. With channel → the messages.", {
        "channel": {"type": "string", "description": "#name, name, <#C…>, or channel id"},
        "hours": {"type": "number", "description": "lookback window, default 24"},
        "thread_ts": {"type": "string", "description": "only this thread"},
        "limit": {"type": "integer"},
        "include_events": {"type": "boolean", "description": "joins/leaves/reactions/pins too"}}, []),
    "slack_join": ("Join public Slack channels (bulk). Channels matching the standing policy (or asked for by "
                   "an admin in a 1:1 DM) are joined now; the rest go to the admins as ONE approval DM. Private "
                   "channels need a member to /invite the bot.", {
        "channels": {"type": "array", "items": {"type": "string"},
                     "description": "names or ids; [\"*\"] = every public channel not joined yet"},
        "reason": {"type": "string", "description": "why — shown to the admins"}}, ["channels"]),
    "slack_api": ("Call any Slack Web API method with the bot token (e.g. conversations.history, "
                  "conversations.replies, users.info, reactions.add, pins.add, bookmarks.add, "
                  "canvases.create, conversations.setTopic). Metadata and channel-scoped reads are "
                  "allowed in internal workspace channels except other private conversations. External "
                  "Slack Connect / guest turns are restricted to same-channel read/reply/react methods. "
                  "files.info is allowed when the file is shared into a conversation you may read (checked "
                  "from the file's own share list; see slack_file_read). Search and other unscoped content "
                  "reads require a trusted operator; adding a channel does not authorize them. Posting/reacting is free in the current conversation; anything "
                  "else or admin-type methods (topic/rename/archive/invite/kick/usergroups/profile) needs "
                  "an admin's approval, requested automatically.", {
        "method": {"type": "string"},
        "params": {"type": "object", "description": "method arguments as JSON"},
        "reason": {"type": "string", "description": "why — shown to the admins if approval is needed"}},
        ["method"]),
    "slack_file_read": ("Read the text of a Slack file/snippet/transcript by file id (F…) or Slack file "
                       "permalink, paginated by lines. Allowed when the file is shared into the current "
                       "conversation or (internal turns) any non-private internal channel; otherwise refused. "
                       "Binary files return metadata only. Use next_offset to continue.", {
        "file": {"type": "string", "description": "file id (F…) or Slack file permalink"},
        "offset": {"type": "integer", "description": "first line to return (1-based), default 1"},
        "limit": {"type": "integer", "description": "max lines, default 400"}}, ["file"]),
    "slack_request": ("Check an approval request by id, or (no id) show the standing policy and admins.", {
        "request_id": {"type": "string"}}, []),
}
HANDLERS = {"slack_recent": tool_recent, "slack_join": tool_join, "slack_api": tool_api,
            "slack_file_read": tool_file_read, "slack_request": tool_request}


def register(ctx):
    try:
        from hermes_constants import get_hermes_home
        root = Path(get_hermes_home()) / "slack-workspace"
    except Exception:
        root = Path.home() / ".hermes" / "slack-workspace"
    state = STATE.setdefault(str(root), State(root))

    if core.read_policy(root / "policy.json").get("context_only") is True:
        # Isolated shared bots need channel awareness, not host-side Slack/admin tools.
        # Bind auth to THIS profile, never the multiplexed gateway's process environment.
        def read_api(method, params):
            if method not in {"conversations.history", "conversations.replies"}:
                raise ValueError("context-only mode permits history/replies reads only")
            token = core.read_env_value(root.parent / ".env", "SLACK_BOT_TOKEN")
            if not token:
                raise RuntimeError("profile Slack token missing")
            return core.call(token, method, params, timeout=5, _retries=0)
        ctx.register_hook("pre_llm_call", awareness.make_hook(read_api, _session))
        logger.info("slack-workspace context-only awareness registered for %s", root.parent)
        return

    ctx.register_platform_handler("slack", _make_factory(state))
    ctx.register_hook("pre_llm_call", _make_context_hook(state))
    ctx.register_slack_action_handler("sw_approve", _make_action_handler(state, "approve"))
    ctx.register_slack_action_handler("sw_always", _make_action_handler(state, "always"))
    ctx.register_slack_action_handler("sw_deny", _make_action_handler(state, "deny"))
    ctx.register_slack_action_handler(re.compile(r"^sw_pick_\d+$"), _ack_only)

    for name, (desc, props, required) in SCHEMAS.items():
        fn = HANDLERS[name]

        def handler(args, _fn=fn, **kw):
            try:
                return _fn(state, dict(args or {}), **kw)
            except Exception as exc:
                logger.warning("slack-workspace %s failed: %s", _fn.__name__, exc, exc_info=True)
                return _out({"error": str(exc)})

        schema = {"name": name, "description": desc, "parameters": {
            "type": "object", "properties": props, "required": required}}
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=handler, description=desc,
                          check_fn=state.available)
