import importlib.util
import json
import time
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


@pytest.mark.parametrize('target', ['@task:../secret/t_123', '@task:default@gw/t_1/extra', 't_123;delete'])
def test_invalid_targets(target):
    with pytest.raises(ValueError):
        bt.target_parts({'target': target})


def test_conflicting_selectors():
    with pytest.raises(ValueError):
        bt.target_parts({'target': '@task:default@gw/t_123', 'board': 'other'})
    assert bt.target_parts({'target': '@task:default@gw/t_123'}) == ('default', 'gw', 't_123')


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


class _Ctx:
    def __init__(self):
        self.tools = []
        self.hooks = []

    def register_tool(self, **kwargs):
        self.tools.append(kwargs["name"])

    def register_hook(self, name, *args, **kwargs):
        self.hooks.append(name)


@pytest.mark.parametrize("retired", [True, False])
def test_task_advertisement_matches_transport(monkeypatch, retired):
    sm = module(f"advertisement_sm_{retired}", "__init__.py")
    monkeypatch.setattr(sm.bt, "enabled", lambda: retired)
    ctx = _Ctx()
    started = time.perf_counter()
    sm.register(ctx)
    assert time.perf_counter() - started < 2
    assert "cross_session" in ctx.tools
    assert ("cross_task" in ctx.tools) is (not retired)
    assert "pre_llm_call" in ctx.hooks


@pytest.mark.parametrize("retired", [True, False])
def test_prompt_hook_matches_transport(monkeypatch, retired):
    sm = module(f"prompt_hook_sm_{retired}", "__init__.py")
    monkeypatch.setattr(sm.bt, "enabled", lambda: retired)
    started = time.perf_counter()
    out = sm._pre_llm_call(
        user_message="see @task:bb@mac-mini/t_bbbb2222 and @task:default/t_aaaa1111")
    assert time.perf_counter() - started < 2
    ctx = (out or {}).get("context") or ""
    assert "kanban_show(task_id=t_aaaa1111, board=default)" in ctx
    assert ("cross_task" in ctx) is (not retired)
    assert ("@task:bb@mac-mini/t_bbbb2222" in ctx) is (not retired)
