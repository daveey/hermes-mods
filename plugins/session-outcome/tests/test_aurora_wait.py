"""Aurora wait contracts, with no control-plane transport or core dependency."""
import copy
import json
import sys
import types
from contextlib import contextmanager

import pytest
import test_session_outcome as helpers

home = helpers.home
fake = helpers.fake
plugin = helpers.plugin


@pytest.fixture
def aurora(plugin, monkeypatch):
    class Client:
        def __init__(self):
            self.card = {"owning_session_id": "other", "metadata": {"linked_sessions": ["older"]}}
            self.gets = []
            self.writes = []
            self.persist = True
            self.read_error = False
            self.missing = False

        def get_card(self, card):
            self.gets.append(card)
            if self.read_error and len(self.gets) > 1:
                raise RuntimeError("readback failed")
            return {} if self.missing else {"card": copy.deepcopy(self.card)}

        def update_card(self, card, payload):
            self.writes.append((card, copy.deepcopy(payload)))
            if self.persist:
                self.card["metadata"].update(payload["metadata"])
            return {"card": copy.deepcopy(self.card)}

    plugin._link_cards = plugin._link_wait_cards
    client = Client()
    adapter = types.ModuleType("hermes_cli.aurora_kanban")
    adapter.is_enabled = lambda: True
    adapter.is_primary = lambda: False
    adapter.AuroraKanbanClient = lambda **kw: client
    # Replace the package too: an installed core's cached package attribute
    # must not override the fake submodule, nor can CI require private core.
    package = types.ModuleType("hermes_cli")
    package.aurora_kanban = adapter
    monkeypatch.setitem(sys.modules, "hermes_cli", package)
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_kanban", adapter)
    return plugin, client, adapter


def test_append_preserves_links_dedupes_cards_and_reads_back(aurora):
    plugin, client, _ = aurora
    assert plugin._link_wait_cards("chat", ["t_x", "t_x"]) == (["t_x"], [])
    assert client.writes == [("t_x", {"metadata": {"linked_sessions": ["older", "chat"]},
                                      "actor": "session-outcome"})]
    assert client.gets == ["t_x", "t_x"]


@pytest.mark.parametrize("owner", [True, False])
def test_already_bound_skips_write_but_verifies_readback(aurora, owner):
    plugin, client, _ = aurora
    if owner:
        client.card["owning_session_id"] = "chat"
    else:
        client.card["metadata"]["linked_sessions"].append("chat")
    assert plugin._link_wait_cards("chat", ["t_x"]) == (["t_x"], [])
    assert client.writes == []
    assert len(client.gets) == 2


@pytest.mark.parametrize("sid", ["", " ", "local-" + "a" * 64])
def test_empty_and_headless_never_touch_client_or_claim_wake(aurora, sid):
    plugin, client, _ = aurora
    linked, notes = plugin._link_wait_cards(sid, ["t_x", "t_x"])
    assert linked == []
    assert len(notes) == 1 and "headless or placeholder id" in notes[0]
    assert client.gets == [] and client.writes == []


@pytest.mark.parametrize("mode", ["no_persist", "read_error", "empty_readback"])
def test_unverified_link_never_claims_wakes_chat(aurora, mode, monkeypatch):
    plugin, client, _ = aurora
    if mode == "no_persist":
        client.persist = False
    elif mode == "read_error":
        client.read_error = True
    else:
        update = client.update_card
        def lose_card(*args):
            update(*args)
            client.missing = True
        monkeypatch.setattr(client, "update_card", lose_card)
    result = json.loads(plugin.handle({"kind": "wait", "on": [{"kind": "card", "id": "t_x"}]},
                                      session_id="S1"))
    assert result["linked"] == [] and result["wakes_chat"] is False, result
    assert result["not_linked"] and "Nothing will wake" in result["warning"]


def test_observed_overwrite_retries_once_with_latest_links(aurora, monkeypatch):
    plugin, client, _ = aurora
    update = client.update_card
    def race(card, payload):
        result = update(card, payload)
        if len(client.writes) == 1:
            client.card["metadata"]["linked_sessions"] = ["older", "concurrent"]
        return result
    monkeypatch.setattr(client, "update_card", race)
    assert plugin._link_wait_cards("chat", ["t_x"]) == (["t_x"], [])
    assert len(client.writes) == 2 and len(client.gets) == 3
    assert client.writes[-1][1]["metadata"]["linked_sessions"] == ["older", "concurrent", "chat"]


def test_retry_stops_after_one_unpersisted_write(aurora):
    plugin, client, _ = aurora
    client.persist = False
    linked, notes = plugin._link_wait_cards("chat", ["t_x"])
    assert not linked and "readback did not confirm" in notes[0]
    assert len(client.writes) == 2 and len(client.gets) == 3


def test_404_is_not_found_note(aurora, monkeypatch):
    plugin, client, _ = aurora
    class NotFound(RuntimeError):
        status = 404
    def fail(card):
        raise NotFound("HTTP 404")
    monkeypatch.setattr(client, "get_card", fail)
    assert plugin._link_wait_cards("chat", ["t_x"]) == ([], ["t_x: not found in Aurora"])
    assert not client.writes


def test_missing_card(aurora):
    plugin, client, _ = aurora
    client.missing = True
    assert plugin._link_wait_cards("chat", ["t_x"]) == ([], ["t_x: not found in Aurora"])
    assert not client.writes


def test_client_unavailable(aurora, monkeypatch):
    plugin, _, adapter = aurora
    def fail(**kw):
        raise RuntimeError("unavailable")
    monkeypatch.setattr(adapter, "AuroraKanbanClient", fail)
    linked, notes = plugin._link_wait_cards("chat", ["t_x"])
    assert not linked and "Aurora unavailable: RuntimeError" in notes[0]


def test_remote_bindings_skips_legacy_imports(aurora):
    plugin, _, _ = aurora
    assert plugin._remote_wait_bindings("chat") == {}


def test_aurora_action_store_without_local_database(plugin, tmp_path):
    module = plugin._load_sibling("session_outcome_decision_obligations", "session-outcome/decision_obligations.py")
    reads = []
    class Store:
        def __init__(self, *, read_only):
            assert read_only is True
        @contextmanager
        def _read(self):
            reads.append("snapshot")
            yield self
        def _ns(self, owner):
            return "namespace"
        def execute(self, sql, args):
            reads.append((sql, args))
            return types.SimpleNamespace(fetchall=lambda: []) if "SELECT id" in sql else []
    us = types.SimpleNamespace(is_aurora_actions=lambda: True, home=lambda: tmp_path,
        ActionStore=Store, server_owner=lambda sid: {"storedSessionId": sid}, lineage=lambda sid: [sid])
    assert not (tmp_path / "user-steps/actions.sqlite3").exists()
    assert module.collect(us, "chat", [{"id": "legacy"}]) == ([{"id": "legacy"}], [])
    assert reads[0] == "snapshot" and len(reads) == 3
