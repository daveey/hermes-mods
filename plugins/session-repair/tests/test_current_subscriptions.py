"""Real current-core subscription cursor: read-only diagnostics never claim delivery."""
import pytest
pytest.importorskip('hermes_cli.kanban_db')
from sr_helpers import Env, fixtures
F = fixtures()


def test_unseen_cursor_and_atomic_claim_are_distinct_from_delivery(tmp_path, monkeypatch):
    from hermes_cli import kanban_db_notify as notify
    env = Env(tmp_path, monkeypatch)
    tid = F.card(env.conn, 'Subscription event', status='blocked', session=None)
    F.age_all_events(env.conn, tid, env.now - 7200)
    eid = F.event(env.conn, tid, 'blocked', {'reason': 'owned wait'}, at=env.now - 7200)
    notify.add_notify_sub(env.conn, task_id=tid, platform='tui', chat_id='chat')
    # New subscriptions start after existing events. Rewind through the public
    # cursor verb to model an older subscriber, not a fabricated inflight column.
    notify.advance_notify_cursor(env.conn, task_id=tid, platform='tui', chat_id='chat', new_cursor=0)
    src = env.sources()
    before = env.conn.execute('SELECT last_event_id FROM kanban_notify_subs').fetchone()[0]
    findings = env.scan_mod.subscription_findings(src, lambda sid: sid == 'chat')
    assert len(findings) == 1 and findings[0].variant == 'subscription_lag'
    assert env.conn.execute('SELECT last_event_id FROM kanban_notify_subs').fetchone()[0] == before
    assert not src.errors
    src.readers.release()
    old, new, events = notify.claim_unseen_events_for_sub(
        env.conn, task_id=tid, platform='tui', chat_id='chat')
    assert old == 0 and new == eid and events
    src = env.sources()
    assert env.scan_mod.subscription_findings(src, lambda sid: True) == []
    assert not src.errors
    src.readers.release()
    env.conn.close()
    env.state.close()
