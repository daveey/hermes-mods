from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace


def _load_inbox_api():
    root = Path(__file__).resolve().parents[1]
    path = root / "dashboard" / "plugin_api.py"
    name = "_test_inbox_plugin_api_resilience"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_items_returns_asks_even_when_default_inbox_list_fails(monkeypatch):
    api = _load_inbox_api()

    class FailingInbox:
        def list(self):
            raise TimeoutError("pg_bridge timed out")

        @staticmethod
        def for_home(_home):
            return FailingInbox()

    fake_store = SimpleNamespace(
        Inbox=FailingInbox,
        _home=lambda: Path("/tmp/fake-hermes-home"),
        profile_homes=lambda _home: [("default", Path("/tmp/fake-hermes-home"))],
    )
    monkeypatch.setattr(api, "_store", lambda: fake_store)
    monkeypatch.setattr(api, "_profile", lambda: "default")
    monkeypatch.setattr(
        api,
        "_all_asks",
        lambda _prof: ([{"ask_id": "ask_1", "card_id": "t_1", "title": "Waive restriction"}], True),
    )
    monkeypatch.setattr(api, "_all_social_sessions", lambda _prof: [])
    monkeypatch.setattr(api, "_all_discussions", lambda _prof: {})

    class DummyWatch:
        thread = object()

    monkeypatch.setattr(api, "_watch", lambda: DummyWatch())

    res = asyncio.run(api.items())
    assert res["items"] == []
    assert res["asks_ok"] is True
    assert len(res["asks"]) == 1
    assert res["asks"][0]["ask_id"] == "ask_1"


def test_items_include_asks_zero_skips_aurora_query(monkeypatch):
    api = _load_inbox_api()
    called = []

    class EmptyInbox:
        def list(self):
            return []

        @staticmethod
        def for_home(_home):
            return EmptyInbox()

    fake_store = SimpleNamespace(
        Inbox=EmptyInbox,
        _home=lambda: Path("/tmp/fake-hermes-home"),
        profile_homes=lambda _home: [("default", Path("/tmp/fake-hermes-home"))],
    )
    monkeypatch.setattr(api, "_store", lambda: fake_store)
    monkeypatch.setattr(api, "_profile", lambda: "default")
    monkeypatch.setattr(api, "_all_asks", lambda _prof: (called.append(_prof) or [], True))
    monkeypatch.setattr(api, "_all_social_sessions", lambda _prof: [])
    monkeypatch.setattr(api, "_all_discussions", lambda _prof: {})

    class DummyWatch:
        thread = object()

    monkeypatch.setattr(api, "_watch", lambda: DummyWatch())

    res = asyncio.run(api.items(include_asks=0))
    assert called == []
    assert res["asks"] == []
    assert res["asks_configured"] is False
    assert res["asks_skipped"] is True
