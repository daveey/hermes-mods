"""Both metadata consumers must see CP-only cards, not the stale legacy copy."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import types
import pytest

ROOT = Path(__file__).resolve().parents[2]

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('legacy', [False, True])
def test_reply_facts_and_prompt_provenance_use_selected_backend(tmp_path, monkeypatch, legacy):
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
    bridge = load('_inbox_consumers_bridge', ROOT / 'inbox/pg_bridge.py')
    calls = []
    def post(self, path, payload):
        calls.append((path, payload))
        sql = payload['statements'][0]['sql']
        if 'accept_prompt' in sql:
            cols, rows = ['session_id','accept_prompt'], [['cp-only','poster prompt']]
        else:
            cols = ['session_id','type','state','outcome','fields_json','origin_session']
            rows = [['cp-only','bsky-reply-draft','accepted','post','{}','owner-chat']]
        return {'results': [{'columns': cols, 'rows': rows, 'rowcount': 1}]}
    monkeypatch.setattr(bridge._base.CPPostgresConnection, '_post', post)
    core = load('_inbox_consumer_steps', ROOT / 'user-steps/core.py')
    monkeypatch.setattr(core, 'home', lambda: home)
    aurora = types.SimpleNamespace(
        profile_name_for_state_path=lambda p: 'default',
        get_sessions_batch=lambda ids, **kw: {'cp-only': {'archived': True, 'profile_name': 'default'}})
    monkeypatch.setattr(core, '_aurora_sessions_module', lambda p: aurora)
    def refuse(*args, **kwargs):
        raise AssertionError('SQLite must not be read on selected primary')
    monkeypatch.setattr(core, '_ro_connect', refuse)
    facts = core._read_reply_cards()
    assert len(facts) == 1 and facts[0]['session_id'] == 'cp-only'
    assert facts[0]['origin_session'] == 'owner-chat'
    assert facts[0]['state'] == 'archived'
    digest = load('_inbox_consumer_digest', ROOT.parent / 'skills/productivity/hermes-coach/scripts/session_digest.py')
    assert digest.inbox_prompts(home / 'state.db') == {'cp-only':'poster prompt'}
    assert len(calls) == 2
    assert all(payload['read_only'] for _,payload in calls)
    if not legacy:
        assert not (home / 'inbox/inbox.db').exists()
