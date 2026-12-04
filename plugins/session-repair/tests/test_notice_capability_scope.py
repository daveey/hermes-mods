"""Deletion of chat-closeout must never retire live subscription delivery."""
from sr_helpers import load, PLUGIN


def test_notice_retirement_is_path_scoped_and_subscription_gap_is_visible():
    rules = load('_session_repair_current_scan', PLUGIN/'current_scan.py')
    class NoIO:
        def __getattribute__(self, name):
            raise AssertionError('notice capability touched I/O or authority: '+name)
    boundary = NoIO()
    paths = {'BS-notice-undelivered':'unavailable',
             'BS-notice-undelivered:chat-closeout':'retired'}
    for path, coverage in paths.items():
        cap = rules.CAPABILITIES[path]
        assert cap['coverage'] == coverage
        for diagnose in (rules.diagnose, rules.integrated_diagnose, rules.capability_diagnose):
            findings, why = diagnose(boundary,boundary,{path},0)
            assert findings == [] and why == path+': '+cap['reason']
        result = rules.scan(boundary,[path],{},source=boundary,now=0)
        assert result['findings'] == [] and result['coverage'] == {path:coverage}
        assert result['cards'] == result['chats'] == 0 and result['error_count']
        assert result['_progress_snapshots'] == {} and result['progress'] == {}
        nudge = load('_sr_notice_scope_nudge', PLUGIN/'nudge.py')
        denied = nudge.wake_owner(boundary,boundary,
            {'evidence':{'source':'canonical_cp'}},{'source':path},'')
        assert denied == {'outcome':'wake_refused','reason':'canonical diagnostic has no atomic wake permit'}
    assert rules.CAPABILITIES['BS-notice-undelivered:chat-closeout']['reason'] == 'chat-closeout deleted in #814'
    reason = rules.CAPABILITIES['BS-notice-undelivered']['reason']
    assert 'live hermes_cli.kanban_db_notify' in reason and 'CanonicalSources' in reason
    assert 'does not retire subscription_lag or Inbox' in reason
