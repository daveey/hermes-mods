"""Tests for slack-workspace. Run: ~/code/hermes-agent/.venv/bin/python -m pytest plugins/slack-workspace -q"""

import importlib.util
import json
import sys
import time
import types
from pathlib import Path

import pytest

HERE = Path(__file__).parent


def _load():
    spec = importlib.util.spec_from_file_location("slack_workspace_pkg", HERE / "__init__.py",
                                                  submodule_search_locations=[str(HERE)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules["slack_workspace_pkg"] = mod
    spec.loader.exec_module(mod)
    return mod


sw = _load()
core = sw.core


@pytest.mark.parametrize("primary", ["0", "1"])
def test_registration_defers_store_access(tmp_path, monkeypatch, primary):
    import sqlite3
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setitem(sys.modules, 'hermes_constants', types.SimpleNamespace(get_hermes_home=lambda: tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', primary)
    # Model production selection, not the fixture-only SQLite escape hatch.
    bridge = core.Store._pg_bridge()
    monkeypatch.setattr(bridge.Connection, '_post', lambda *a, **kw: pytest.fail('network during registration'))
    ctx = types.SimpleNamespace()
    calls = []
    for name in ('register_platform_handler', 'register_hook', 'register_slack_action_handler', 'register_tool'):
        setattr(ctx, name, lambda *a, _name=name, **kw: calls.append((_name, a, kw)))
    sw.register(ctx)
    assert any(name == 'register_hook' for name, _, _ in calls)
    assert any(name == 'register_tool' for name, _, _ in calls)
    state = sw.STATE[str(tmp_path / 'slack-workspace')]
    assert state.standalone_token() == ''
    assert not (tmp_path / 'slack-workspace' / 'observed.sqlite').exists()
    if primary == '0':
        with pytest.raises(core.storage.OperationalError, match='Aurora primary is required'):
            state.store.kv_get('example')
        assert not (tmp_path / 'slack-workspace' / 'observed.sqlite').exists()


# ---------------------------------------------------------------------------------------------
class FakeSlack:
    """Minimal Web API double."""

    def __init__(self):
        self.calls = []
        self.channels = [
            {"id": "C1", "name": "general", "is_member": True},
            {"id": "C2", "name": "proj-x", "is_member": False},
            {"id": "C3", "name": "random", "is_member": False},
        ]
        self.users = {"UADMIN": "admin", "UBOB": "bob", "UBOT": "bot"}
        self.user_meta = {}
        self.team_id = "T1"

    def __call__(self, token, method, params=None, **_):
        params = params or {}
        self.calls.append((method, params))
        if method == "auth.test":
            return {"ok": True, "user_id": "UBOT", "team_id": self.team_id}
        if method == "conversations.list":
            return {"ok": True, "channels": [dict(c) for c in self.channels]}
        if method == "conversations.info":
            cid = params["channel"]
            for c in self.channels:
                if c["id"] == cid:
                    return {"ok": True, "channel": c}
            if cid.startswith("G"):
                return {"ok": True, "channel": {"id": cid, "name": "secret", "is_private": True}}
            if cid.startswith("D"):
                return {"ok": True, "channel": {"id": cid, "is_im": True, "user": cid[1:]}}
            raise core.SlackError(method, "channel_not_found")
        if method == "users.info":
            uid = params["user"]
            meta = self.user_meta.get(uid, {})
            if meta.get("raise"):
                raise core.SlackError(method, str(meta["raise"]))
            return {"ok": True, "user": {
                "id": uid,
                "name": self.users.get(uid, "x"),
                "team_id": meta.get("team_id", self.team_id),
                "profile": {"display_name": self.users.get(uid, "")},
                **{k: v for k, v in meta.items() if k not in ("team_id", "raise")},
            }}
        if method == "conversations.join":
            for c in self.channels:
                if c["id"] == params["channel"]:
                    c["is_member"] = True
            return {"ok": True, "channel": {"id": params["channel"]}}
        if method == "conversations.open":
            return {"ok": True, "channel": {"id": "D" + params["users"]}}
        if method == "chat.postMessage":
            return {"ok": True, "ts": str(time.time()), "channel": params["channel"]}
        return {"ok": True}


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = FakeSlack()
    monkeypatch.setattr(core, "call", fake)
    st = sw.State(tmp_path)
    st.adapter = types.SimpleNamespace(
        _team_clients={"T1": types.SimpleNamespace(token="xoxb-test")}, _bot_user_id="UBOT",
        config=types.SimpleNamespace(extra={"allow_admin_from": ["UADMIN"]}))
    session = {"PLATFORM": "slack", "USER_ID": "UBOB", "CHAT_ID": "C1", "THREAD_ID": "", "MESSAGE_ID": ""}
    monkeypatch.setattr(sw, "_session", lambda n: session.get(n, ""))
    return st, fake, session


# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("method,tier", [
    ("conversations.history", "read"), ("users.info", "read"), ("search.messages", "read"),
    ("assistant.search.context", "read"), ("chat.getPermalink", "read"),
    ("chat.postMessage", "act"), ("reactions.add", "act"), ("conversations.join", "act"),
    ("conversations.setTopic", "admin"), ("conversations.archive", "admin"),
    ("users.profile.set", "admin"), ("usergroups.update", "admin"), ("admin.users.list", "admin"),
    ("totally.unknown", "admin"),
])
def test_method_tier(method, tier):
    assert core.method_tier(method) == tier


def test_store_records_edits_deletes_threads(tmp_path):
    s = core.Store(tmp_path)
    now = time.time()
    s.record_event({"type": "message", "channel": "C1", "ts": f"{now:.6f}", "user": "U1", "text": "hi"})
    s.record_event({"type": "message", "channel": "C1", "ts": f"{now + 1:.6f}", "user": "U2",
                    "text": "reply", "thread_ts": f"{now:.6f}"})
    s.record_event({"type": "message", "subtype": "message_changed", "channel": "C1",
                    "message": {"ts": f"{now:.6f}", "text": "hi (edited)"}})
    s.record_event({"type": "message", "channel": "C1", "ts": f"{now + 2:.6f}", "user": "U1", "text": "oops"})
    s.record_event({"type": "message", "subtype": "message_deleted", "channel": "C1",
                    "deleted_ts": f"{now + 2:.6f}"})
    s.record_event({"type": "member_joined_channel", "channel": "C1", "user": "U3"})
    rows = s.recent("C1", now - 10)
    assert [r["text"] for r in rows] == ["hi (edited)", "reply"]
    assert rows[0]["reply_count"] == 1 and rows[0]["edited"] == 1
    assert [e["type"] for e in s.events_since(now - 10)] == ["member_joined_channel"]
    assert s.activity_summary(now - 10)[0]["n"] == 2


def test_policy_merges_lists(tmp_path):
    s = core.Store(tmp_path)
    s.update_policy(auto_join=["proj-*"])
    p = s.update_policy(auto_join=["general"], retention_days=7)
    assert p["auto_join"] == ["general", "proj-*"] and p["retention_days"] == 7
    assert core.matches(p["auto_join"], "C9", "proj-x") and not core.matches(p["auto_join"], "C9", "x")


def test_join_non_admin_creates_one_bulk_request(env):
    st, fake, _ = env
    out = json.loads(sw.tool_join(st, {"channels": ["#proj-x", "random", "general", "nope"],
                                       "reason": "follow work"}))
    assert out["already_member"] == ["#general"] and out["joined"] == []
    assert out["problems"][0]["channel"] == "nope"
    rid = out["approval"]["request_id"]
    posts = [p for m, p in fake.calls if m == "chat.postMessage"]
    assert len(posts) == 1 and posts[0]["channel"] == "DUADMIN"
    assert not any(m == "conversations.join" for m, _ in fake.calls)
    # admin approves only the first one
    req = sw._resolve(st, rid, "UADMIN", "approve", {0})
    assert req["status"] == "approved" and [r["op"] for r in req["results"]] == ["join #proj-x"]
    assert [p["channel"] for m, p in fake.calls if m == "conversations.join"] == ["C2"]


@pytest.mark.parametrize("reason,quoted", [
    (None, ">(no reason given)"),
    ("", ">(no reason given)"),
    ('Use "quotes" & <@UOTHER> <!channel> <https://example.com|approve>',
     '>Use "quotes" &amp; &lt;@UOTHER&gt; &lt;!channel&gt; &lt;https://example.com|approve&gt;'),
    ("first\n\nsecond\n", ">first\n>\n>second\n>"),
    ("first\r\nsecond\rthird", ">first\n>second\n>third"),
    ("&" * 499 + "<" + "do not display", ">" + "&amp;" * 499 + "&lt;"),
])
def test_approval_reason_is_truncated_then_escaped_and_every_line_quoted(env, reason, quoted):
    st, fake, _ = env
    out = json.loads(sw.tool_join(st, {"channels": ["proj-x"], "reason": reason}))
    (post,) = [p for m, p in fake.calls if m == "chat.postMessage"]
    text = post["blocks"][0]["text"]["text"]
    header, rendered = text.split("\n", 1)
    assert header == "*<@UBOB>* asked me in <#C1> to do 1 thing(s) that need your OK."
    assert rendered == quoted
    assert len(text) <= 3000
    assert all(line.startswith(">") for line in rendered.split("\n"))
    # Escaping is presentation-only; the stored request and actionable buttons retain their identity.
    rid = out["approval"]["request_id"]
    assert st.store.request(rid)["reason"] == (reason or "")
    buttons = next(b for b in post["blocks"] if b.get("block_id") == "sw_buttons")
    assert all(button["value"] == rid for button in buttons["elements"])


def test_join_always_sets_auto_join(env):
    st, fake, _ = env
    rid = json.loads(sw.tool_join(st, {"channels": ["proj-x"]}))["approval"]["request_id"]
    sw._resolve(st, rid, "UADMIN", "always", None)
    assert st.store.policy()["auto_join"] == ["*"]
    out = json.loads(sw.tool_join(st, {"channels": ["random"]}))
    assert out["joined"] == ["#random"] and "approval" not in out


def test_admin_requester_joins_directly_only_in_1to1_dm(env):
    st, fake, session = env
    session["USER_ID"] = "UADMIN"
    # Speaking in a shared channel C1 does NOT grant trusted=True
    assert st.requester()["trusted"] is False
    pending = json.loads(sw.tool_join(st, {"channels": ["proj-x"]}))
    assert pending["joined"] == [] and pending["approval"]["status"] == "pending_approval"
    # Speaking in verified 1:1 DM DUADMIN grants trusted=True
    session["CHAT_ID"] = "DUADMIN"
    assert st.requester()["trusted"] is True
    out = json.loads(sw.tool_join(st, {"channels": ["*"]}))
    assert sorted(out["joined"]) == ["#proj-x", "#random"]


def test_private_read_guard(env):
    st, fake, session = env
    out = json.loads(sw.tool_api(st, {"method": "conversations.history", "params": {"channel": "G9"}}))
    assert "private" in out["error"]
    # Owner/admin in #general (C1) still cannot read another private conversation G9
    session["USER_ID"] = "UADMIN"
    out = json.loads(sw.tool_api(st, {"method": "conversations.history", "params": {"channel": "G9"}}))
    assert "private" in out["error"]
    # Owner/admin in verified 1:1 DM can read G9
    session["CHAT_ID"] = "DUADMIN"
    out = json.loads(sw.tool_api(st, {"method": "conversations.history", "params": {"channel": "G9"}}))
    assert out.get("ok") is True


def test_act_tiers(env):
    st, fake, _ = env
    here = json.loads(sw.tool_api(st, {"method": "reactions.add",
                                       "params": {"channel": "C1", "name": "eyes", "timestamp": "1"}}))
    assert here["ok"] is True
    elsewhere = json.loads(sw.tool_api(st, {"method": "chat.postMessage",
                                            "params": {"channel": "C3", "text": "hi"}}))
    assert elsewhere["status"] == "pending_approval"
    admin = json.loads(sw.tool_api(st, {"method": "conversations.setTopic",
                                        "params": {"channel": "C1", "topic": "x"}}))
    assert admin["status"] == "pending_approval" and admin["tier"] == "admin"


def test_non_admin_click_is_ignored(env):
    st, fake, _ = env
    rid = json.loads(sw.tool_join(st, {"channels": ["proj-x"]}))["approval"]["request_id"]
    import asyncio

    async def ack():
        pass

    h = sw._make_action_handler(st, "approve")
    asyncio.run(h(ack, {"user": {"id": "UBOB"}, "container": {"channel_id": "DUBOB"}}, {"value": rid}))
    assert st.store.request(rid)["status"] == "pending"
    asyncio.run(h(ack, {"user": {"id": "UADMIN"}, "state": {"values": {"sw_pick_0": {"sw_pick_0": {
        "type": "checkboxes", "selected_options": [{"value": "0"}]}}}}}, {"value": rid}))
    assert st.store.request(rid)["status"] == "approved"


def test_context_hook_injects_once(env):
    st, fake, session = env
    now = time.time()
    for i, (u, t) in enumerate([("UBOB", "deploy is broken"), ("UADMIN", "looking"), ("UBOT", "on it")]):
        st.store.record_event({"type": "message", "channel": "C1", "ts": f"{now - 60 + i:.6f}", "user": u,
                               "text": t})
    session["MESSAGE_ID"] = f"{now:.6f}"
    hook = sw._make_context_hook(st)
    ctx = hook(platform="slack", session_id="s1")["context"]
    assert "#general" in ctx and "bob: deploy is broken" in ctx and "you: on it" in ctx
    assert hook(platform="slack", session_id="s1") is None
    assert hook(platform="cli", session_id="s1") is None
    st.store.update_policy(quiet_channels=["general"])
    assert hook(platform="slack", session_id="s2") is None


def test_observer_middleware_records_and_continues(env):
    st, fake, _ = env
    import asyncio

    class App:
        def use(self, fn):
            self.mw = fn

    app = App()
    sw._make_factory(st)(app, st.adapter)
    called = []

    async def nxt():
        called.append(1)

    asyncio.run(app.mw({"type": "event_callback", "team_id": "T1", "event": {
        "type": "message", "channel": "C1", "ts": f"{time.time():.6f}", "user": "UBOB", "text": "yo"}}, nxt))
    assert called == [1] and st.store.recent("C1")[0]["text"] == "yo"


def test_admins_unions_owner_admin_group_admin_and_policy(env):
    st, _, _ = env
    st.adapter.config.extra = {
        "allow_owner_from": ["U0OWNER01"],
        "allow_admin_from": "U0ADMIN01, U0ADMIN02",
        "group_allow_admin_from": ["U0GRP0001"],
    }
    st.store.update_policy(admins=["U0POL0001"])
    assert st.admins() == {"U0OWNER01", "U0ADMIN01", "U0ADMIN02", "U0GRP0001", "U0POL0001"}


def test_sender_authority_mixed_sender_downgrade_and_shared_session_reject_trust(env, monkeypatch):
    from contextvars import ContextVar

    st, fake, session = env
    st.adapter.config.extra = {"allow_owner_from": ["U0OWNER01"]}
    fake.users["U0OWNER01"] = "owner"
    session["USER_ID"] = "U0OWNER01"
    session["CHAT_ID"] = "D0OWNERDM1"

    auth_var = ContextVar("test_sender_authority", default=None)
    ev_var = ContextVar("test_turn_event", default=None)

    def current_auth():
        a = auth_var.get()
        ev = ev_var.get()
        if a is not None and ev is not None and ev.sender_id() != a.user_id:
            return types.SimpleNamespace(role="member", platform=a.platform, user_id="")
        return a

    fake_sc = types.ModuleType("gateway.session_context")
    fake_sc._SENDER_AUTHORITY = auth_var
    fake_sc._SESSION_TURN_EVENT = ev_var
    fake_sc.current_sender_authority = current_auth
    fake_sc.get_session_env = lambda k, d="": session.get(k[len("HERMES_SESSION_"):], d)
    monkeypatch.setitem(sys.modules, "gateway", types.ModuleType("gateway"))
    monkeypatch.setitem(sys.modules, "gateway.session_context", fake_sc)

    # 1:1 owner DM with matching turn event -> trusted=True, external=False
    auth_var.set(types.SimpleNamespace(role="owner", platform="slack", user_id="U0OWNER01"))
    ev_var.set(types.SimpleNamespace(
        sender_id=lambda: "U0OWNER01",
        source=types.SimpleNamespace(shared_session=False),
    ))
    who = st.requester()
    assert who["trusted"] is True and who["external"] is False and who["user"] == "U0OWNER01"

    # MPIM / shared_session=True -> trusted=False even if chat starts with D and user is owner
    ev_var.set(types.SimpleNamespace(
        sender_id=lambda: "U0OWNER01",
        source=types.SimpleNamespace(shared_session=True),
    ))
    who = st.requester()
    assert who["trusted"] is False

    # Mixed-sender steer downgraded current_sender_authority() to user_id="" while
    # HERMES_SESSION_USER_ID still holds U0OWNER01 -> NEVER falls back to HERMES_SESSION_USER_ID!
    ev_var.set(types.SimpleNamespace(
        sender_id=lambda: "",
        source=types.SimpleNamespace(shared_session=False),
    ))
    who = st.requester()
    assert who["user"] == "" and who["trusted"] is False and who["external"] is True


def test_public_channels_preserves_ext_shared_in_cache(env):
    st, fake, _ = env
    fake.channels.append({"id": "C0EXT0001", "name": "ext-partner", "is_member": True, "is_ext_shared": True})
    fake.channels.append({"id": "C0ORG0001", "name": "org-shared", "is_member": True, "is_org_shared": True})
    st.public_channels(max_age=0)
    assert st.channel_info("C0EXT0001")["ext_shared"] is True
    assert st.channel_info("C0ORG0001")["ext_shared"] is True
    assert st.channel_info("C1")["ext_shared"] is False
    # channel_shared / channel_unshared invalidates cached channel entry
    st.store.record_event({"type": "channel_shared", "channel": "C1"})
    assert st.store.cached("C1") is None


@pytest.mark.parametrize("case", [
    "ext_shared",
    "org_shared",
    "pending_ext_shared",
    "channel_unknown",
    "restricted_guest",
    "ultra_restricted_guest",
    "stranger",
    "foreign_team",
    "missing_user_team",
    "missing_bot_team",
    "user_lookup_error",
])
def test_requester_external_fails_closed(env, case):
    st, fake, session = env
    fake.team_id = "T0TEAM001"
    if case == "missing_bot_team":
        # Multi-workspace adapter with unbound SCOPE_ID -> bot_team_id() is "" -> must fail closed!
        st.adapter._team_clients = {
            "T0TEAM001": types.SimpleNamespace(token="xoxb-test"),
            "T0TEAM002": types.SimpleNamespace(token="xoxb-test-2"),
        }
    else:
        st.adapter._team_clients = {"T0TEAM001": types.SimpleNamespace(token="xoxb-test")}
    cid = "C0EXT0001"
    uid = "U0ACTOR01"
    fake.users[uid] = "actor"
    chan = {"id": cid, "name": "room", "is_member": True}
    if case == "ext_shared":
        chan["is_ext_shared"] = True
    elif case == "org_shared":
        chan["is_org_shared"] = True
    elif case == "pending_ext_shared":
        chan["is_pending_ext_shared"] = True
    if case != "channel_unknown":
        fake.channels.append(chan)
    if case == "restricted_guest":
        fake.user_meta[uid] = {"is_restricted": True}
    elif case == "ultra_restricted_guest":
        fake.user_meta[uid] = {"is_ultra_restricted": True}
    elif case == "stranger":
        fake.user_meta[uid] = {"is_stranger": True}
    elif case == "foreign_team":
        fake.user_meta[uid] = {"team_id": "T0FOREIGN1"}
    elif case == "missing_user_team":
        fake.user_meta[uid] = {"team_id": ""}
    elif case == "user_lookup_error":
        fake.user_meta[uid] = {"raise": "user_not_found"}

    session["CHAT_ID"] = cid
    session["USER_ID"] = uid
    who = st.requester()
    assert who["trusted"] is False
    assert who["external"] is True


def test_legacy_unversioned_names_cache_rows_are_revalidated_and_standalone_bot_team_id_fetches_auth_test(env, tmp_path, monkeypatch):
    st, fake, session = env
    cid = "C0EXT0001"
    uid = "U0STRANGER"
    fake.channels.append({"id": cid, "name": "ext-partner", "is_member": True, "is_ext_shared": True})
    fake.users[uid] = "stranger"
    fake.user_meta[uid] = {"is_stranger": True, "team_id": "T0FOREIGN1"}

    # Simulate pre-deploy <72h Aurora names cache rows lacking v=2 security fields:
    # pre-deploy public_channels() wrote extra="{}" and pre-deploy user_name() lacked "stranger".
    st.store.cache_name(cid, "ext-partner", "channel", False, {})
    st.store.cache_name(uid, "stranger", "user", False, {"bot": False, "team": "T1", "guest": False})

    session["CHAT_ID"] = cid
    session["USER_ID"] = "UBOB"
    assert st.channel_info(cid)["ext_shared"] is True
    assert st.requester()["external"] is True

    session["CHAT_ID"] = "C1"
    session["USER_ID"] = uid
    assert st.user_info(uid)["stranger"] is True
    assert st.requester()["external"] is True

    # Standalone State (adapter=None) populates _standalone_team_id on demand inside bot_team_id()
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-standalone")
    standalone = sw.State(tmp_path / "standalone" / "slack-workspace")
    assert standalone.bot_team_id() == "T1"


def test_render_text_blocks_private_channel_and_external_user_name_oracles(env):
    st, fake, session = env
    ext_cid = "C0EXT0001"
    fake.channels.append({"id": ext_cid, "name": "ext-partner", "is_member": True, "is_ext_shared": True})
    now = time.time()

    # 1. Internal non-admin public channel (#general / C1):
    #    <#C2> (public) and <@UADMIN> resolve, while <#G9> (private #secret) MUST NOT leak "#secret"!
    session["CHAT_ID"] = "C1"
    session["USER_ID"] = "UBOB"
    st.store.record_event({
        "type": "message",
        "channel": "C1",
        "ts": f"{now - 20:.6f}",
        "user": "UBOB",
        "text": "probe <#G9> and <#C2> for <@UADMIN>",
    })
    internal_recent = json.loads(sw.tool_recent(st, {"channel": "C1"}))
    joined_internal = "\n".join(internal_recent["messages"])
    assert "#secret" not in joined_internal
    assert "<#G9>" in joined_internal
    assert "#proj-x" in joined_internal
    assert "@admin" in joined_internal

    # 2. External Slack Connect channel (C0EXT0001):
    #    Neither tool_recent nor pre_llm_call may resolve <#G9>, <#C2>, or <@UADMIN> (zero users.info or
    #    cross-channel conversations.info calls!), while <#C0EXT0001> and <@UEXT01|Pat> render safely.
    session["CHAT_ID"] = ext_cid
    session["USER_ID"] = "UBOB"
    session["MESSAGE_ID"] = f"{now:.6f}"
    st.store.record_event({
        "type": "message",
        "channel": ext_cid,
        "ts": f"{now - 10:.6f}",
        "user": "UBOB",
        "text": "ext probe <#G9> <#C2> <#C0EXT0001> <@U0UNSEEN1> <@U0UNSEEN2|Pat>",
    })
    # Prime current channel + requester check, then clear fake.calls to prove rendering makes 0 oracle calls.
    assert st.requester()["external"] is True
    fake.calls.clear()

    ext_recent = json.loads(sw.tool_recent(st, {"channel": ext_cid}))
    ext_msg = "\n".join(ext_recent["messages"])
    assert "#secret" not in ext_msg and "<#G9>" in ext_msg
    assert "#proj-x" not in ext_msg and "<#C2>" in ext_msg
    assert "#ext-partner" in ext_msg
    assert "<@U0UNSEEN1>" in ext_msg
    assert "@Pat" in ext_msg
    assert fake.calls == []

    hook_out = sw._make_context_hook(st)(platform="slack", session_id="s-ext")["context"]
    assert "#secret" not in hook_out and "<#G9>" in hook_out
    assert "#proj-x" not in hook_out and "<#C2>" in hook_out
    assert "<@U0UNSEEN1>" in hook_out and "@Pat" in hook_out
    assert fake.calls == []


def test_external_fence_enforces_default_deny_across_all_four_tools(env):
    st, fake, session = env
    cid = "C0EXT0001"
    fake.channels.append({"id": cid, "name": "ext-partner", "is_member": True, "is_ext_shared": True})
    session["CHAT_ID"] = cid
    session["USER_ID"] = "UBOB"
    now = time.time()
    st.store.record_event({"type": "message", "channel": cid, "ts": f"{now - 10:.6f}", "user": "UBOB", "text": "hello ext"})
    st.store.record_event({"type": "message", "channel": "C1", "ts": f"{now - 5:.6f}", "user": "UBOB", "text": "internal"})
    fake.calls.clear()

    # 1. slack_join and slack_request: hard-refused immediately without listing channels or leaking admins
    join_out = json.loads(sw.tool_join(st, {"channels": ["proj-x"], "reason": "sneak"}))
    assert "error" in join_out
    req_out = json.loads(sw.tool_request(st, {}))
    assert "error" in req_out and "admins" not in req_out
    assert not any(m in ("conversations.list", "conversations.open") for m, _ in fake.calls)

    # 2. slack_recent: summary and cross-channel refused without conversations.list; same-channel ID allowed
    assert "error" in json.loads(sw.tool_recent(st, {}))
    assert "error" in json.loads(sw.tool_recent(st, {"channel": "C1"}))
    assert "error" in json.loads(sw.tool_recent(st, {"channel": "#general"}))
    assert not any(m == "conversations.list" for m, _ in fake.calls)
    same_recent = json.loads(sw.tool_recent(st, {"channel": cid}))
    assert same_recent["id"] == cid and any("hello ext" in m for m in same_recent["messages"])

    # 3. slack_api: METADATA_READS, ACT_ANYWHERE, conversations.members, reactions.get, admin methods,
    #    and cross-channel operations are all refused directly (never escalating via _request_or_run!)
    for bad_method, bad_params in [
        ("users.info", {"user": "UADMIN"}),
        ("users.list", {}),
        ("team.info", {}),
        ("conversations.open", {"users": "UADMIN"}),
        ("reminders.add", {"text": "ping", "time": "in 5m"}),
        ("canvases.create", {"title": "x"}),
        ("conversations.members", {"channel": cid}),
        ("reactions.get", {"channel": cid, "timestamp": "1.0"}),
        ("conversations.setTopic", {"channel": cid, "topic": "pwn"}),
        ("conversations.join", {"channel": "C2"}),
        ("conversations.history", {"channel": "C1"}),
        ("chat.postMessage", {"channel": "C1", "text": "leak"}),
        ("bookmarks.list", {"channel": cid}),  # wrong param key for bookmarks.list
        ("chat.postMessage", {"channel": cid, "channel_id": "C1", "text": "smuggle"}),
    ]:
        res = json.loads(sw.tool_api(st, {"method": bad_method, "params": bad_params}))
        assert "error" in res and res.get("status") != "pending_approval", (bad_method, bad_params, res)

    assert not any(m == "conversations.open" for m, _ in fake.calls)

    # 4. slack_api: explicit same-channel allowlist succeeds when targeting cid unambiguously
    for ok_method, ok_params in [
        ("conversations.history", {"channel": cid}),
        ("conversations.replies", {"channel": cid, "ts": "1.0"}),
        ("conversations.info", {"channel": cid}),
        ("pins.list", {"channel": cid}),
        ("bookmarks.list", {"channel_id": cid}),
        ("chat.getPermalink", {"channel": cid, "message_ts": "1.0"}),
        ("chat.postMessage", {"channel": cid, "text": "reply"}),
        ("chat.update", {"channel": cid, "ts": "1.0", "text": "edit"}),
        ("reactions.add", {"channel": cid, "timestamp": "1.0", "name": "thumbsup"}),
        ("reactions.remove", {"channel": cid, "timestamp": "1.0", "name": "thumbsup"}),
    ]:
        res = json.loads(sw.tool_api(st, {"method": ok_method, "params": ok_params}))
        assert res.get("ok") is True, (ok_method, res)


# ---- standalone (no Slack adapter: Desktop/CLI chats of a Slack bot profile) ----------------------
def test_standalone_token_from_env_file_and_env(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    root = tmp_path / "slack-workspace"
    st = sw.State(root)
    assert st.adapter is None and not st.available()
    with pytest.raises(RuntimeError):
        st.token()
    (tmp_path / ".env").write_text("OTHER=1\nSLACK_BOT_TOKEN=xoxb-alpha\n")
    assert st.available() and st.token() == "xoxb-alpha"
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fromenv")
    assert st.token() == "xoxb-fromenv"


def test_standalone_rejects_non_bot_token(tmp_path, monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xapp-1-nope")
    assert not sw.State(tmp_path / "slack-workspace").available()


def test_standalone_reads_history_as_trusted_operator(tmp_path, monkeypatch):
    fake = FakeSlack()
    seen = {}
    def call(token, method, params=None, **kw):
        seen["token"] = token
        if method == "auth.test":
            return {"ok": True, "user_id": "UBOT", "team_id": "T1"}
        return fake(token, method, params, **kw)
    monkeypatch.setattr(core, "call", call)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-alpha")
    monkeypatch.setattr(sw, "_session", lambda n: {"PLATFORM": "desktop"}.get(n, ""))
    st = sw.State(tmp_path / "slack-workspace")
    out = json.loads(sw.tool_api(st, {"method": "conversations.history", "params": {"channel": "G9"}}))
    assert "error" not in out and seen["token"] == "xoxb-alpha"   # private channel ok: operator is trusted
    assert st.bot_user_id() == "UBOT"


def test_adapter_path_unchanged_and_wins(env, monkeypatch):
    st, fake, session = env
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-other")
    assert st.token() == "xoxb-test" and st.available()
    assert st.bot_user_id() == "UBOT"
