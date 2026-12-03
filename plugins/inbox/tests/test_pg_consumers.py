"""Coach provenance must see CP-only cards, not a stale legacy copy.
The former user-steps consumer was removed from main by the plugin retirement.
"""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import pytest

ROOT = Path(__file__).resolve().parents[3]

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('legacy', [False, True])
def test_prompt_provenance_uses_selected_backend(tmp_path, monkeypatch, legacy):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    if legacy:
        path = home / 'inbox/inbox.db'
        path.parent.mkdir()
        conn = sqlite3.connect(path)
        conn.execute('CREATE TABLE items(session_id TEXT, accept_prompt TEXT)')
        conn.execute("INSERT INTO items VALUES ('stale','wrong provenance')")
        conn.commit()
        conn.close()
    bridge = load('_inbox_consumers_bridge', ROOT / 'plugins/inbox/pg_bridge.py')
    calls = []
    def post(self, path, payload):
        calls.append((path, payload))
        return {'results': [{'columns': ['session_id','accept_prompt'], 'rows': [['cp-only','poster prompt']], 'rowcount': 1}]}
    monkeypatch.setattr(bridge._base.CPPostgresConnection, '_post', post)
    digest = load('_inbox_consumer_digest', ROOT / 'skills/productivity/hermes-coach/scripts/session_digest.py')
    assert digest.inbox_prompts(home / 'state.db') == {'cp-only':'poster prompt'}
    assert len(calls) == 1 and calls[0][1]['read_only']
    if not legacy:
        assert not (home / 'inbox/inbox.db').exists()
