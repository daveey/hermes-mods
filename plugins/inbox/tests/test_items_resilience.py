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
        def display_snapshot(self):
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
        def display_snapshot(self):
            return dict(items=[], social_sessions=[], discussions={})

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

    class DummyWatch:
        thread = object()

    monkeypatch.setattr(api, "_watch", lambda: DummyWatch())

    res = asyncio.run(api.items(include_asks=0))
    assert called == []
    assert res["asks"] == []
    assert res["asks_configured"] is False
    assert res["asks_skipped"] is True

def test_profile_payload_root_and_named_reads_overlap(tmp_path, monkeypatch):
    """Remote root latency must not delay starting a named-profile read."""
    import contextvars
    import threading
    from concurrent.futures import ThreadPoolExecutor
    api = _load_inbox_api()
    root_entered, named_entered = threading.Event(), threading.Event()
    scope = contextvars.ContextVar('request_scope', default='missing')
    scope.set('root-request')
    class Inbox:
        def __init__(self, named=False):
            self.named = named
        @staticmethod
        def for_home(home):
            return Inbox(True)
        def display_snapshot(self):
            assert scope.get() == 'root-request'
            (named_entered if self.named else root_entered).set()
            assert (root_entered if self.named else named_entered).wait(1)
            return dict(items=[], social_sessions=[], discussions={'same': 'named' if self.named else 'root'})
    st = SimpleNamespace(Inbox=Inbox, _home=lambda: tmp_path,
        profile_homes=lambda home: [('default', home), ('named', home / 'profiles/named')])
    monkeypatch.setattr(api, '_store', lambda: st)
    data = api._all_profile_payload('default')
    assert root_entered.is_set() and named_entered.is_set()
    assert data['discussions'] == {'same': 'root'}


def test_profile_payload_reads_each_home_once_and_keeps_scope(monkeypatch):
    api = _load_inbox_api()
    calls = []
    class Inbox:
        def __init__(self, name='default'):
            self.name = name
        @staticmethod
        def for_home(home):
            return Inbox(home.name)
        def display_snapshot(self):
            calls.append(self.name)
            if self.name == 'broken':
                raise TimeoutError('profile offline')
            return dict(items=[{'key': self.name}],
                        social_sessions=[{'session_id': self.name}],
                        discussions={'shared': self.name})
    fake_store = SimpleNamespace(Inbox=Inbox, _home=lambda: Path('/example'),
        profile_homes=lambda home: [('default', home), ('one', home / 'profiles/one'),
                                   ('broken', home / 'profiles/broken')])
    monkeypatch.setattr(api, '_store', lambda: fake_store)
    monkeypatch.setattr(api, '_public', lambda row: row)
    data = api._all_profile_payload('default')
    assert sorted(calls) == ['broken', 'default', 'one']
    assert [(r['key'], r['profile']) for r in data['items']] == [('default', 'default'), ('one', 'one')]
    assert [r['profile'] for r in data['social_sessions']] == ['default', 'one']
    assert data['discussions'] == {'shared': 'default'}
    calls.clear()
    api._all_profile_payload('one')
    assert calls == ['default']  # scoped Inbox(), no enumeration of sibling homes


def test_gather_items_payload_reuses_module_pools(monkeypatch):
    api = _load_inbox_api()
    monkeypatch.setattr(api, '_profile', lambda: 'default')
    monkeypatch.setattr(api, '_all_profile_payload', lambda prof: {'items': [], 'social_sessions': [], 'discussions': {}})
    monkeypatch.setattr(api, '_all_asks', lambda prof: ([], True))
    monkeypatch.setattr(api, '_asks_configured', lambda: False)
    api._gather_items_payload(include_asks=True)
    first_pool = api._pool('inbox-items', 4)
    assert first_pool is not None
    api._gather_items_payload(include_asks=True)
    assert api._pool('inbox-items', 4) is first_pool
