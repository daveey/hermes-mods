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





def test_local_unsupported_outcome_stays_none(tmp_path, monkeypatch):
    import sqlite3
    from test_event_recovery import api_module
    api = api_module()
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    from test_core_readers import seed_sessions
    seed_sessions(tmp_path, {'chat': None})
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