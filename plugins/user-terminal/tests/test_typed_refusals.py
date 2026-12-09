"""Validation and typed-failure safety never manufacture a delivery receipt."""
import json
import pytest
from test_closed_asks import ut
from test_admission_reads import home, routed_store, SID_ROUTED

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


def test_cp_reader_contention_is_pending_not_missing(home, routed_store, monkeypatch):
    from hermes_cli import plugin_completions as api
    from persistence import StoreContention

    def contended(target, **kwargs):
        assert target == home
        raise StoreContention('CP observation is temporarily unavailable')

    monkeypatch.setattr(api, 'open_persistence_reader', contended)
    comp = ut._completion_module()
    with pytest.raises(api.RoutedCompletionRefusal, match='storage_unavailable') as caught:
        comp.admit_producer({'session_id': SID_ROUTED,
            'identity': '["user-terminal","j","final"]', 'text': 'result'}, home)
    err = comp.classify(caught.value)
    assert (err.kind, err.reason) == ('transient', 'storage_unavailable')
    assert not (home / 'state.db').exists()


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
