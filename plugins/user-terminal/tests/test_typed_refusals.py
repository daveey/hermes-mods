"""Validation and typed-failure safety never manufacture a delivery receipt."""
from contextlib import closing
import json
import sqlite3
import pytest
from test_closed_asks import ut
from test_admission_reads import home, make_store, SID_ROUTED

pytestmark = pytest.mark.requires_core


@pytest.mark.parametrize('identity,text', [
    ('not-json', 'result'), ('["not-trusted","j","final"]', 'result'),
    ('["user-terminal","j","final"]', '\x00'),
    ('["user-terminal","j","final"]', ' '),
])
def test_invalid_payload_does_not_acquire_or_write(home, monkeypatch, identity, text):
    import persistence_assembly as assembly
    comp = ut._completion_module()
    calls = []
    real = assembly.open_persistence_reader
    def counted(*a, **kw):
        calls.append(a)
        return real(*a, **kw)
    monkeypatch.setattr(assembly, 'open_persistence_reader', counted)
    with pytest.raises(comp.Blocked, match='invalid_payload'):
        comp.admit_producer({'session_id': SID_ROUTED, 'identity': identity, 'text': text}, home)
    assert calls == []
    assert not (home / 'state.db').exists()


def test_real_store_contention_is_pending_not_missing(home, monkeypatch):
    import persistence_assembly as assembly
    make_store(home)
    comp = ut._completion_module()
    from hermes_cli import plugin_completions as api
    real = assembly.open_persistence_reader
    monkeypatch.setattr(assembly, 'open_persistence_reader', lambda target: real(target, patience_s=0.03))
    monkeypatch.setattr(api, 'open_persistence_reader', lambda target: real(target, patience_s=0.03))
    with closing(sqlite3.connect(home / 'state.db')) as lock:
        assert lock.execute('PRAGMA journal_mode=DELETE').fetchone()[0] == 'delete'
        lock.execute('BEGIN EXCLUSIVE')
        try:
            with pytest.raises(api.RoutedCompletionRefusal, match='storage_unavailable') as caught:
                comp.admit_producer({'session_id': SID_ROUTED,
                    'identity': '["user-terminal","j","final"]', 'text': 'result'}, home)
            err = comp.classify(caught.value)
            assert (err.kind, err.reason) == ('transient', 'storage_unavailable')
        finally:
            lock.rollback()


def test_missing_card_contract_is_explicit_not_noop_or_writer_open(home, monkeypatch):
    from persistence import CapabilityUnsupported
    from hermes_cli import kanban_db_connect
    calls = []
    real = kanban_db_connect.connect
    def counted(*a, **kw):
        calls.append(a)
        return real(*a, **kw)
    monkeypatch.setattr(kanban_db_connect, 'connect', counted)
    with pytest.raises(CapabilityUnsupported, match='kanban.atomic_terminal_reconcile'):
        ut._kanban_api()
    assert calls == []
    assert not (home / 'kanban.db').exists()
