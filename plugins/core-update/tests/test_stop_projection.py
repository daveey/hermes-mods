"""Stop acknowledgement must survive the next poll and stale drainer reasons."""
import os
import sqlite3
import sys

import pytest

from test_human_panel import load, _seed_cron, _seed_state_db


def collect(mod, home, reasons=()):
    return mod.collect_blockers(home, progress={'state': 'draining', 'waiting_on': list(reasons)},
                                force_request={'requested_at': 1}, status={'state': 'building'}, waiter=None)


@pytest.mark.parametrize('platform,expected', [('linux', False), ('darwin', True)])
def test_desktop_build_only_gates_local_mac_swap(tmp_path, monkeypatch, platform, expected):
    mod = load('blockers')
    monkeypatch.setattr(sys, 'platform', platform)
    assert any(i['kind'] == 'build' for i in collect(mod, tmp_path)) is expected


def test_stop_cron_stays_gone_with_live_execution_and_stale_reason(tmp_path):
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid())])
    reasons = ['cron:job']
    assert any(i['id'] == 'job' for i in collect(mod, tmp_path, reasons))
    assert mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'cron', 'id': 'job',
                                       'execution_id': 'run1'})['stopped'] == 1
    for _ in range(3):
        assert not any(i['id'] == 'job' for i in collect(load('blockers'), tmp_path, reasons))
    with sqlite3.connect(tmp_path / 'cron/executions.db') as db:
        db.execute("UPDATE executions SET status='cancelled' WHERE id='run1'")
    (tmp_path / 'cron/cancels/run1.cancel').unlink()  # runner clears its marker on completion
    assert not any(i['id'] == 'job' for i in collect(mod, tmp_path, reasons))
    with sqlite3.connect(tmp_path / 'cron/executions.db') as db:
        db.execute("INSERT INTO executions SELECT 'run2',job_id,pid,process_started_at,'running',claimed_at,started_at FROM executions WHERE id='run1'")
    assert any(i.get('execution_id') == 'run2' for i in collect(mod, tmp_path, reasons))
    # An old browser row must never cancel this new attempt.
    assert mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'cron', 'id': 'job',
                                       'execution_id': 'run1'})['stopped'] == 0
    assert not (tmp_path / 'cron/cancels/run2.cancel').exists()


def test_stop_turn_matches_holder_not_session_forever(tmp_path):
    mod = load('blockers')
    holder = 'p:turn:auto=kanban_notice:platform=local'
    _seed_state_db(tmp_path, {'chat': 'Chat'}, {'chat': holder})
    reasons = ['default:chat']
    assert mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'turn', 'id': 'chat', 'holder': holder})['stopped'] == 1
    assert not any(i['id'] == 'chat' for i in collect(mod, tmp_path, reasons))
    with sqlite3.connect(tmp_path / 'state.db') as db:
        db.execute("UPDATE session_turn_leases SET holder=?", (holder.replace('turn:', 'new:'),))
    assert any(i['id'] == 'chat' for i in collect(mod, tmp_path, reasons))
