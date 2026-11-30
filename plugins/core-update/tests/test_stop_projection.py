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


def test_two_live_attempts_both_remain_stoppable(tmp_path):
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid()), ('run2', 'job', os.getpid())])
    for expected in ('run1', 'run2'):
        row = next(i for i in collect(mod, tmp_path) if i['kind'] == 'cron')
        assert row['execution_id'] == expected
        assert mod.act_on_blocker(tmp_path, {**row, 'action': 'stop'})['stopped'] == 1
    assert not any(i['kind'] == 'cron' for i in collect(mod, tmp_path, ['cron:job']))


def test_stop_all_cancels_all_visible_attempts(tmp_path):
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid()), ('run2', 'job', os.getpid())])
    assert mod.act_on_blocker(tmp_path, {'action': 'stop_all'})['stopped'] == 2
    assert not any(i['kind'] == 'cron' for i in collect(mod, tmp_path, ['cron:job']))


def test_dead_owner_does_not_resurrect_stopped_run(tmp_path, monkeypatch):
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('dead', 'job', 123), ('run1', 'job', os.getpid())])
    monkeypatch.setattr(mod, '_cron_owner_live', lambda pid, started: pid == os.getpid())
    mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'cron', 'id': 'job', 'execution_id': 'run1'})
    assert not any(i['kind'] == 'cron' for i in collect(mod, tmp_path, ['cron:job']))


def test_new_marker_without_lease_is_not_hidden_by_old_end_request(tmp_path):
    import json, time
    mod = load('blockers')
    holder = 'p:turn:auto=kanban_notice:platform=local'
    _seed_state_db(tmp_path, {'chat': 'Chat'}, {'chat': holder})
    mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'turn', 'id': 'chat', 'holder': holder})
    with sqlite3.connect(tmp_path / 'state.db') as db:
        db.execute('DELETE FROM session_turn_leases')
    (tmp_path / 'desktop').mkdir(exist_ok=True)
    (tmp_path / 'desktop/interrupted_turns.json').write_text(json.dumps({'chat': {'reason': 'running', 'writer_pid': os.getpid(), 'started_at': time.time()}}))
    assert any(i['id'] == 'chat' for i in collect(mod, tmp_path))
    (tmp_path / 'desktop/interrupted_turns.json').unlink()
    assert not any(i['id'] == 'chat' for i in collect(mod, tmp_path, ['default:chat']))
    with sqlite3.connect(tmp_path / 'state.db') as db:
        db.execute('UPDATE session_turn_end_requests SET requested_at=1')
    assert any(i['id'] == 'chat' for i in collect(mod, tmp_path, ['default:chat']))


def test_old_cancelled_history_is_not_a_stop_receipt(tmp_path):
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid())])
    with sqlite3.connect(tmp_path / 'cron/executions.db') as db:
        db.execute("UPDATE executions SET status='cancelled'")
    assert any(i['kind'] == 'cron' for i in collect(mod, tmp_path, ['cron:job']))


def test_gateway_summary_survives_hidden_stopped_rows(tmp_path):
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid())])
    mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'cron', 'id': 'job', 'execution_id': 'run1'})
    rows = collect(mod, tmp_path, ['cron:job; gateway .hermes pid=1: active=2 units=2 (cron,managed)'])
    assert any(i['kind'] == 'gateway' for i in rows)


@pytest.mark.parametrize('platform,expected', [('linux', False), ('darwin', True)])
def test_desktop_quit_only_gates_mac(tmp_path, monkeypatch, platform, expected):
    mod = load('blockers')
    monkeypatch.setattr(sys, 'platform', platform)
    rows = mod.collect_blockers(tmp_path, progress={'state': 'draining'}, force_request={},
                                status={'state': 'ready', 'can_restart': True, 'desktop_swap_pending': True},
                                waiter={'pid': os.getpid(), 'state': 'waiting'})
    assert any(i['kind'] == 'desktop' for i in rows) is expected


@pytest.mark.parametrize('swap_pending,expected', [(True, True), (False, False), (None, False)])
def test_desktop_quit_row_only_when_an_app_swap_is_owed(tmp_path, monkeypatch, swap_pending, expected):
    """A backend-only update installs with Desktop open (hermes-sync defers the bundle swap), so the
    panel must not say it waits for a Desktop restart or offer "Restart now" while its header says
    "no app restart needed" (live Mac payload 2026-11-30: state ready, desktop_swap_pending false)."""
    mod = load('blockers')
    monkeypatch.setattr(sys, 'platform', 'darwin')
    rows = mod.collect_blockers(tmp_path, progress={'state': 'draining'}, force_request={},
                                status={'state': 'ready', 'can_restart': True, 'desktop_swap_pending': swap_pending},
                                waiter={'pid': os.getpid(), 'state': 'waiting'})
    assert any(i['kind'] == 'desktop' for i in rows) is expected
    assert any(i.get('action') == 'restart' for i in rows) is expected
    assert ('Desktop to restart' in (mod.summarize_blockers_text(rows) or '')) is expected


def test_stop_receipts_do_not_leak_profiles(tmp_path):
    mod = load('blockers')
    work = tmp_path / 'profiles/work'
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid())])
    _seed_cron(work, {'job': 'Check'}, [('run1', 'job', os.getpid())])
    assert mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'cron', 'id': 'job',
                                       'execution_id': 'run1', 'profile': 'work'})['stopped'] == 1
    rows = collect(mod, tmp_path, ['cron:job', 'cron:work:job'])
    assert any(i['key'] == 'cron:default:job' for i in rows)
    assert not any(i['key'] == 'cron:work:job' for i in rows)


@pytest.mark.parametrize('retain_marker', [False, True])
def test_terminal_receipt_expires_and_survives_non_cancelled_finish(tmp_path, retain_marker):
    import time
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid())])
    mod.act_on_blocker(tmp_path, {'action': 'stop', 'kind': 'cron', 'id': 'job', 'execution_id': 'run1'})
    with sqlite3.connect(tmp_path / 'cron/executions.db') as db:
        db.execute("UPDATE executions SET status='failed'")
    if not retain_marker:
        (tmp_path / 'cron/cancels/run1.cancel').unlink()
    assert not any(i['kind'] == 'cron' for i in collect(load('blockers'), tmp_path, ['cron:job']))
    old = time.time() - 301
    os.utime(tmp_path / 'cron/update-stops/run1', (old, old))
    assert any(i['kind'] == 'cron' for i in collect(mod, tmp_path, ['cron:job']))


@pytest.mark.parametrize('failure', ['mkdir', 'touch', 'iterdir'])
def test_stop_all_continues_when_presentation_receipts_fail(tmp_path, monkeypatch, failure):
    from pathlib import Path
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid()), ('run2', 'job', os.getpid())])
    original = getattr(Path, failure)

    def fail_receipt(path, *args, **kwargs):
        if 'update-stops' in path.parts:
            raise OSError('presentation storage unavailable')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, failure, fail_receipt)
    assert mod.act_on_blocker(tmp_path, {'action': 'stop_all'})['stopped'] == 2
    assert all((tmp_path / f'cron/cancels/{eid}.cancel').is_file() for eid in ('run1', 'run2'))


def test_repeated_exact_stop_does_not_refresh_receipt_or_count(tmp_path):
    mod = load('blockers')
    _seed_cron(tmp_path, {'job': 'Check'}, [('run1', 'job', os.getpid())])
    request = {'action': 'stop', 'kind': 'cron', 'id': 'job', 'execution_id': 'run1'}
    assert mod.act_on_blocker(tmp_path, request)['stopped'] == 1
    receipt = tmp_path / 'cron/update-stops/run1'
    os.utime(receipt, (1, 1))
    assert mod.act_on_blocker(tmp_path, request)['stopped'] == 0
    assert receipt.stat().st_mtime == 1
