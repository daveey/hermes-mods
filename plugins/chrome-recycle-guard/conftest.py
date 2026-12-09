"""The recycle policy consumes a fake CP session service, never a runtime SQLite fallback."""
import sqlite3
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def cp_session_fixture(request, monkeypatch):
    if request.node.name.startswith("test_real_cp_"):
        return
    monkeypatch.setitem(sys.modules, "persistence_assembly", SimpleNamespace(
        profile_scope=lambda *, home: home, store_location=lambda scope: None))

    def get_session(session_id, *, profile_name):
        path = Path(profile_name)
        if not path.is_file():
            return None
        with sqlite3.connect(path) as conn:
            row = conn.execute('SELECT ended_at, started_at FROM sessions WHERE id=?', (session_id,)).fetchone()
        return {'ended_at': row[0], 'started_at': row[1]} if row else None

    def get_messages(session_id, *, profile_name, **options):
        with sqlite3.connect(profile_name) as conn:
            rows = conn.execute('SELECT timestamp FROM messages WHERE session_id=? ORDER BY timestamp DESC LIMIT 1',
                                (session_id,)).fetchall()
        return {'messages': [{'timestamp': row[0]} for row in rows]}

    fake = SimpleNamespace(profile_name_for_state_path=lambda path: str(path),
                           get_session=get_session, get_messages=get_messages)
    package = sys.modules.get('hermes_cli') or ModuleType('hermes_cli')
    monkeypatch.setitem(sys.modules, 'hermes_cli', package)
    monkeypatch.setattr(package, 'aurora_sessions', fake, raising=False)
    return fake
