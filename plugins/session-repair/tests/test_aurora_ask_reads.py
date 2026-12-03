"""Session-repair obligation and card-decision coverage checks without user-steps."""
import importlib.util
from pathlib import Path
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    spec = importlib.util.spec_from_file_location('_ask_scan_fixture', ROOT / 'scan.py')
    scan = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, scan)
    spec.loader.exec_module(scan)

    class SessionDB:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    monkeypatch.setitem(sys.modules, 'hermes_state', types.SimpleNamespace(SessionDB=SessionDB))
    monkeypatch.setitem(sys.modules, 'hermes_state_outcome', types.SimpleNamespace(
        _lineage_ids=lambda db, sid: (sid,), _live_turn=lambda *a: False,
        _cron_items=lambda *a: [], _process_items=lambda *a: [], _subagent_items=lambda *a: []))
    src = scan.Sources.__new__(scan.Sources)
    src.home = lambda: tmp_path
    src.linked_chats = lambda: set()
    src.readers = types.SimpleNamespace(state_db=lambda: tmp_path / 'state.db',
        conn=lambda path: (_ for _ in ()).throw(AssertionError('legacy SQLite ask store touched')))
    return scan, src


def test_obligations_do_not_require_legacy_store(world):
    _scan, src = world
    assert src.chat_obligations('session') is False
