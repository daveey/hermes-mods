import importlib.util
import json
from pathlib import Path

import pytest


def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[1] / filename)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


bt = module('board_task_tests', 'board_tasks.py')


@pytest.mark.parametrize("retired", [True, False])
def test_discovery_matches_transport(monkeypatch, retired):
    from types import SimpleNamespace
    sm = module("retired_discovery_sm", "__init__.py")
    monkeypatch.setattr(sm.bt, "enabled", lambda: retired)
    tools = []
    sm.register(SimpleNamespace(register_tool=lambda **kw: tools.append(kw["name"]),
                                register_hook=lambda *a: None))
    assert tools == (["cross_session"] if retired else ["cross_session", "cross_task"])
    hint = sm._pre_llm_call(user_message="@task:default@remote/t_123 @task:default/t_456")["context"]
    assert ("cross_task" in hint) is not retired
    assert "kanban_show(task_id=t_456, board=default)" in hint
    session_hint = sm._pre_llm_call(user_message="@session:default@remote/s_123")["context"]
    assert "cross_session" in session_hint


@pytest.mark.parametrize("action", ["read", "list", "comment"])
def test_retired_replica_transport_refuses_without_io(tmp_path, monkeypatch, action):
    import builtins
    import socket
    import sqlite3
    def forbidden(*args, **kwargs):
        pytest.fail("retired Board transport performed I/O")
    with monkeypatch.context() as m:
        m.setattr(builtins, "open", forbidden)
        m.setattr(sqlite3, "connect", forbidden)
        m.setattr(socket, "create_connection", forbidden)
        out = bt.handle({"action": action, "target": "@task:default@owner/t_123",
                         "message": "must not submit"})
    assert out["ok"] is False
    assert out["rejection"] == "replica_transport_retired"
    assert not {"task", "tasks", "canonical_ref", "artifact_receipt"}.intersection(out)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("action", ["read", "list", "comment"])
def test_stale_replica_opt_in_never_falls_through(monkeypatch, action):
    sm = module("retired_headless_sm", "__init__.py")
    monkeypatch.setattr(sm.bt, "enabled", lambda: True)
    monkeypatch.setattr(sm, "_relay", lambda *a, **kw: pytest.fail("Desktop fallback"))
    monkeypatch.setattr(sm, "_hub_route", lambda *a, **kw: pytest.fail("hub fallback"))
    out = json.loads(sm.handle_task({"action": action, "target": "t_123", "message": "not sent"}))
    assert out["ok"] is False and out["rejection"] == "replica_transport_retired"
