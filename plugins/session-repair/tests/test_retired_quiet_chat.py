"""No outcome producer means no autonomous quiet-chat continuation, for any history."""
import pytest
from sr_helpers import load, PLUGIN

@pytest.mark.parametrize('history', [
    'unresolved', 'waiting', 'settled', 'unknown', 'no_summary', 'desktop_stop',
    'late_tool_after_stop', 'inactive_stop', 'quoted_stop', 'new_user_after_stop',
    'muted', 'archived', 'cli', 'repair_chat', 'linked_card', 'live_obligation',
])
def test_retired_quiet_path_never_reads_history_or_authorizes(history):
    scan = load('_sr_retired_quiet', PLUGIN / 'scan.py')
    class RefuseIO:
        def __getattr__(self, name):
            raise AssertionError('retired quiet classifier read ' + name)
    assert scan.quiet_chat_findings(RefuseIO(), only=history) == []


def test_retired_quiet_finding_in_a_saved_ledger_fails_fresh_revalidation(monkeypatch):
    scan = load('_sr_retired_quiet_fresh', PLUGIN / 'scan.py')
    nudge = load('_sr_retired_quiet_nudge', PLUGIN / 'nudge.py')
    src = object()
    monkeypatch.setattr(scan, 'Sources', lambda: src)
    saved = {'id': 'BS-quiet-chat', 'card': None, 'chat': 'old-chat',
             'evidence': {'last_message_id': 1}, 'fix': {'kind': 'nudge'}}
    assert nudge.fresh(scan, saved) == (None, src)
