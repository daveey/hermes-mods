"""Owner lookup: Board binding survives local board-mode off; stale ownership stays fenced."""
from contextlib import contextmanager
import sys
from types import ModuleType, SimpleNamespace
import pytest
from test_relay_retry import plugin

routing = plugin.routing


def test_named_profile_is_resolved_and_passed_by_plugin(tmp_path, monkeypatch):
    import sqlite3
    default = tmp_path / 'state.db'
    named = tmp_path / 'profiles' / 'work' / 'state.db'
    named.parent.mkdir(parents=True)
    for path in (default, named):
        with sqlite3.connect(path) as c:
            c.execute('CREATE TABLE sessions (id TEXT)')
    with sqlite3.connect(named) as c:
        c.execute("INSERT INTO sessions VALUES ('tip')")
    monkeypatch.setattr(plugin, 'state_dbs', lambda: [default, named])
    seen = []
    monkeypatch.setattr(routing, 'moved_owner', lambda sid, db_path=None: seen.append((sid, db_path)) or 'remote')
    monkeypatch.setattr(routing, 'handoff', lambda *a, **kw: seen.append(kw) or 'forwarded')
    assert plugin._moved_owner('tip') == 'remote'
    assert seen == [('tip', named)]
    assert plugin._handoff_ask(None, 'tip', 'remote', 'key', 'prompt', 1000) == 'forwarded'
    assert seen[-1] == {'profile': 'work'}
