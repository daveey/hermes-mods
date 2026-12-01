"""Bounded, conservative Aurora scans using fake clients only."""
import collections
import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOW = 10000


def setup_scan(monkeypatch, cards, messages=None, admissions=None):
    spec = importlib.util.spec_from_file_location("ft_budget", ROOT / "core.py")
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    calls = collections.Counter()

    def read_messages(sid, **kw):
        calls["messages"] += 1
        return {"messages": messages if messages is not None else []}

    def read_admissions(sid, **kw):
        calls["admissions"] += 1
        return admissions or []

    class Client:
        def __init__(self, **kw):
            self.timeout_s = kw.get("timeout_s")

        def list_cards(self, **kw):
            calls["list"] += 1
            return cards

        def get_card(self, tid):
            calls["detail"] += 1
            card = next(c for c in cards if c["id"] == tid)
            return {"card": card, "comments": [], "runs": []}

    sessions = types.ModuleType("hermes_cli.aurora_sessions")
    sessions.is_aurora_primary_enabled = lambda: True
    sessions.get_messages = read_messages
    sessions.list_admissions = read_admissions
    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class SessionClient:
        def get(self, path, *, params, timeout):
            assert 0 < timeout <= core.AURORA_SCAN_SECONDS
            sid = path.split("/")[3]
            if path.endswith("/messages"):
                return Response(sessions.get_messages(sid, **params))
            if path.endswith("/admissions"):
                return Response({"admissions": sessions.list_admissions(sid, **params)})
            return Response({"session": sessions.get_session(sid), "lineage_ids": [sid]})

    sessions._get_client = lambda: SessionClient()

    kanban = types.ModuleType("hermes_cli.aurora_kanban")
    kanban.AuroraKanbanClient = Client
    kanban._card_linked_sessions = lambda c: [c.get("owning_session_id")]
    kanban._parse_iso_epoch_s = lambda v: float(v) if v is not None else None
    pkg = types.ModuleType("hermes_cli")
    pkg.aurora_sessions, pkg.aurora_kanban = sessions, kanban
    for name, mod in (("hermes_cli", pkg), ("hermes_cli.aurora_sessions", sessions),
                      ("hermes_cli.aurora_kanban", kanban)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(core, "_use_aurora_sessions", lambda _: True)
    return core, calls, sessions, Client


def card(i=0, **kw):
    return dict(id=f"t_{i:016x}", status="done", owning_session_id="s1",
                completed_at=NOW - 100, created_at=NOW - 200, title="Finished",
                body="", result="All done", metadata={}, **kw)


def scan(core):
    return core._open_followups_aurora(None, {"s1", "parent", "chat:key"}, NOW, 86400)


def test_shared_reads_and_detail_call_budget(monkeypatch):
    cards = [card(i) for i in range(30)]
    core, calls, _, _ = setup_scan(monkeypatch, cards)
    scan(core)
    assert calls["messages"] <= 3
    assert calls["admissions"] <= 3
    assert calls["detail"] <= 12
    assert sum(calls.values()) <= 24


def test_seen_notices_and_followups_filtered_before_detail(monkeypatch):
    cards = [card(i) for i in range(30)]
    cards.append(dict(id="t_followup", status="ready", title="follow-up delivery",
                      depends_on=[c["id"] for c in cards]))
    core, calls, _, _ = setup_scan(monkeypatch, cards)
    assert scan(core) == []
    assert calls["detail"] == 0


def test_latest_500_is_unknown_not_missed(monkeypatch):
    # An actual notice is on page two, which the capped public response omits.
    history = [{"id": 1, "content": "noise", "created_at": NOW} for _ in range(500)]
    history.append({"content": f"Kanban {card()['id']} done", "timestamp": NOW - 50})
    core, _, _, _ = setup_scan(monkeypatch, [card()], history[:500])
    assert scan(core) == []


def test_full_window_before_completion_proves_missing(monkeypatch):
    history = [{"id": 1, "content": "noise", "created_at": NOW - 101} for _ in range(500)]
    core, _, _, _ = setup_scan(monkeypatch, [card()], history)
    assert scan(core)[0]["missed_notice"] is True


@pytest.mark.parametrize("response", [None, {}, {"messages": "bad"}, {"messages": [{}]},
                                                  {"messages": [{"id": "invalid"}]}])
def test_malformed_history_is_unknown(monkeypatch, response):
    core, _, sessions, _ = setup_scan(monkeypatch, [card()])
    sessions.get_messages = lambda *a, **kw: response
    assert scan(core) == []


def test_missing_session_history_is_unknown(monkeypatch):
    core, _, sessions, _ = setup_scan(monkeypatch, [card()])
    sessions.get_messages = lambda *a, **kw: {"messages": [], "session_found": False}
    assert scan(core) == []


@pytest.mark.parametrize("row", [{}, "bad"])
def test_malformed_admission_row_is_unknown(monkeypatch, row):
    core, _, _, _ = setup_scan(monkeypatch, [card()], admissions=[row])
    assert scan(core) == []


@pytest.mark.parametrize("detail", [{}, {"card": None}, {"comments": ["bad"]},
                                   {"comments": [{}]}, {"runs": "bad"}])
def test_malformed_detail_is_unknown(monkeypatch, detail):
    c = card()
    core, _, _, client = setup_scan(monkeypatch, [c])
    client.get_card = lambda *a: (dict(card=c, comments=[], runs=[]) | detail) if detail else {}
    assert scan(core) == []


def test_saturated_board_is_unknown_without_detail_fanout(monkeypatch):
    # The omitted 501st card might be the follow-up child suppressing card 0.
    core, calls, _, _ = setup_scan(monkeypatch, [card(i) for i in range(500)])
    assert scan(core) == []
    assert calls["detail"] == 0


def test_lineage_messages_once_with_admissions_per_key(monkeypatch):
    core, calls, _, _ = setup_scan(monkeypatch, [card(i) for i in range(30)])
    core._open_followups_aurora(None, {"s1", "parent", "chat:key"}, NOW, 86400,
                              _session_id="s1")
    assert calls["messages"] == 1
    assert calls["admissions"] == 3


def test_seen_and_queued_notices_suppress_missing(monkeypatch):
    cards = [card(0), card(1)]
    core, _, _, _ = setup_scan(monkeypatch, cards,
        messages=[{"id": 1, "content": f"Kanban {cards[0]['id']} done"}],
        admissions=[{"seq": 42, "payload": f"Kanban {cards[1]['id']} done"}])
    assert scan(core) == []


def test_unknown_notice_window_keeps_explicit_obligation(monkeypatch):
    c = card()
    c["body"] = "Do NOT send it yourself; parent session sends it."
    core, _, _, _ = setup_scan(monkeypatch, [c],
        [{"id": 1, "content": "noise", "created_at": NOW} for _ in range(500)])
    items = scan(core)
    assert items[0]["undelivered"] is True
    assert items[0]["missed_notice"] is False


def test_request_budget_applies_to_discovery_and_scan(monkeypatch):
    core, calls, sessions, _ = setup_scan(monkeypatch, [card()])
    def get_session(sid):
        calls["sessions"] += 1
        return {"session_key": f"chat:{sid}", "parent_session_id": f"{sid}-parent"}

    sessions.get_session = get_session
    monkeypatch.setattr(core, "_use_aurora_kanban", lambda _: True)
    home = core._hermes_home()
    # Cyclic lineage still consumes only one shared allowance, no new scan
    # requests can be started after discovery has consumed the deadline/cap.
    core.open_followups(home, None, "s1", now=NOW)
    assert sum(calls.values()) <= core.AURORA_SCAN_CALLS


@pytest.mark.parametrize("owner", ["chat:key", "parent"])
def test_raw_metadata_session_routing(monkeypatch, owner):
    c = card()
    c["owning_session_id"] = owner
    core, _, sessions, _ = setup_scan(monkeypatch, [c])
    sessions.get_session = lambda sid: {"id": sid, "metadata": (
        {"session_key": "chat:key", "parent_session_id": "parent"} if sid == "s1" else {})}
    monkeypatch.setattr(core, "_use_aurora_kanban", lambda _: True)
    items = core.open_followups(core._hermes_home(), None, "s1", now=NOW)
    assert items and items[0]["missed_notice"] is True


def test_metadata_alias_queued_notice(monkeypatch):
    c = card()
    core, calls, sessions, _ = setup_scan(monkeypatch, [c])
    sessions.get_session = lambda sid: {"id": sid, "metadata": {"session_key": "chat:key"}}
    sessions.list_admissions = lambda sid, **kw: (
        [{"seq": 1, "payload": f"Kanban {c['id']} done"}] if sid == "chat:key" else [])
    monkeypatch.setattr(core, "_use_aurora_kanban", lambda _: True)
    assert core.open_followups(core._hermes_home(), None, "s1", now=NOW) == []


def test_scan_deadline_stops_new_requests(monkeypatch):
    core, calls, _, client = setup_scan(monkeypatch, [card(i) for i in range(30)])
    clock = [0.0]
    monkeypatch.setattr(core.time, "monotonic", lambda: clock[0])
    original = client.list_cards

    def slow_list(self, **kw):
        result = original(self, **kw)
        clock[0] = 60.0
        return result

    client.list_cards = slow_list
    assert scan(core) == []
    assert calls == {"list": 1}
