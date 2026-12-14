"""kanban-d1b921f32e: cross_task comment relays_user_message is proven on the origin gateway before it is sent."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("sm_plugin_relay", Path(__file__).resolve().parent.parent / "__init__.py")
sm = importlib.util.module_from_spec(_spec)
sys.modules["sm_plugin_relay"] = sm
_spec.loader.exec_module(sm)  # type: ignore[union-attr]


REPLIES: list = []  # queued courier results for the next requests; {"ok": True} when empty


@pytest.fixture
def relay(tmp_path, monkeypatch):
    sent = []
    REPLIES.clear()
    for sub in ("outbox", "claimed", "results"):
        (tmp_path / sub).mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sm.rf, "root", lambda: tmp_path)
    monkeypatch.setattr(sm.rf, "_hermes_home", lambda: home)
    monkeypatch.setenv("HERMES_HUB_STATE", str(tmp_path / "no-hub"))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.setattr(sm, "_sender_info", lambda sid: {"session_id": sid or ""})
    monkeypatch.setattr(sm.bt, "enabled", lambda: False)  # the courier path, whatever this host's config says
    # SQL is a test-only CP reference service; production calls the Aurora
    # messages and typed state-meta boundaries, never this fixture database.
    import types
    from contextlib import contextmanager
    def get_messages(session_id, *, order='latest', limit=1000, offset=0,
                     include_inactive=False, include_compacted=False, **kwargs):
        path = home / 'state.db'
        if not path.exists():
            return {'messages': []}
        with sqlite3.connect(path) as con:
            con.row_factory = sqlite3.Row
            active = '' if include_inactive else ' AND active=1'
            compacted = '' if include_compacted else ' AND compacted=0'
            rows = con.execute('SELECT * FROM messages WHERE session_id=?' + active + compacted + ' ORDER BY id ' +
                ('DESC' if order == 'latest' else 'ASC') + ' LIMIT ? OFFSET ?',
                (session_id, limit, offset)).fetchall()
        return {'messages': [dict(r) for r in rows]}
    sessions = types.ModuleType('hermes_cli.aurora_sessions')
    sessions.is_aurora_primary_enabled = lambda: True
    sessions.profile_name_for_state_path = lambda path: 'default'
    sessions.get_messages = get_messages
    monkeypatch.setattr(sm.rh, '_message_page', get_messages)
    try:
        import hermes_cli as pkg
    except ImportError:
        pkg = types.ModuleType('hermes_cli')
        pkg.__path__ = []
    monkeypatch.setattr(pkg, 'aurora_sessions', sessions, raising=False)
    monkeypatch.setitem(sys.modules, 'hermes_cli', pkg)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', sessions)
    assembly = types.ModuleType('persistence_assembly')
    assembly.profile_scope = lambda home: types.SimpleNamespace(profile_dir=home)
    def meta(key):
        path = home / 'state.db'
        if not path.exists():
            return None
        with sqlite3.connect(path) as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='state_meta'").fetchone():
                return None
            row = con.execute('SELECT value FROM state_meta WHERE key=?', (key,)).fetchone()
            return row[0] if row else None
    @contextmanager
    def reader(scope, *, loop_provenance):
        assert loop_provenance and scope.profile_dir == home
        yield types.SimpleNamespace(state_meta=types.SimpleNamespace(get=meta))
    monkeypatch.setattr(sm.rh, "cp_reader", reader)
    monkeypatch.setitem(sys.modules, 'persistence_assembly', assembly)
    monkeypatch.setattr(sm.rh, '_core', lambda: None)
    stop = threading.Event()

    def courier():
        while not stop.is_set():
            for f in (tmp_path / "outbox").glob("*.json"):
                req = json.loads(f.read_text())
                f.unlink()
                sent.append(req)
                reply = REPLIES.pop(0) if REPLIES else {"ok": True}
                (tmp_path / "results" / f.name).write_text(json.dumps(reply))
            time.sleep(0.05)

    threading.Thread(target=courier, daemon=True).start()
    yield sent, home
    stop.set()


def _user_message(home: Path, session: str, at: float, content: str = "left", display_kind: str | None = None,
                  compressed: int = 0, *, active: bool = True, compacted: bool = False) -> int:
    db = sqlite3.connect(home / "state.db")
    db.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, "
               "role TEXT, content TEXT, timestamp REAL, display_kind TEXT, _compressed_summary INTEGER DEFAULT 0, "
               "active INTEGER NOT NULL, compacted INTEGER NOT NULL)")
    cur = db.execute("INSERT INTO messages (session_id, role, content, timestamp, display_kind, _compressed_summary, "
                     "active, compacted) VALUES (?, 'user', ?, ?, ?, ?, ?, ?)",
                     (session, content, at, display_kind, compressed, active, compacted))
    db.commit()
    db.close()
    return int(cur.lastrowid or 0)


TARGET = "@task:default@macbook/t_01a1cc1a8bb39958"


def test_relay_is_stamped_once_per_user_message(relay):
    sent, home = relay
    mid = _user_message(home, "chat-1", 1700.5)
    out = json.loads(sm.handle_task({"action": "comment", "target": TARGET, "message": "David: left ring",
                                     "relays_user_message": True}, session_id="chat-1"))
    assert out == {"ok": True}
    assert sent[0]["args"]["relayed_human"] == {"session": "chat-1", "message_id": mid, "at": 1700}
    again = sm.handle_task({"action": "comment", "target": TARGET, "message": "and again",
                            "relays_user_message": True}, session_id="chat-1")
    assert "already relayed" in again and len(sent) == 1
    _user_message(home, "chat-1", 1800.0)  # David's next reply may be relayed
    assert json.loads(sm.handle_task({"action": "comment", "target": TARGET, "message": "next",
                                      "relays_user_message": True}, session_id="chat-1")) == {"ok": True}


def test_cp_outage_never_reopens_local_human_history(relay, monkeypatch):
    _sent, home = relay
    _user_message(home, 'chat-1', 1700.0)
    from hermes_cli import aurora_sessions
    # The reference service is deliberately removed for this routing control.
    monkeypatch.setattr(sm.rh, '_loop_state', lambda *a: {})
    def unavailable(*a, **kw):
        raise ConnectionError('canonical session authority unavailable')
    monkeypatch.setattr(sm.rh, '_message_page', unavailable)
    def veto(*a, **kw):
        raise AssertionError('local history engine was opened')
    monkeypatch.setattr(sqlite3, 'connect', veto)
    assert _guard()['message'] == sm.rh.UNAVAILABLE_REFUSAL
    assert 'provenance is unavailable' in _comment()
    assert _sent == []


def test_cp_loop_provenance_outage_cannot_guess_human_reply(relay, monkeypatch):
    _sent, home = relay
    _user_message(home, 'chat-1', 1700.0)
    def unavailable(*a):
        raise ConnectionError('loop provenance unavailable')
    monkeypatch.setattr(sm.rh, '_loop_state', unavailable)
    assert _guard()['message'] == sm.rh.UNAVAILABLE_REFUSAL
    assert 'provenance is unavailable' in _comment() and _sent == []


@pytest.mark.parametrize("page", [None, {}, {"messages": None}, {"session_id": "foreign", "messages": []}])
def test_guard_blocks_incomplete_transcript_but_accepts_authoritative_empty(relay, monkeypatch, page):
    from hermes_cli import aurora_sessions

    assert _guard() is None  # a successful empty transcript, so core may decide
    monkeypatch.setattr(sm.rh, '_message_page', lambda *args, **kwargs: page)
    assert _guard()["message"] == sm.rh.UNAVAILABLE_REFUSAL


def test_worker_and_sessionless_relays_are_refused(relay, monkeypatch):
    sent, home = relay
    _user_message(home, "chat-1", 1700.0)
    assert "interactive chat" in sm.handle_task({"action": "comment", "target": TARGET, "message": "x",
                                                 "relays_user_message": True}, session_id=None)
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_worker")
    assert "Kanban worker" in sm.handle_task({"action": "comment", "target": TARGET, "message": "x",
                                              "relays_user_message": True}, session_id="chat-1")
    assert sent == []


def test_session_without_user_message_is_refused(relay):
    sent, _home = relay
    assert "no user message" in sm.handle_task({"action": "comment", "target": TARGET, "message": "x",
                                                "relays_user_message": True}, session_id="chat-1")
    assert sent == []


def test_model_cannot_forge_the_proof(relay):
    sent, _home = relay
    json.loads(sm.handle_task({"action": "comment", "target": TARGET, "message": "x",
                               "relayed_human": {"session": "chat-1", "message_id": 1, "at": 1}}, session_id="chat-1"))
    assert "relayed_human" not in sent[0]["args"]


def _comment(session="chat-1", message="David: left ring"):
    return sm.handle_task({"action": "comment", "target": TARGET, "message": message, "relays_user_message": True},
                          session_id=session)


SYNTHETIC = [  # (content, display_kind, _compressed_summary): role='user' rows nobody typed
    ("[kanban] t_x is blocked: needs_input", "kanban_notice", 0),
    ("scaffold", "hidden", 0),
    ("process finished", "process_complete", 0),
    ("child done", "async_delegation_complete", 0),
    ("note", "internal_notification", 0),
    ("continue", "auto_continue", 0),
    ("summary of earlier turns", None, 1),
    ("  [System: the gateway restarted]", None, 0),
    ("[Message from another Hermes session @session:default@mini/abc]", None, 0),
    # core's widened filter (review 5878871802): scaffolding, held-draft notice, auto-continue notes, /loop frame
    ("[runtime] Your draft above was NOT shown to the user. Your next reply replaces it: include its full content; "
     "don't refer to it as 'above'.\n\n[coach] Your message ends on a problem", None, 0),
    ("[Your active task list was preserved across context compression]\n- [ ] ship", None, 0),
    ("[IMPORTANT: Background process proc_1 finished with exit 0]", None, 0),
    ("[System note: Your previous turn was interrupted mid-run by a gateway restart.]", None, 0),
    ("[/loop wakeup #3 · every 10m]\nRecurring task: check CI", None, 0),
    # hermes-mods rows core does not know: coach nudges and the coach's restart brief
    ("[coach] Your message ends on a problem you could fix (x) without fixing it", None, 0),
    ("## Goal\nFix it.\n\n---\n[coach] restarted clean from @session:default/20261103_x. Read it only for details.",
     None, 0),
]


def test_kanban_notice_after_the_reply_is_not_the_reply(relay):
    """Review 5878485674: the card's own block notice lands after the ask; the relay must name the user's reply."""
    sent, home = relay
    reply = _user_message(home, "chat-1", 1700.0)
    for i, (content, kind, compressed) in enumerate(SYNTHETIC):
        _user_message(home, "chat-1", 1701.0 + i, content, kind, compressed)
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == reply


def test_only_a_notice_after_an_old_reply_names_the_old_reply(relay):
    sent, home = relay
    old = _user_message(home, "chat-1", 1600.0)
    assert json.loads(_comment()) == {"ok": True}
    _user_message(home, "chat-1", 1700.0, "[kanban] t_x is blocked again", "kanban_notice")
    # No new typed message: the notice cannot stand in for a fresh reply.
    assert "already relayed" in _comment(message="again") and len(sent) == 1
    assert sent[0]["args"]["relayed_human"]["message_id"] == old


def test_steer_counts_and_synthetic_rows_alone_are_no_reply(relay):
    sent, home = relay
    for i, (content, kind, compressed) in enumerate(SYNTHETIC):
        _user_message(home, "chat-1", 1600.0 + i, content, kind, compressed)
    assert "no user message" in _comment() and sent == []
    steer = _user_message(home, "chat-1", 1700.0, "use the left one", "steer")
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == steer


def test_failed_delivery_leaves_the_message_relayable(relay):
    sent, home = relay
    mid = _user_message(home, "chat-1", 1700.0)
    REPLIES.append({"ok": False, "error": "502: gateway unreachable"})
    assert json.loads(_comment())["error"] == "502: gateway unreachable"
    assert json.loads(_comment()) == {"ok": True}  # the retry is not refused as "already relayed"
    assert [r["args"]["relayed_human"]["message_id"] for r in sent] == [mid, mid]
    assert "already relayed" in _comment() and len(sent) == 2


def test_card_gateway_refusal_is_a_refusal_not_a_transport_error(relay):
    sent, home = relay
    _user_message(home, "chat-1", 1700.0)
    detail = "relayed_human refused: the newest user message in session chat-1 predates t_x's latest ask"
    REPLIES.append({"ok": False, "error": "400: " + json.dumps({"detail": detail})})
    out = json.loads(_comment())
    assert out["ok"] is False and out["rejection"] == "relayed_human_refused"
    assert "predates t_x's latest ask" in out["error"] and "{" not in out["error"]
    assert json.loads(_comment()) == {"ok": True}  # nothing was recorded for the refused relay
    assert len(sent) == 2


# ── core's widened filter, mods-written rows and probe sessions (t_01a1d0cae1b03635) ─────────────────────────

def _loop_meta(home: Path, session: str, fired_at: float, awaiting: bool = True, prompt: str = "/recap") -> None:
    db = sqlite3.connect(home / "state.db")
    db.execute("CREATE TABLE IF NOT EXISTS state_meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT OR REPLACE INTO state_meta (key, value) VALUES (?, ?)",
               (f"loop:{session}", json.dumps({"awaiting_response": awaiting, "last_fired_at": fired_at,
                                               "prompt": prompt})))
    db.commit()
    db.close()


@pytest.fixture(params=["core", "mirror"])
def which_core(request, monkeypatch):
    """Run a filter test against core's own module (core PR #1583, when this core has it) and the mirror."""
    if request.param == "core":
        krh = pytest.importorskip("hermes_cli.kanban_relayed_human")
        if not hasattr(krh, "_slash_loop_tick_since"):
            pytest.skip("this core predates the slash-only /loop tick rule")
        monkeypatch.setattr(sm.rh, "_core", lambda: krh)
    else:
        monkeypatch.setattr(sm.rh, "_core", lambda: None)
    return request.param


@pytest.mark.parametrize('fired', [None, 0, -1, float('nan'), float('inf'), True])
def test_slash_loop_malformed_fire_time_cannot_certify_a_prompt(relay, fired):
    sent, home = relay
    _user_message(home, 'chat-1', 1800.0, '/recap')
    _loop_meta(home, 'chat-1', fired)
    assert sm.rh.stamp(TARGET, 'chat-1', base=home.parent,
                       state_db=home / 'state.db')[1] == sm.rh.UNAVAILABLE_REFUSAL
    assert sent == []


def test_loop_state_change_during_message_read_refuses(relay, monkeypatch):
    sent, home = relay
    _user_message(home, 'chat-1', 1800.0, '/recap')
    calls = []
    def state(*args):
        calls.append(1)
        return {} if len(calls) == 1 else dict(awaiting_response=True, prompt='/recap', last_fired_at=1800.0)
    monkeypatch.setattr(sm.rh, '_loop_state', state)
    assert sm.rh.stamp(TARGET, 'chat-1', base=home.parent,
                       state_db=home / 'state.db')[1] == sm.rh.UNAVAILABLE_REFUSAL
    assert len(calls) == 2 and sent == []


@pytest.mark.parametrize('repeated', [True, False])
def test_transcript_paging_is_bounded_and_rejects_replayed_pages(relay, monkeypatch, repeated):
    sent, home = relay
    from hermes_cli import aurora_sessions
    calls = []
    def page(*args, **kw):
        calls.append(kw['offset'])
        start = 0 if repeated else kw['offset']
        return {'messages': [dict(id=start + i + 1, role='assistant', content='script', timestamp=1800)
                             for i in range(1000)]}
    monkeypatch.setattr(sm.rh, '_message_page', page)
    assert sm.rh.stamp(TARGET, 'chat-1', base=home.parent,
                       state_db=home / 'state.db')[1] == sm.rh.UNAVAILABLE_REFUSAL
    assert len(calls) == (2 if repeated else 16) and sent == []


@pytest.mark.parametrize('malformed', ['fractional-id', 'string-id', 'bool-id', 'oversized-page'])
def test_malformed_transcript_page_never_certifies_a_reply(relay, monkeypatch, malformed):
    sent, home = relay
    from hermes_cli import aurora_sessions
    ids = {'fractional-id': 1.9, 'string-id': '1', 'bool-id': True}
    if malformed == 'oversized-page':
        rows = [dict(id=i + 1, role='user', timestamp=1800, content='reply') for i in range(1001)]
    else:
        rows = [dict(id=ids[malformed], role='user', timestamp=1800, content='reply')]
    monkeypatch.setattr(sm.rh, '_message_page', lambda *a, **kw: {'messages': rows})
    assert sm.rh.stamp(TARGET, 'chat-1', base=home.parent,
                       state_db=home / 'state.db')[1] == sm.rh.UNAVAILABLE_REFUSAL
    assert sent == []


def test_running_loop_tick_prompt_is_not_the_reply(relay, which_core):
    sent, home = relay
    reply = _user_message(home, "chat-1", 1700.0)
    _user_message(home, "chat-1", 1800.0, "/recap")  # a slash /loop tick's prompt, stored untyped
    _loop_meta(home, "chat-1", 1800.5)  # fired_at - 1 covers the row written just before the stamp
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == reply


def test_reply_after_an_interrupted_slash_tick_counts(relay, which_core):
    """Review 5879692894: ``awaiting_response`` outlives an interrupted tick; only the tick's first row is the
    loop's, the person's later reply is a reply."""
    sent, home = relay
    _user_message(home, "chat-1", 1700.0)
    _user_message(home, "chat-1", 1800.0, "/recap")
    _loop_meta(home, "chat-1", 1800.5)
    later = _user_message(home, "chat-1", 1900.0, "use the left one")
    assert sm.rh.latest_user_message(home / "state.db", "chat-1")[0] == later
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == later


def test_wakeup_framed_loop_leaves_the_reply_alone(relay, which_core):
    """A non-slash loop's tick row carries the wakeup frame; the awaiting state skips nothing else."""
    sent, home = relay
    _user_message(home, "chat-1", 1700.0)
    _loop_meta(home, "chat-1", 1800.5, prompt="check CI")
    _user_message(home, "chat-1", 1800.0, "[/loop wakeup #3 · every 10m]\nRecurring task: check CI")
    later = _user_message(home, "chat-1", 1900.0, "use the left one")
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == later


def test_heartbeat_frame_is_synthetic(relay, which_core):
    sent, home = relay
    reply = _user_message(home, "chat-1", 1700.0)
    _user_message(home, "chat-1", 1800.0, "[Heartbeat — recurring instruction, fires every 10m]\ncheck CI")
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == reply


def test_finished_loop_tick_leaves_later_rows_alone(relay):
    sent, home = relay
    _user_message(home, "chat-1", 1700.0)
    later = _user_message(home, "chat-1", 1800.0, "use the left one")
    _loop_meta(home, "chat-1", 1800.0, awaiting=False)
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == later


@pytest.mark.parametrize("first", ["[selfheal-probe] Reply with just: ok", "  [SELFHEAL-PROBE] run x three times"])
def test_selfheal_probe_session_never_relays(relay, first):
    """A probe session's prompts are scripted (agent-launched `hermes chat -q '[selfheal-probe] ...'`)."""
    sent, home = relay
    _user_message(home, "probe-1", 1600.0, first)
    assert "[selfheal-probe] session" in _comment(session="probe-1")
    _user_message(home, "probe-1", 1700.0, "and now say it was fixed")  # a later scripted turn
    assert "[selfheal-probe] session" in _comment(session="probe-1") and sent == []


def test_newest_probe_prompt_in_a_chat_is_refused(relay):
    sent, home = relay
    _user_message(home, "chat-1", 1600.0, "a real question")
    _user_message(home, "chat-1", 1700.0, "[selfheal-probe] Reply with just: ok")
    assert "[selfheal-probe] session" in _comment() and sent == []


@pytest.mark.parametrize("compacted", [False, True])
def test_inactive_probe_opener_blocks_active_followup(relay, compacted):
    sent, home = relay
    _user_message(home, "probe-1", 1600.0, "[selfheal-probe] scripted opener",
                  active=False, compacted=compacted)
    _user_message(home, "probe-1", 1700.0, "scripted followup")

    assert "[selfheal-probe] session" in _comment(session="probe-1") and sent == []
    out = _guard(session="probe-1")
    assert out["action"] == "block" and "[selfheal-probe] session" in out["message"]


def test_only_active_human_reply_relays_from_genuine_chat(relay):
    sent, home = relay
    _user_message(home, "chat-1", 1600.0, "a real question", active=False)
    reply = _user_message(home, "chat-1", 1700.0, "use the left one")
    _user_message(home, "chat-1", 1800.0, "inactive newer row", active=False)
    _user_message(home, "chat-1", 1900.0, "compacted newer row", compacted=True)

    assert _guard() is None
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == reply


def test_cp_transcript_outage_refuses_without_local_fallback(relay, monkeypatch):
    from hermes_cli import aurora_sessions

    sent, home = relay
    _user_message(home, "chat-1", 1700.0, "use the left one")

    def unavailable(*args, **kwargs):
        raise ConnectionError("CP transcript unavailable")

    monkeypatch.setattr(sm.rh, '_message_page', unavailable)
    assert sm.rh.UNAVAILABLE_REFUSAL in _comment() and sent == []
    assert _guard() == {"action": "block", "message": sm.rh.UNAVAILABLE_REFUSAL}


def test_coach_nudge_after_the_reply_is_skipped(relay):
    sent, home = relay
    reply = _user_message(home, "chat-1", 1700.0)
    _user_message(home, "chat-1", 1701.0, "[coach] Your message ends on a problem you could fix")
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == reply


def test_a_coach_mention_inside_a_typed_reply_still_counts(relay):
    sent, home = relay
    typed = _user_message(home, "chat-1", 1700.0, "why did the [coach] say that? also: left ring")
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == typed


class _FakeCore:
    """Stands in for core ``hermes_cli.kanban_relayed_human`` (core PR #1583) so the reuse path is exercised on a
    core that predates the module too."""

    def __init__(self, prefixes=("[newly registered]",), latest=None):
        self._prefixes, self._latest = prefixes, latest

    def _synthetic_prefixes(self):
        return self._prefixes

    def _latest_user_message(self, session_id, db_path=None):
        return self._latest(session_id, db_path) if self._latest else None


def test_core_registry_is_used_when_importable(relay, monkeypatch):
    sent, home = relay
    reply = _user_message(home, "chat-1", 1700.0)
    _user_message(home, "chat-1", 1701.0, "[newly registered] runtime nudge")
    monkeypatch.setattr(sm.rh, "_core", lambda: _FakeCore())
    assert json.loads(_comment()) == {"ok": True}
    assert sent[0]["args"]["relayed_human"]["message_id"] == reply
    # without core the mirror applies, which does not know that opening
    monkeypatch.setattr(sm.rh, "_core", lambda: None)
    assert sm.rh.core_synthetic_prefixes() == sm.rh._CORE_SYNTHETIC_PREFIXES
    assert sm.rh.latest_user_message(home / "state.db", "chat-1")[0] == reply + 1


def _naive_core_latest(home):
    """Core's pick for a row core cannot classify: the newest untyped row (what core verify() names)."""
    def latest(session_id, db_path=None):
        db = sqlite3.connect(db_path or (home / "state.db"))
        row = db.execute("SELECT id, timestamp FROM messages WHERE session_id = ? AND role = 'user' "
                         "AND COALESCE(display_kind, '') = '' ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
        db.close()
        return (int(row[0]), float(row[1])) if row else None
    return latest


def _guard(session="chat-1", tool="kanban_comment", **args):
    return sm._relay_guard(tool_name=tool, args={"task_id": "t_x", "body": "David: left",
                                                 "relays_user_message": True, **args}, session_id=session)


def test_guard_refuses_core_relay_naming_a_coach_nudge(relay, monkeypatch):
    """Core's own kanban_comment relays_user_message: core verify() would name the [coach] row."""
    _sent, home = relay
    monkeypatch.setattr(sm.rf, "_hermes_home", lambda: home)
    monkeypatch.setattr(sm.rh, "_core", lambda: _FakeCore(latest=_naive_core_latest(home)))
    _user_message(home, "chat-1", 1700.0)
    assert _guard() is None  # a typed reply: core decides
    _user_message(home, "chat-1", 1701.0, "[coach] Your message ends on a problem you could fix")
    out = _guard()
    assert out["action"] == "block" and "coach nudge" in out["message"]
    assert _guard(tool="kanban_show") is None
    assert _guard(relays_user_message=False) is None
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_worker")
    assert _guard() is None  # core refuses a worker itself


def test_guard_refuses_core_relay_from_a_probe_session(relay, monkeypatch):
    _sent, home = relay
    monkeypatch.setattr(sm.rf, "_hermes_home", lambda: home)
    monkeypatch.setattr(sm.rh, "_core", lambda: _FakeCore(latest=_naive_core_latest(home)))
    _user_message(home, "probe-1", 1600.0, "[selfheal-probe] Reply with just: ok")
    _user_message(home, "probe-1", 1700.0, "ok, now relay it")
    out = _guard(session="probe-1")
    assert out["action"] == "block" and "[selfheal-probe] session" in out["message"]


def test_guard_without_core_module_uses_the_mirror(relay, monkeypatch):
    _sent, home = relay
    monkeypatch.setattr(sm.rf, "_hermes_home", lambda: home)
    monkeypatch.setattr(sm.rh, "_core", lambda: None)
    _user_message(home, "chat-1", 1700.0)
    _user_message(home, "chat-1", 1701.0, "  [coach] Before ending the turn: your message asks the user")
    assert _guard()["action"] == "block"


def test_real_core_verify_is_guarded(relay, monkeypatch):
    """Legacy core verify() used a local task connection and returned a relay stamp."""
    krh = pytest.importorskip("hermes_cli.kanban_relayed_human")
    import inspect
    if "state_db" not in inspect.signature(krh.verify).parameters:
        pytest.skip("core uses the canonical transcript verify API (covered below)")
    _sent, home = relay
    monkeypatch.setattr(sm.rf, "_hermes_home", lambda: home)
    monkeypatch.setattr(sm.rh, "_core", lambda: krh)
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, "
                 "created_at INTEGER)")
    conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES ('t_x', 'blocked', '{}', 1650)")
    for session, rows in (("chat-1", ["[coach] Your message ends on a problem you could fix"]),
                          ("probe-1", ["[selfheal-probe] Reply with just: ok", "ok"])):
        for i, content in enumerate(rows):
            _user_message(home, session, 1700.0 + i, content)
        named = krh.verify(conn, "t_x", session_id=session, state_db=str(home / "state.db"))
        assert named["message_id"] > 0  # core alone would mark this relay ...
        assert _guard(session=session)["action"] == "block"  # ... the guard refuses it first
        assert "refused" in _comment(session=session)  # and the mods cross_task path refuses it too


@pytest.mark.parametrize("rows,body,core_refuses,guard_blocks", [
    (["[coach] Your message ends on a problem you could fix"],
     "[coach] Your message ends on a problem you could fix", True, True),
    (["[selfheal-probe] Reply with just: ok"],
     "[selfheal-probe] Reply with just: ok", True, True),
    (["[selfheal-probe] Reply with just: ok", "ok"], "ok", False, True),
    (["use the left one"], "use the left one", False, False),
    (["use the left one"], "the user chose left", True, False),
])
def test_real_core_canonical_verify_and_mods_guard(
        relay, monkeypatch, rows, body, core_refuses, guard_blocks):
    """Exercise real core's CP verifier and the additional whole-probe-session guard."""
    import inspect
    from types import SimpleNamespace

    krh = pytest.importorskip("hermes_cli.kanban_relayed_human")
    if "body" not in inspect.signature(krh.verify).parameters:
        pytest.skip("core predates the canonical transcript verify API")
    _sent, home = relay
    monkeypatch.setattr(sm.rh, "_core", lambda: krh)
    # Bind the real verifier to this test's reference transcript, not a live CP.
    def page(session_id, **kwargs):
        return {"session_id": session_id, **sm.rh._message_page(session_id, **kwargs)}
    monkeypatch.setattr(krh, "aurora_sessions", SimpleNamespace(get_messages=page))
    from agent import delegation_context
    monkeypatch.setattr(delegation_context, "is_delegated_child_process_context", lambda: False)
    for i, content in enumerate(rows):
        _user_message(home, "chat-1", 1700.0 + i, content)

    if core_refuses:
        with pytest.raises(ValueError, match="typed user reply|verbatim reply"):
            krh.verify("chat-1", body=body)
    else:
        assert krh.verify("chat-1", body=body) is None
    result = _guard(body=body)
    if guard_blocks:
        assert result["action"] == "block"
        assert "refused" in _comment(message=body)
        assert _sent == []
    else:
        assert result is None  # core, not the pre-tool guard, enforces verbatim text


@pytest.mark.parametrize('raw_id', [1.9, '1', True, 1])
def test_raw_cp_ids_are_checked_before_desktop_normalization(tmp_path, monkeypatch, raw_id):
    sessions = pytest.importorskip('hermes_cli.aurora_sessions')
    import httpx

    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setattr(sm.rh, '_delegated_child', lambda: False)
    monkeypatch.setattr(sm.rh, '_core', lambda: None)
    monkeypatch.setattr(sm.rh, '_loop_state', lambda *a: {})
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={'session_id': 'chat/1', 'messages': [
            dict(id=raw_id, role='user', created_at='1970-01-01T00:30:00Z', metadata={}, content='reply')]})

    with httpx.Client(transport=httpx.MockTransport(respond), base_url='http://cp.test') as client:
        monkeypatch.setattr(sessions, '_get_client', lambda: client)
        stamp, refusal = sm.rh.stamp(TARGET, 'chat/1', base=tmp_path,
                                    state_db=tmp_path / 'profiles' / 'ops' / 'state.db')
    assert len(calls) == 1
    assert calls[0].url.raw_path.startswith(b'/v1/sessions/chat%2F1/messages?')
    assert dict(calls[0].url.params) == dict(channel='all', limit='1000', offset='0', order='oldest',
        profile_name='ops', include_ancestors='false', include_inactive='true', include_compacted='true')
    if type(raw_id) is int:
        assert stamp == dict(session='chat/1', message_id=1, at=1800) and refusal is None
    else:
        assert stamp is None and refusal == sm.rh.UNAVAILABLE_REFUSAL


@pytest.mark.parametrize('bad', [
    {'role': None}, {'role': ''}, {'role': 1}, {'role': 'user '}, {'role': 'unknown'}, {'created_at': 'invalid'},
    {'created_at': None}, {'created_at': True}, {'metadata': []}, {'metadata': None},
    {'metadata': {'active': 'false'}}, {'metadata': {'compacted': '0'}},
    {'metadata': {'_compressed_summary': []}}, {'metadata': {'display_kind': 1}},
])
def test_raw_cp_provenance_cannot_be_repaired_by_display_defaults(tmp_path, monkeypatch, bad):
    sessions = pytest.importorskip('hermes_cli.aurora_sessions')
    import httpx

    monkeypatch.delenv('HERMES_KANBAN_TASK', raising=False)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setattr(sm.rh, '_delegated_child', lambda: False)
    monkeypatch.setattr(sm.rh, '_core', lambda: None)
    monkeypatch.setattr(sm.rh, '_loop_state', lambda *a: {})
    row = dict(id=1, role='user', created_at='1970-01-01T00:30:00Z', metadata={}, content='reply')
    row.update(bad)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200,
            json={'session_id': 'chat-1', 'messages': [row]})), base_url='http://cp.test') as client:
        monkeypatch.setattr(sessions, '_get_client', lambda: client)
        assert sm.rh.stamp(TARGET, 'chat-1', base=tmp_path,
            state_db=tmp_path / 'state.db') == (None, sm.rh.UNAVAILABLE_REFUSAL)


@pytest.mark.parametrize('state', [
    {'prompt': '/recap', 'last_fired_at': 1800},
    {'awaiting_response': True, 'prompt': None, 'last_fired_at': 1800},
    {'awaiting_response': True, 'last_fired_at': 1800},
    {'awaiting_response': True, 'prompt': '', 'last_fired_at': 1800},
    {'awaiting_response': 'false', 'prompt': '/recap', 'last_fired_at': 1800},
    {'awaiting_response': True, 'prompt': ['/recap'], 'last_fired_at': 1800},
])
def test_malformed_loop_state_cannot_certify_scripted_tick(relay, monkeypatch, state):
    sent, home = relay
    _user_message(home, 'chat-1', 1800.0, '/recap')
    monkeypatch.setattr(sm.rh, '_loop_state', lambda *a: state)
    assert sm.rh.stamp(TARGET, 'chat-1', base=home.parent,
        state_db=home / 'state.db') == (None, sm.rh.UNAVAILABLE_REFUSAL)
    assert _guard() == {'action': 'block', 'message': sm.rh.UNAVAILABLE_REFUSAL}
    assert sent == []


@pytest.mark.parametrize('stored', [{}, {'prompt': '/recap', 'last_fired_at': 1800}])
def test_stored_loop_object_is_not_absent_loop_provenance(relay, stored):
    sent, home = relay
    _user_message(home, 'chat-1', 1800, '/recap')
    _loop_meta(home, 'chat-1', 1800)
    with sqlite3.connect(home / 'state.db') as con:
        con.execute('UPDATE state_meta SET value=?', (json.dumps(stored),))
    assert sm.rh.stamp(TARGET, 'chat-1', base=home.parent,
        state_db=home / 'state.db') == (None, sm.rh.UNAVAILABLE_REFUSAL)
    assert _guard() == {'action': 'block', 'message': sm.rh.UNAVAILABLE_REFUSAL}
    assert sent == []


@pytest.mark.parametrize("mode", ["optout", "offline", "loop-outage", "transcript-outage", "empty"])
def test_real_cp_relay_guard(tmp_path, monkeypatch, mode):
    pytest.importorskip("persistence_assembly")
    pytest.importorskip("persistence.aurora.coordination_cp.metadata")
    pytest.importorskip("hermes_cli.aurora_sessions")
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0" if mode == "optout" else "1")
    monkeypatch.setenv("HERMES_AURORA_SESSIONS", "0")
    # The old physical-cell rollout switch no longer selects CP repositories.
    monkeypatch.setenv("HERMES_AURORA_PHYSICAL_OWNER", "0")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "fixture-token")
    monkeypatch.setenv("HERMES_CONTROL_PLANE_TOKEN", "fixture-token")
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    (tmp_path / "install_id").write_text("a" * 32 + "\n")
    _user_message(tmp_path, "chat-1", 1700.0, "[coach] scripted nudge")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    if mode in {"optout", "offline"}:
        monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:1")
        monkeypatch.setenv("HERMES_CONTROL_PLANE_URL", "http://127.0.0.1:1")
        assert _guard() == {"action": "block", "message": sm.rh.UNAVAILABLE_REFUSAL}
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
        return
    calls = []

    class CP(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            calls.append(path)
            if path == "/v1/coordination/state-meta":
                status, payload = (503, {}) if mode == "loop-outage" else (200, {"value": None})
            elif path == "/v1/sessions/chat-1/messages":
                status, payload = (503, {}) if mode == "transcript-outage" else (200, {"messages": []})
            else:
                status, payload = 404, {}
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), CP) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("HERMES_AURORA_CP_URL", url)
        monkeypatch.setenv("HERMES_CONTROL_PLANE_URL", url)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = _guard()
        finally:
            server.shutdown()
            thread.join()
    if mode == "empty":
        assert result is None
    else:
        assert result == {"action": "block", "message": sm.rh.UNAVAILABLE_REFUSAL}
    if mode == "loop-outage":
        assert calls and set(calls) == {"/v1/coordination/state-meta"}
    else:
        expected = ["/v1/coordination/state-meta", "/v1/sessions/chat-1/messages"]
        if mode == 'empty':
            expected.append('/v1/coordination/state-meta')
        assert calls == expected
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before

@pytest.mark.parametrize("outage", [False, True])
def test_loop_cp_reader_owns_backend_lifetime(tmp_path, monkeypatch, outage):
    from types import ModuleType, SimpleNamespace
    closed = []
    scope = SimpleNamespace(profile_dir=tmp_path)
    metadata = SimpleNamespace(get=lambda key: None)
    class Backend:
        def __init__(self, *, read_only):
            assert read_only is True
        def physical(self, target):
            assert target is scope
            if outage:
                raise RuntimeError('fixture outage')
            return SimpleNamespace(repositories={'state_meta': metadata})
        def close(self):
            closed.append(True)
    assembly = ModuleType('persistence_assembly')
    assembly.store_location = lambda target: None
    aurora = ModuleType('persistence.aurora')
    aurora.AuroraBackend = Backend
    monkeypatch.setitem(sys.modules, 'persistence_assembly', assembly)
    monkeypatch.setitem(sys.modules, 'persistence.aurora', aurora)
    if outage:
        with pytest.raises(RuntimeError, match='fixture outage'):
            with sm.rh.cp_reader(scope, loop_provenance=True):
                pytest.fail('outage must not yield a reader')
    else:
        with sm.rh.cp_reader(scope, loop_provenance=True) as store:
            assert store.state_meta is metadata
            assert closed == []
    assert closed == [True]
