"""Retirement is explicit; a stale installed module cannot reactivate authority."""
import sys
import types
import pytest
from sr_helpers import load, PLUGIN

@pytest.mark.parametrize('installed', [False, True])
def test_retired_replica_does_not_import_or_invoke_old_adapters(monkeypatch, installed):
    def refuse(*a, **kw):
        raise AssertionError('retired producer was invoked')
    if installed:
        monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_owner_reassessment',
                            types.SimpleNamespace(producer=refuse))
        monkeypatch.setitem(sys.modules, 'hermes_cli.kanban_owner_reassessment_replica',
                            types.SimpleNamespace(verified_for_event=refuse))
    scan = load('_sr_retired_optional_replica', PLUGIN / 'scan.py')
    assert scan.canonical_age_reassessment(None, None, {}, {}, {}) is False
    assert 'board_replica_reassessment' in scan.RETIRED_PATHS
