"""Feed and explicit-home regressions for current remote outcome acquisition."""
import copy

import pytest

from test_remote_outcome_current_core import remote, put, expire, outcome  # noqa: F401
from test_feed import Readers, feedmod


def test_status_only_feed_invalidation_and_error_recovery(remote):
    api, source, cp, seen, token = remote
    put(cp, outcome=outcome())
    put(cp, 'other', outcome())
    readers = Readers()
    readers.lineages = {'chat': ['chat'], 'other': ['other']}
    readers.links = readers.finished = {}
    for name in ('panel_inputs', 'decision_inputs', 'decision_inputs_many',
                 'panel_files_stamp', 'panel_stamps', 'decision_store_stamp', 'runtime_inputs', 'runtime_fingerprints'):
        setattr(readers, name, getattr(source, name))
    clock = [1000.0]
    feed = feedmod.Feed(readers, emit=lambda _: None, clock=lambda: clock[0])
    feed.watch(['chat', 'other'])
    feed.tick()
    feed.refresh_decisions()
    before = copy.deepcopy(feed.bundles['chat']['bundle']['outcome_json'])
    other = feed.bundles['other']['bundle']['canonical_seq']
    changed = copy.deepcopy(before)
    changed['status']['presentation']['reason_codes'] = ['status_only_update']
    put(cp, outcome=changed)
    expire(source)
    feed.refresh_decisions()
    assert feed.bundles['chat']['bundle']['outcome_json'] == changed
    assert feed.bundles['other']['bundle']['canonical_seq'] == other
    assert not feed._decision_failures
    put(cp, outcome=[])
    expire(source)
    feed.refresh_decisions()
    assert 'chat' in feed._decision_failures
    assert 'other' not in feed._decision_failures
    assert feed.bundles['chat']['bundle']['outcome_json'] == changed
    put(cp, outcome=outcome('done'))
    expire(source)
    feed.refresh_decisions()
    assert not feed._decision_failures
    assert feed.bundles['chat']['bundle']['outcome_json'] == outcome('done')
    # A transport failure is also an unvouched read, never deletion/empty.
    cp.fail_reads = True
    expire(source)
    feed.refresh_decisions()
    assert feed._decision_failures
    assert feed.bundles['chat']['bundle']['outcome_json'] == outcome('done')
    cp.fail_reads = False
    feed.refresh_decisions()
    assert not feed._decision_failures


def test_explicit_known_home_refuses_asks_before_any_ambient_call(tmp_path, monkeypatch):
    from test_event_recovery import api_module
    from test_explicit_home_context import ctx_for
    api = api_module()
    home = tmp_path / 'known-home'
    home.mkdir()
    reader = api.CoreReaders(home_context=ctx_for(home))
    monkeypatch.setattr(reader, '_home_identity', lambda: {'install_id': 'known-test-install', 'profile': 'default'})
    def forbidden(*args, **kwargs):
        pytest.fail('explicit-home reader consulted an ambient resolver or remote API')
    core = pytest.importorskip('hermes_cli.aurora_sessions')
    for name in ('is_aurora_primary_enabled', 'aurora_cp_url', '_aurora_cp_token', 'get_sessions_batch'):
        monkeypatch.setattr(core, name, forbidden)
    monkeypatch.setattr(api, '_aurora_asks_module', forbidden)
    assert reader._aurora_session_rows(['chat']) is None
    for call in (lambda: reader.user_step_requests('chat', ['chat']),
                 lambda: reader.decision_inputs('chat', ['chat']),
                 lambda: reader.decision_inputs_many({'chat': ['chat']})):
        with pytest.raises(api._home_context_mod().UnsupportedHomeAdapter) as caught:
            call()
        assert caught.value.scope == 'user_steps'
    partial = reader.panel_inputs('chat', ['chat'])
    assert partial['requests'] == [] and partial['outcome_json'] is None
    assert 'aurora asks unavailable: explicit-home user_steps adapter unavailable' in partial['input_errors']
    with pytest.raises(api._home_context_mod().UnsupportedHomeAdapter) as caught:
        reader.runtime_inputs('chat', ['chat'])
    assert caught.value.scope == 'panel_runtime_inputs'
    assert reader.unavailable_seen() == {'user_steps', 'panel_runtime_inputs'}


def test_local_unsupported_outcome_stays_none(tmp_path, monkeypatch):
    import sqlite3
    from test_event_recovery import api_module
    api = api_module()
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    with sqlite3.connect(reader.state_db()) as db:
        db.execute('CREATE TABLE sessions(id TEXT PRIMARY KEY)')
        db.execute("INSERT INTO sessions VALUES ('chat')")
    monkeypatch.setattr(reader, '_aurora_requests_for_session', lambda *a: [])
    monkeypatch.setattr(reader, '_aurora_requests_many', lambda groups: {s: [] for s in groups})
    try:
        assert reader.runtime_inputs('chat', ['chat'])['outcome_json'] is None
        assert reader.decision_inputs('chat', ['chat'])['outcome_json'] is None
        assert reader.decision_inputs_many({'chat': ['chat']})['chat']['outcome_json'] is None
    finally:
        reader.release()


def test_endpoint_switch_fences_cached_outcome(remote, monkeypatch):
    api, reader, cp, seen, token = remote
    put(cp, outcome=outcome())
    assert reader.runtime_inputs('chat', ['chat'])['outcome_json'] == outcome()
    import os
    url = os.environ['HERMES_AURORA_CP_URL']
    monkeypatch.setenv('HERMES_AURORA_CP_URL', url.replace('127.0.0.1', 'localhost'))
    put(cp, outcome=outcome('done'))
    assert reader.runtime_inputs('chat', ['chat'])['outcome_json'] == outcome('done')
    assert len(seen) == 2
