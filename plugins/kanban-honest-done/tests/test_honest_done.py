"""Tests for kanban-honest-done. Run from the plugin dir:

    uv run -q --with pytest python -m pytest -q -p no:cacheprovider tests
"""

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


plugin = _load("kanban_honest_done_plugin", "__init__.py")
core = plugin.core

OWN = "t_33259f8e"
INCIDENT_TITLE = ("Mac pod: client.restart / client.update + hub upkeep client-update "
                  "(shipped; Rose's iMac run split to follow-up)")
INCIDENT_SUMMARY = (
    "Shipped: client.restart and client.update (commit 74586d98e) are in desktop-pod-1636, and the hub deployed at "
    "196c4b4a9 with the client-update upkeep task. Live on the MBP pod, client.update quit and relaunched the client at "
    "build 1636, but reported updated:false because no downloaded update was ready. I could not run it on the iMac: "
    "her pod ef82ee5a has been offline about 9.7 h, so that run was dropped from this card's scope. Her client is "
    "still on 1609. The upkeep task will update it automatically once her pod is back.")


def make_board(tmp_path, tasks=(), links=(), created_by=()):
    db = tmp_path / "kanban.db"
    c = sqlite3.connect(db)
    c.executescript("""
        CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT, status TEXT NOT NULL,
                            created_at INTEGER NOT NULL DEFAULT 0, completed_at INTEGER, session_id TEXT, result TEXT);
        CREATE TABLE task_links (parent_id TEXT NOT NULL, child_id TEXT NOT NULL, PRIMARY KEY (parent_id, child_id));
        CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, run_id INTEGER, kind TEXT,
                                  payload TEXT, created_at INTEGER);
        CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, summary TEXT);
    """)
    for tid, title, status in tasks:
        c.execute("INSERT INTO tasks (id, title, status) VALUES (?,?,?)", (tid, title, status))
    for p, ch in links:
        c.execute("INSERT INTO task_links VALUES (?,?)", (p, ch))
    for child, creator in created_by:
        c.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?,?,?,0)",
                  (child, "created", json.dumps({"creator_task_id": creator})))
    c.commit()
    c.close()
    return db


@pytest.fixture
def board(tmp_path):
    def _mk(**kw):
        db = make_board(tmp_path, **kw)
        return lambda: [db]
    return _mk


# --- classifier ---------------------------------------------------------------------------------------------------

def test_incident_summary_admits_dropped_work():
    kinds = {k for k, _ in core.dropped_work_in_handoff(INCIDENT_SUMMARY, INCIDENT_TITLE)}
    assert kinds == {"dropped from scope"}  # One hit per sentence; both admissions share a sentence.


@pytest.mark.parametrize("text", [
    "I did not run the live check on the phone.",
    "The 10-deploy http_soak was NOT run, so that acceptance item is open.",
    "The speech-end goal remains deferred.",
    "Whether the camera gives a real frame during a ring is unverified.",
    "Non-blocking follow-ups: grant Accessibility per room.",
    "Left the iOS half for a follow-up.",
    "The card was split into a follow-up.",
])
def test_admissions_hit(text):
    assert core.dropped_work(text), text


@pytest.mark.parametrize("text", [
    "Shipped 3 commits; all 14 tests pass; verified live on both hosts.",
    "No follow-ups needed.",
    "Nothing was deferred.",
    "Signal registration deferred at David's request.",
    "Deployment is deferred by active work; hermes-sync prebuilds it.",
    "A follow-up commit 1a2b3c4d fixes the lint.",
    'BB answered "Could not find Sonos playlist" before the fix.',
    "Why did it not run?",
    "Zoom rooms 6: follow-ups",  # title-style mention outside the title gate is not an admission
    "The worker deferred tool loading until first use.",
])
def test_benign_text_does_not_hit(text):
    assert not core.dropped_work(text), text


def test_title_is_context_not_completion_evidence():
    assert not core.dropped_work_in_handoff("All done and verified.", "Zoom rooms 6: follow-ups")
    assert not core.dropped_work_in_handoff("All done and verified.", INCIDENT_TITLE)


# --- B: kanban_complete -------------------------------------------------------------------------------------------

def test_complete_refused_without_followup_card(board):
    paths = board(tasks=[(OWN, INCIDENT_TITLE, "running")])
    why = plugin.classify("kanban_complete", {"summary": INCIDENT_SUMMARY}, OWN, paths)
    assert why and "Refused" in why and "kanban_create" in why and "kanban_ask_human" in why


def test_complete_allowed_when_only_request_title_mentions_split(board):
    paths = board(tasks=[(OWN, INCIDENT_TITLE, "running")])
    assert plugin.classify("kanban_complete", {"summary": "Shipped and verified."}, OWN, paths) is None


def test_complete_allowed_with_open_followup_created_by_this_task(board):
    paths = board(tasks=[(OWN, "x", "running"), ("t_aaaaaaaa", "imac run", "ready")],
                  created_by=[("t_aaaaaaaa", OWN)])
    summary = INCIDENT_SUMMARY + " Follow-up card t_aaaaaaaa runs it when her pod is back."
    assert plugin.classify("kanban_complete", {"summary": summary}, OWN, paths) is None


def test_complete_allowed_with_linked_followup(board):
    paths = board(tasks=[(OWN, "x", "running"), ("t_bbbbbbbb", "imac run", "blocked")], links=[(OWN, "t_bbbbbbbb")])
    summary = "I could not run it on the iMac; t_bbbbbbbb waits on her pod."
    assert plugin.classify("kanban_complete", {"summary": summary}, OWN, paths) is None


def test_complete_allowed_with_16_hex_followup_id(board):
    """Board ids are 16 hex now (t_01a180e6df026f02). The 8-hex-only id regex never matched them, so a correctly
    created and linked follow-up was refused (self-heal card t_01a180b0887f570c, 2026-10-28)."""
    fu = "t_01a180e6df026f02"
    paths = board(tasks=[(OWN, "x", "running"), (fu, "verify live", "todo")], created_by=[(fu, OWN)])
    summary = "Fixed it. The rental and teardown proof is follow-up card t_01a180e6df026f02."
    assert plugin.classify("kanban_complete", {"summary": summary}, OWN, paths) is None


def test_complete_refused_when_16_hex_card_is_unrelated(board):
    other = "t_01a180e6df026fff"
    paths = board(tasks=[(OWN, "x", "running"), (other, "unrelated", "todo")])
    why = plugin.classify("kanban_complete", {"summary": f"I could not run it; see {other}."}, OWN, paths)
    assert why and other in why


def test_complete_refused_when_named_card_is_unrelated(board):
    paths = board(tasks=[(OWN, "x", "running"), ("t_cccccccc", "other work", "ready")])
    why = plugin.classify("kanban_complete", {"summary": "I could not run it; see t_cccccccc."}, OWN, paths)
    assert why and "t_cccccccc" in why


def test_complete_refused_when_named_followup_was_archived(board):
    paths = board(tasks=[(OWN, "x", "running"), ("t_dddddddd", "imac", "archived")], links=[(OWN, "t_dddddddd")])
    assert plugin.classify("kanban_complete", {"summary": "I could not run it; t_dddddddd."}, OWN, paths)


def test_complete_refused_when_named_card_does_not_exist(board):
    paths = board(tasks=[(OWN, "x", "running")])
    assert plugin.classify("kanban_complete", {"summary": "Split to follow-up t_eeeeeeee."}, OWN, paths)


def _replica(tmp_path, **kw):
    shadow = tmp_path / "kanban" / "sync-shadow"
    shadow.mkdir(parents=True)
    return make_board(shadow, **kw)


@pytest.mark.parametrize("rel", ["created", "linked", "linked_reverse"])
def test_complete_allowed_with_followup_only_on_board_replica(tmp_path, rel):
    """A pool worker's live kanban.db holds only cards created or claimed there; a follow-up the worker placed on
    another gateway is visible only in kanban/sync-shadow (t_01a1d3e973ea8f0f)."""
    live = make_board(tmp_path, tasks=[(OWN, "x", "running")])
    fu = "t_01a1d3e973ea8fff"
    _replica(tmp_path, tasks=[(OWN, "x", "running"), (fu, "imac run", "ready")],
             created_by=[(fu, OWN)] if rel == "created" else (),
             links=[(OWN, fu)] if rel == "linked" else [(fu, OWN)] if rel == "linked_reverse" else ())
    summary = f"I could not run it on the iMac; follow-up card {fu} runs it."
    assert plugin.classify("kanban_complete", {"summary": summary}, OWN, lambda: [live]) is None


@pytest.mark.parametrize("status,related", [("archived", True), ("ready", False)])
def test_complete_refused_when_replica_followup_archived_or_unrelated(tmp_path, status, related):
    live = make_board(tmp_path, tasks=[(OWN, "x", "running")])
    fu = "t_01a1d3e973ea8fff"
    _replica(tmp_path, tasks=[(OWN, "x", "running"), (fu, "imac run", status)],
             created_by=[(fu, OWN)] if related else [(fu, "t_0000000000000000")])
    why = plugin.classify("kanban_complete", {"summary": f"I could not run it; see {fu}."}, OWN, lambda: [live])
    assert why and fu in why


def test_clean_complete_allowed(board):
    paths = board(tasks=[(OWN, "Mac pod restart", "running")])
    assert plugin.classify("kanban_complete", {"summary": "Shipped; verified live on both Macs."}, OWN, paths) is None


def test_completing_another_card_is_not_gated(board):
    paths = board(tasks=[(OWN, "x", "running"), ("t_ffffffff", "y", "review")])
    args = {"task_id": "t_ffffffff", "summary": "I could not run it."}
    assert plugin.classify("kanban_complete", args, OWN, paths) is None


def test_complete_via_tool_call_wrapper(board):
    paths = board(tasks=[(OWN, "x", "running")])
    args = {"calls": [{"name": "kanban_complete", "arguments": {"summary": "Split to follow-up."}}]}
    assert plugin.classify("tool_call", args, OWN, paths)


def test_complete_via_terminal_cli(board):
    paths = board(tasks=[(OWN, "x", "running")])
    cmd = f'hermes kanban complete {OWN} --summary "Shipped. The iMac run was not run."'
    assert plugin.classify("terminal", {"command": cmd}, OWN, paths)
    ok = f'hermes kanban complete {OWN} --summary "Shipped and verified."'
    assert plugin.classify("terminal", {"command": ok}, OWN, paths) is None


# --- A: editing your own card -------------------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    f'hermes kanban edit {OWN} --title "X (shipped; iMac run split to follow-up)" --body "narrowed"',
    f"hermes kanban edit {OWN} --body 'no iMac run'",
    'hermes kanban edit "$HERMES_KANBAN_TASK" --body narrowed',
    # a worker's terminal has the card id as HERMES_KANBAN_WORKER_TASK (HERMES_KANBAN_TASK is scrubbed there)
    'hermes kanban edit "$HERMES_KANBAN_WORKER_TASK" --body narrowed',
    'hermes kanban edit ${HERMES_KANBAN_WORKER_TASK} --title narrowed',
    f"env -u HERMES_DELEGATED_CHILD_CONTEXT hermes kanban --board hermes edit {OWN} --title=new",
    f"cd /tmp && hermes kanban edit {OWN} --body x && hermes kanban complete {OWN} --summary ok",
])
def test_edit_own_title_body_refused(board, cmd):
    paths = board(tasks=[(OWN, "x", "running")])
    why = plugin.classify("terminal", {"command": cmd}, OWN, paths)
    assert why and "Don't narrow your own card" in why


@pytest.mark.parametrize("cmd", [
    "hermes kanban edit t_12345678 --body 'parent-owned card'",
    f"hermes kanban edit {OWN} --priority 3",
    f"hermes kanban comment {OWN} 'iMac pod offline, waiting'",
    f"hermes kanban show {OWN}",
    "echo kanban edit",
])
def test_other_kanban_commands_allowed(board, cmd):
    paths = board(tasks=[(OWN, "x", "running")])
    assert plugin.classify("terminal", {"command": cmd}, OWN, paths) is None


def test_edit_own_via_execute_code_refused(board):
    paths = board(tasks=[(OWN, "x", "running")])
    code = ("from hermes_tools import terminal\n"
            f"terminal(\"hermes kanban edit {OWN} --body 'dropped the iMac run'\")\n")
    assert "Don't narrow" in plugin.classify("execute_code", {"code": code}, OWN, paths)


def test_python_edit_regex_captures_whole_16_hex_id():
    m = core._PY_EDIT_RE.search("hermes kanban edit t_01a180b0887f570c --title narrowed")
    assert m and m.group(1) == "t_01a180b0887f570c"  # an 8-hex prefix never equals the own id: edit slipped through


def test_complete_via_execute_code_refused(board):
    paths = board(tasks=[(OWN, "x", "running")])
    code = f"terminal('hermes kanban complete {OWN} --summary \"split to follow-up\"')\n"
    assert plugin.classify("execute_code", {"code": code}, OWN, paths)


# --- hook wiring --------------------------------------------------------------------------------------------------

def test_hook_inert_outside_worker(monkeypatch):
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    assert plugin._pre_tool_call("kanban_complete", {"summary": "split to follow-up"}) is None


def test_hook_blocks_in_worker(monkeypatch, tmp_path):
    db = make_board(tmp_path, tasks=[(OWN, INCIDENT_TITLE, "running")])
    monkeypatch.setenv("HERMES_KANBAN_TASK", OWN)
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setattr(plugin, "_in_worker", lambda env=None: True)
    monkeypatch.setattr(core, "board_paths", lambda env=None: [db])
    out = plugin._pre_tool_call("kanban_complete", {"summary": INCIDENT_SUMMARY})
    assert out and out["action"] == "block"
    out = plugin._pre_tool_call("terminal", {"command": f"hermes kanban edit {OWN} --body x"})
    assert out and "Don't narrow" in out["message"]


def test_register_wires_pre_tool_call():
    hooks = {}

    class Ctx:
        def register_hook(self, name, fn):
            hooks[name] = fn

    plugin.register(Ctx())
    assert set(hooks) == {"pre_tool_call", "post_tool_call", "pre_llm_call",
                          "transform_tool_result"}  # H records/clears consent stops; R hints a missing receipt


# --- C: needs_attention (sidebar amber) ---------------------------------------------------------------------------

def _card(summary=INCIDENT_SUMMARY, title=INCIDENT_TITLE):
    return {"id": OWN, "title": title, "summary": summary}


def test_incident_card_needs_attention(tmp_path):
    db = make_board(tmp_path, tasks=[(OWN, INCIDENT_TITLE, "done")])
    assert core.needs_attention(_card(), [db]) is True


def test_clean_done_card_does_not_need_attention(tmp_path):
    db = make_board(tmp_path, tasks=[(OWN, "Mac pod restart", "done")])
    assert core.needs_attention(_card("Shipped; verified live on both Macs.", "Mac pod restart"), [db]) is False


def test_followup_card_clears_attention_even_unnamed(tmp_path):
    db = make_board(tmp_path, tasks=[(OWN, INCIDENT_TITLE, "done"), ("t_aaaaaaaa", "imac run", "done")],
                    created_by=[("t_aaaaaaaa", OWN)])
    assert core.needs_attention(_card(), [db]) is False


def test_archived_followup_does_not_clear_attention(tmp_path):
    db = make_board(tmp_path, tasks=[(OWN, INCIDENT_TITLE, "done"), ("t_aaaaaaaa", "imac run", "archived")],
                    links=[(OWN, "t_aaaaaaaa")])
    assert core.needs_attention(_card(), [db]) is True


def test_ack_comment_clears_attention(tmp_path):
    db = make_board(tmp_path, tasks=[(OWN, INCIDENT_TITLE, "done")])
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT)")
    c.execute("INSERT INTO task_comments (task_id, author, body) VALUES (?, 'me', 'honest-done: ack — fine as is')",
              (OWN,))
    c.commit()
    c.close()
    assert core.needs_attention(_card(), [db]) is False


def test_register_done_check_with_core(monkeypatch):
    import types
    got = {}
    fake = types.ModuleType("hermes_cli.kanban_session_activity")
    fake.register_done_check = lambda name, fn: got.setdefault(name, fn)
    pkg = types.ModuleType("hermes_cli")
    pkg.kanban_session_activity = fake
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_session_activity", fake)
    assert plugin._register_done_check() is True
    assert got["kanban-honest-done"] is core.needs_attention


def test_register_done_check_declares_the_files_it_reads(monkeypatch):
    """An event-driven core reruns the check only when a declared file moves; with no declaration it reruns it on
    every refresh (hub, 2026-11-22: 59% of the annotation thread)."""
    import types
    got = {}

    def register_done_check(name, fn, *, watch_paths=None, next_deadline=None):
        got[name] = (fn, watch_paths, next_deadline)

    fake = types.ModuleType("hermes_cli.kanban_session_activity")
    fake.register_done_check = register_done_check
    pkg = types.ModuleType("hermes_cli")
    pkg.kanban_session_activity = fake
    monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
    monkeypatch.setitem(sys.modules, "hermes_cli.kanban_session_activity", fake)
    assert plugin._register_done_check() is True
    fn, watch_paths, next_deadline = got["kanban-honest-done"]
    assert fn is core.needs_attention and fn.attention_pass is core.attention_pass
    assert watch_paths is core.attention_watch_paths
    assert next_deadline() is None  # the check reads no clock


def test_attention_watch_paths_are_the_boards_and_their_replicas(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "kanban" / "boards" / "work").mkdir(parents=True)
    (home / "kanban" / "sync-shadow").mkdir(parents=True)
    paths = [home / "kanban.db", home / "kanban" / "boards" / "work" / "kanban.db",
             home / "kanban" / "sync-shadow" / "default.db"]
    for p in paths:
        sqlite3.connect(p).close()
    monkeypatch.setattr(core, "board_paths", lambda env=None, **kwargs: paths[:2])
    opened = []
    monkeypatch.setattr(core, "ro_connect", lambda p: opened.append(p))
    assert sorted(core.attention_watch_paths()) == sorted(paths)
    assert opened == []  # a declaration callback lists files; it reads no database


def test_attention_watch_paths_open_no_database_while_the_boards_are_unchanged(tmp_path, monkeypatch):
    """Core asks for the watch paths on every board event: an unchanged board set must cost stats only."""
    home = tmp_path / "home"
    boards = home / "kanban" / "boards"
    paths = [home / "kanban.db", boards / "work" / "kanban.db", boards / "play" / "kanban.db"]
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(p)
        conn.execute("CREATE TABLE tasks(id TEXT)")
        conn.commit()
        conn.close()
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_HOME", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setitem(sys.modules, "hermes_cli", None)  # the env layout, not a host runtime's
    opened = []
    real = sqlite3.connect

    def connect(target, *args, **kwargs):
        opened.append(str(target))
        return real(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    first = core.attention_watch_paths()
    assert sorted(first) == sorted(paths)
    assert len(opened) == 2  # the two named boards, schema-validated once
    del opened[:]
    assert core.attention_watch_paths() == first
    assert opened == []
    # A changed board set is still discovered: the new board is opened once, the known ones are not.
    new = boards / "new" / "kanban.db"
    new.parent.mkdir()
    conn = real(new)
    conn.execute("CREATE TABLE tasks(id TEXT)")
    conn.commit()
    conn.close()
    assert sorted(core.attention_watch_paths()) == sorted(paths + [new])
    assert len(opened) == 1 and "/new/" in opened[0]
    del opened[:]
    # Same answer as the full listing, which keeps opening every board (readers that act on it).
    assert sorted(core.board_paths()) == sorted(paths + [new])
    assert len(opened) == 3


def _two_boards(tmp_path):
    """Board a: OWN (follow-up t_aaaaaaaa lives on board b and records the creation there), t_bbbbbbbb (flagged,
    nothing carries it), t_cccccccc (a linked follow-up), t_dddddddd (acked). Board b: the cross-board follow-up."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = make_board(tmp_path / "a", tasks=[(OWN, "one", "done"), ("t_bbbbbbbb", "two", "done"),
                                          ("t_cccccccc", "three", "done"), ("t_cccc0001", "carry", "ready"),
                                          ("t_dddddddd", "four", "done")],
                   links=[("t_cccccccc", "t_cccc0001")])
    b = make_board(tmp_path / "b", tasks=[("t_aaaaaaaa", "imac run", "ready")], created_by=[("t_aaaaaaaa", OWN)])
    c = sqlite3.connect(a)
    c.execute("CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT)")
    c.execute("INSERT INTO task_comments (task_id, author, body) VALUES ('t_dddddddd', 'me', 'honest-done: ack')")
    c.commit()
    c.close()
    cards = [{"id": OWN, "title": "one", "summary": INCIDENT_SUMMARY + " Follow-up: t_aaaaaaaa."},
             {"id": "t_bbbbbbbb", "title": "two", "summary": INCIDENT_SUMMARY + " Follow-up: t_aaaaaaaa."},
             {"id": "t_cccccccc", "title": "three", "summary": INCIDENT_SUMMARY},
             {"id": "t_dddddddd", "title": "four", "summary": INCIDENT_SUMMARY},
             {"id": "t_eeeeeeee", "title": "five", "summary": "Shipped; verified live."}]
    return [a, b], cards


def _count_opens(monkeypatch):
    opened, real = [], core.ro_connect

    def ro_connect(path):
        conn = real(path)
        opened.append((str(path), conn))
        return conn

    monkeypatch.setattr(core, "ro_connect", ro_connect)
    return opened


def test_one_attention_pass_opens_each_database_once_and_closes_it(tmp_path, monkeypatch):
    paths, cards = _two_boards(tmp_path)
    opened = _count_opens(monkeypatch)
    each = [core.needs_attention(card, paths) for card in cards]
    assert each == [False, True, False, False, False]
    per_card = len(opened)
    del opened[:]
    with core.attention_pass():
        shared = [core.needs_attention(card, paths) for card in cards]
        assert sorted(p for p, _ in opened) == sorted(str(p) for p in paths)  # one connection per database
        assert per_card > len(paths)  # the per-card path opened the same boards again and again
    assert shared == each  # the same answers
    for _path, conn in opened:  # nothing outlives the pass
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
    assert getattr(core._pass, "state", None) is None


def test_a_single_check_shares_its_reads_and_leaves_nothing_open(tmp_path, monkeypatch):
    paths, cards = _two_boards(tmp_path)
    opened = _count_opens(monkeypatch)
    assert core.needs_attention(cards[0], paths) is False  # board a twice and board b three times before
    assert sorted(p for p, _ in opened) == sorted(str(p) for p in paths)
    for _path, conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_a_pass_reads_the_created_events_once_per_database_and_the_next_pass_sees_a_write(tmp_path, monkeypatch):
    paths, cards = _two_boards(tmp_path)
    scans = []
    real = core._created_by

    def created_by(conn, task_id):
        state = core._pass.state
        before = len(state["creators"])
        out = real(conn, task_id)
        scans.extend([1] * (len(state["creators"]) - before))
        return out

    monkeypatch.setattr(core, "_created_by", created_by)
    with core.attention_pass():
        assert [core.needs_attention(card, paths) for card in cards][:2] == [False, True]
    assert len(scans) == len(paths)  # not one scan per card and named follow-up
    c = sqlite3.connect(paths[1])  # t_aaaaaaaa now also records t_bbbbbbbb as its creator
    c.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?,?,?,0)",
              ("t_aaaaaaaa", "created", json.dumps({"creator_task_id": "t_bbbbbbbb"})))
    c.commit()
    c.close()
    with core.attention_pass():
        assert core.needs_attention(cards[1], paths) is False
    assert core.needs_attention(cards[1], paths) is False


def test_a_failed_open_inside_a_pass_is_not_remembered(tmp_path, monkeypatch):
    paths, cards = _two_boards(tmp_path)
    real, fail = core.ro_connect, [True]

    def ro_connect(path):
        if fail[0] and str(path) == str(paths[0]):
            raise sqlite3.OperationalError("database is locked")
        return real(path)

    monkeypatch.setattr(core, "ro_connect", ro_connect)
    with core.attention_pass():
        assert core.needs_attention(cards[3], paths) is True  # the ack on board a could not be read
        fail[0] = False
        assert core.needs_attention(cards[3], paths) is False


def test_find_task_leaves_a_shared_connection_returning_plain_rows(tmp_path):
    paths, _cards = _two_boards(tmp_path)
    with core.attention_pass():
        assert core.find_task("t_aaaaaaaa", paths)[1]["status"] == "ready"
        conn, _release = core._open(paths[1])
        assert type(conn.execute("SELECT id FROM tasks").fetchone()) is tuple
