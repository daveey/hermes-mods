"""Unavailable custody is visible, never an empty foreign set or universal ownership."""
import builtins
import pytest
from sr_helpers import load, PLUGIN


@pytest.mark.parametrize('verb', ['own_gateway', 'copies'])
def test_missing_custody_provider_never_returns_safe_default(monkeypatch, verb):
    scan = load('_sr_unknown_custody', PLUGIN / 'scan.py')
    original = builtins.__import__
    def missing(name, *a, **kw):
        if name == 'hermes_cli.kanban_wake_check':
            raise ModuleNotFoundError('custody provider unavailable', name=name)
        return original(name, *a, **kw)
    monkeypatch.setattr(builtins, '__import__', missing)
    src = scan.Sources.__new__(scan.Sources)
    src._own, src._copies = {}, {}
    src.conn = lambda *a: pytest.fail('missing custody must not read a fallback store')
    with pytest.raises(ModuleNotFoundError, match='custody provider unavailable'):
        getattr(src, verb)('default')
    assert src._own == {} and src._copies == {}


def test_failed_ownership_read_has_no_partial_linked_chat_or_wake():
    pytest.importorskip('hermes_cli.control_plane')
    from sr_helpers import current_wire_scan, manual_nudge_target, assert_manual_nudge_refused
    from test_current_scan import NOW, clock
    row,data=clock()
    baseline=current_wire_scan([row],{row['id']:data},['BS-overdue-wake'],now=NOW)
    assert baseline['findings']
    result=current_wire_scan([row],{row['id']:data},['BS-overdue-wake'],now=NOW,
        failures={'/v1/cards':503})
    assert result['chats']==result['cards']==0 and result['findings']==[]
    assert result['error_count'] and result['coverage']['BS-overdue-wake']=='unavailable'
    assert result['_progress_snapshots']=={}
    nudge,finding=manual_nudge_target()
    assert_manual_nudge_refused(nudge,finding)
