"""``kanban_task_creator`` on an Aurora-enabled host (HERMES_AURORA_KANBAN=1 / HERMES_AURORA_PRIMARY=1).

With Aurora the control plane (CP) is the card store. A ``kb.create_task`` there lands on a local SQLite board
nobody reads: an invisible card (the refusal / junk drain and ``task`` actions filed those). The creator must
create and comment through the CP client, keep the refusal chain, and never fall back to SQLite on a CP,
client-setup, or adapter-import failure while Aurora is enabled. A fake CP client with the real CP's semantics
(``idempotency_key`` returns the existing card whatever its status, ``created: false``) stands in, so these run
without core or a network."""
import builtins
import sys
import types

import pytest

from test_store import store


class FakeCP:
    def __init__(self):
        self.cards, self.comments, self.creates, self.fail = {}, [], 0, False

    def create_card(self, payload):
        if self.fail:
            raise RuntimeError("cp down")
        self.creates += 1
        key = payload.get("idempotency_key")
        for c in self.cards.values():
            if key and c["idempotency_key"] == key:
                return {"created": False, "card": dict(c)}
        card = dict(payload, id=f"t_{len(self.cards) + 1:016x}", status="ready")
        self.cards[card["id"]] = card
        return {"created": True, "card": dict(card)}

    def add_comment(self, card_id, body, *, author="user", **_):
        if self.fail:
            raise RuntimeError("cp down")
        assert card_id in self.cards
        self.comments.append((card_id, author, body))
        return {"comment": {"id": len(self.comments)}}

    def finish(self, tid):
        self.cards[tid]["status"] = "done"


def _install_legacy_sqlite_trap(monkeypatch):
    """Install fake ``hermes_cli.kanban_db*`` modules that record any local SQLite write/connect attempt."""
    local = []
    kb = types.ModuleType("hermes_cli.kanban_db")
    kb.board_exists = lambda board: True
    kb.create_task = lambda *a, **k: local.append(("create_task", k)) or "t_local"
    kb.add_comment = lambda *a, **k: local.append(("add_comment", a))
    kbc = types.ModuleType("hermes_cli.kanban_db_connect")

    class Conn:
        def execute(self, *a, **k):
            local.append(("execute", a))
            return types.SimpleNamespace(fetchone=lambda: None)

    class Ctx:
        def __enter__(self):
            local.append(("connect_closing", None))
            return Conn()

        def __exit__(self, *a):
            return False

    kbc.connect_closing = lambda **k: Ctx()
    pkg = types.ModuleType("hermes_cli")
    pkg.kanban_db, pkg.kanban_db_connect = kb, kbc
    for name, mod in (("hermes_cli", pkg), ("hermes_cli.kanban_db", kb), ("hermes_cli.kanban_db_connect", kbc)):
        monkeypatch.setitem(sys.modules, name, mod)
    return local


@pytest.fixture
def cp(monkeypatch):
    fake = FakeCP()
    monkeypatch.setattr(store, "_aurora_client", lambda: fake, raising=False)
    fake.local = _install_legacy_sqlite_trap(monkeypatch)
    return fake


def _block_aurora_adapter_import(monkeypatch):
    real_import = builtins.__import__

    def no_adapter(name, globals=None, locals=None, fromlist=(), level=0):
        if (name == "hermes_cli" and "aurora_kanban" in (fromlist or ())) or name == "hermes_cli.aurora_kanban":
            raise ImportError("adapter unavailable (fixture)")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.delitem(sys.modules, "hermes_cli.aurora_kanban", raising=False)
    monkeypatch.setattr(builtins, "__import__", no_adapter)


def make(**kw):
    args = dict(title="t", body="b", assignee="default", board=None, skills=["s"], idempotency_key=None)
    args.update(kw)
    return store.kanban_task_creator(**args)


def test_creates_through_the_control_plane_not_sqlite(cp):
    tid = make(title="Fix it", body="why", board="ops", idempotency_key="k1")
    card = cp.cards[tid]
    assert (card["title"], card["body"], card["lane"], card["assignee"], card["created_by"]) == (
        "Fix it", "why", "ops", "default", "inbox")
    assert card["skills"] == ["s"] and card["idempotency_key"] == "k1" and card["status"] == "ready"
    assert cp.local == []


def test_default_lane_and_plain_key_repeat_returns_the_same_card(cp):
    first = make(idempotency_key="k1")
    assert cp.cards[first]["lane"] == "default"
    assert make(idempotency_key="k1") == first
    assert len(cp.cards) == 1 and cp.comments == [] and cp.local == []


def test_refusal_repeat_comments_on_the_open_card(cp):
    first = make(body="first", idempotency_key="inbox-refused:abc")
    assert make(body="again", idempotency_key="inbox-refused:abc") == first
    assert len(cp.cards) == 1
    assert cp.comments == [(first, "inbox", "again")]
    assert cp.local == []


def test_refusal_after_the_card_is_done_files_a_follow_up_chain(cp):
    first = make(body="one", idempotency_key="inbox-refused:abc")
    cp.finish(first)
    second = make(body="two", idempotency_key="inbox-refused:abc")
    assert second != first
    assert cp.cards[second]["idempotency_key"] == f"inbox-refused:abc#after:{first}"
    assert cp.cards[second]["body"] == f"The earlier card {first} is done, yet this refusal recurred.\n\ntwo"
    assert cp.comments == [(first, "inbox", f"Refused again after this card was done; follow-up: {second}")]
    # The newest card of the chain is the one to collect on; a third refusal comments on it.
    assert make(body="three", idempotency_key="inbox-refused:abc") == second
    assert cp.comments[-1] == (second, "inbox", "three")
    # ...and once that finishes too, the chain extends from it.
    cp.finish(second)
    third = make(body="four", idempotency_key="inbox-refused:abc")
    assert third not in (first, second)
    assert cp.cards[third]["idempotency_key"] == f"inbox-refused:abc#after:{second}"
    assert cp.local == []


def test_junk_keys_chain_like_refusals(cp):
    first = make(idempotency_key="inbox-junk:x")
    cp.finish(first)
    assert make(idempotency_key="inbox-junk:x") != first


def test_control_plane_failure_raises_and_never_falls_back_to_sqlite(cp):
    cp.fail = True
    with pytest.raises(store.TaskError):
        make(idempotency_key="k1")
    with pytest.raises(store.TaskError):
        make(idempotency_key="inbox-refused:abc")
    assert cp.cards == {} and cp.local == []


def test_comment_failure_raises_without_a_local_comment(cp):
    first = make(idempotency_key="inbox-refused:abc")
    cp.add_comment = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("cp down"))
    with pytest.raises(store.TaskError):
        make(idempotency_key="inbox-refused:abc")
    assert cp.local == [] and list(cp.cards) == [first]


def test_without_aurora_task_creation_is_refused(cp, monkeypatch):
    monkeypatch.setattr(store, "_aurora_client", lambda: None)
    with pytest.raises(store.TaskError, match="Aurora Kanban must be selected"):
        make(idempotency_key="k1")
    assert cp.local == [] and cp.cards == {}


def test_aurora_client_is_off_when_the_flag_is_off(monkeypatch):
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    assert store._aurora_client() is None


def test_aurora_client_uses_aurora_cp_when_aurora_kanban_module_absent(tmp_path, monkeypatch):
    local = _install_legacy_sqlite_trap(monkeypatch)
    _block_aurora_adapter_import(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_AURORA_KANBAN", raising=False)
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_CP_API_TOKEN", "tok-fixture")
    monkeypatch.setenv("HERMES_CONTROL_PLANE_URL", "http://127.0.0.1:9999")
    captured = []
    cp = store._aurora_guard()
    monkeypatch.setitem(cp, "create_card", lambda base, tok, payload, timeout=10.0: (
        captured.append((base, tok, payload)) or {"created": True, "card": {"id": "t_cp123"}}
    ))
    tid = make(title="Fix it", body="why", idempotency_key="k1")
    assert tid == "t_cp123"
    assert len(captured) == 1 and captured[0][0] == "http://127.0.0.1:9999" and captured[0][1] == "tok-fixture"
    assert local == []


@pytest.mark.parametrize(
    "env_vars",
    [
        {"HERMES_AURORA_KANBAN": "1", "HERMES_AURORA_PRIMARY": "1"},
        {"HERMES_AURORA_KANBAN": "1"},
        {"HERMES_AURORA_PRIMARY": "1"},
    ],
)
def test_missing_aurora_cp_when_aurora_enabled_fails_closed_without_sqlite(monkeypatch, env_vars):
    local = _install_legacy_sqlite_trap(monkeypatch)
    monkeypatch.delenv("HERMES_AURORA_KANBAN", raising=False)
    monkeypatch.delenv("HERMES_AURORA_PRIMARY", raising=False)
    for k, v in env_vars.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(store, "_aurora_guard", lambda: None)
    with pytest.raises(store.TaskError, match="aurora_cp\\.py is unavailable"):
        make(idempotency_key="k1")
    assert local == []


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("aurora-cp.env", "HERMES_AURORA_KANBAN=1\n"),
        ("aurora-cp.env", "HERMES_AURORA_PRIMARY=1\n"),
        ("aurora-cp.env", "HERMES_CP_API_TOKEN=tok-fixture\n"),
        (".env", "HERMES_AURORA_KANBAN=1\n"),
        (".env", "HERMES_AURORA_PRIMARY=1\n"),
    ],
)
def test_aurora_enabled_in_home_env_file_fails_closed_when_cp_unavailable(tmp_path, monkeypatch, filename, content):
    local = _install_legacy_sqlite_trap(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_AURORA_KANBAN", raising=False)
    monkeypatch.delenv("HERMES_AURORA_PRIMARY", raising=False)
    (tmp_path / filename).write_text(content, encoding="utf-8")
    monkeypatch.setenv("HERMES_CP_API_TOKEN", "tok-fixture")
    assert store._aurora_kanban_selected() is True
    cp = store._aurora_guard()
    monkeypatch.setitem(cp, "create_card", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("cp down")))
    with pytest.raises(store.TaskError, match="Aurora card create failed"):
        make(idempotency_key="k1")
    assert local == []


def test_explicit_kanban_zero_overrides_primary_or_env_file(tmp_path, monkeypatch):
    local = _install_legacy_sqlite_trap(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "aurora-cp.env").write_text("HERMES_AURORA_PRIMARY=1\nHERMES_CP_API_TOKEN=tok-fixture\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    with pytest.raises(store.TaskError, match="Aurora Kanban must be selected"):
        make(idempotency_key="k1")
    assert local == []


def test_cp_config_failure_fails_closed_without_sqlite(tmp_path, monkeypatch):
    local = _install_legacy_sqlite_trap(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")
    cp = store._aurora_guard()
    monkeypatch.setitem(cp, "config", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad control-plane url")))
    with pytest.raises(store.TaskError, match="Aurora Kanban client setup failed"):
        make(idempotency_key="k1")
    assert local == []


def test_missing_aurora_cp_file_falls_back_cleanly_without_file_not_found(tmp_path, monkeypatch):
    """P1 regression: absent sibling aurora_cp.py must return None from _aurora_guard without raising FileNotFoundError."""
    monkeypatch.delenv("HERMES_AURORA_KANBAN", raising=False)
    monkeypatch.delenv("HERMES_AURORA_PRIMARY", raising=False)
    monkeypatch.setattr(store, "_AURORA_CP_CACHE", None)

    def _raise_fnf(_path):
        raise FileNotFoundError("no such file")

    monkeypatch.setattr(store, "_load_helper_vars", _raise_fnf)
    assert store._aurora_guard() is None
    assert store._aurora_kanban_selected() is False

    fake_file = tmp_path / "inbox" / "store.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(store, "__file__", str(fake_file))
    assert store._aurora_guard() is None
    assert store._aurora_kanban_selected() is False


def test_profile_home_inherits_root_aurora_cp_env_url_and_token(tmp_path, monkeypatch):
    local = _install_legacy_sqlite_trap(monkeypatch)
    for k in (
        "HERMES_AURORA_KANBAN",
        "HERMES_AURORA_PRIMARY",
        "HERMES_AURORA_CP_URL",
        "HERMES_CONTROL_PLANE_URL",
        "HERMES_AURORA_CP_TOKEN",
        "HERMES_CP_API_TOKEN",
        "HERMES_CONTROL_PLANE_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)
    prof_home = tmp_path / "profiles" / "work"
    prof_home.mkdir(parents=True)
    (prof_home / ".env").write_text("HERMES_AURORA_PRIMARY=1\n", encoding="utf-8")
    (tmp_path / "aurora-cp.env").write_text(
        "HERMES_AURORA_CP_URL=http://127.0.0.1:9998\nHERMES_CP_API_TOKEN=tok-root\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(prof_home))
    captured = []
    cp = store._aurora_guard()
    monkeypatch.setitem(cp, "create_card", lambda base, tok, payload, timeout=10.0: (
        captured.append((base, tok, payload)) or {"created": True, "card": {"id": "t_prof1"}}
    ))
    tid = make(title="From profile", body="inherit root cp", idempotency_key="k-prof")
    assert tid == "t_prof1"
    assert len(captured) == 1
    assert captured[0][0] == "http://127.0.0.1:9998"
    assert captured[0][1] == "tok-root"
    assert local == []
