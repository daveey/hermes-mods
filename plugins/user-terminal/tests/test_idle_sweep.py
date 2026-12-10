"""Final-only sweep memoization; all stores and jobs are synthetic."""
from unittest.mock import patch
import json
import sqlite3

import pytest
from contextlib import closing


from idle_fixture import board, ut
from pathlib import Path
from test_completed_jobs import end


def assert_legacy_refusal(path, job):
    before = path.read_bytes() if path.exists() else None
    _, owner = ut._job_meta_owner(job)
    with pytest.raises(RuntimeError, match='Local card lifecycle readers are retired'):
        ut._board_check(owner, 0)
    for _ in range(2):
        ut.sweep_jobs()
        assert job in ut._SWEEP_FINAL
    assert not (job / 'terminal-result-receipt.json').exists()
    assert not ut._SWEEP_DBS
    assert (path.read_bytes() if path.exists() else None) == before

@pytest.fixture(autouse=True)
def clear_sweep_cache():
    ut._SWEEP_FINAL.clear()
    for entry in ut._SWEEP_DBS.values():
        entry[1].close()
    ut._SWEEP_DBS.clear()
    yield
    ut._SWEEP_FINAL.clear()
    for entry in ut._SWEEP_DBS.values():
        entry[1].close()
    ut._SWEEP_DBS.clear()


def settled_job(board):
    path, job, _ = board
    meta = json.loads((job / 'meta.json').read_text())
    meta['owner'] = {'kind': 'relayed'}
    (job / 'meta.json').write_text(json.dumps(meta))
    end(job)
    return path, job

def test_unchanged_final_job_inspected_once(board):
    settled_job(board)
    with patch.object(ut, 'read_status', wraps=ut.read_status) as status:
        for _ in range(8):
            ut.sweep_jobs()
    assert status.call_count == 1

@pytest.mark.parametrize('name', ['status.json', 'meta.json', 'owner.json', 'final.lock/result.json',
                                  'attachment.json', 'completion-receipt.json',
                                  'completion-payload.json', 'completion-pending.json'])
def test_each_input_change_invalidates_next_sweep(board, name):
    _, job = settled_job(board)
    ut.sweep_jobs()
    target = job / name
    target.write_text(target.read_text() + ' ' if target.exists() else '{}')
    with patch.object(ut, '_job_meta_owner', wraps=ut._job_meta_owner) as inspect:
        ut.sweep_jobs()
        ut.sweep_jobs()
    assert inspect.call_count == 1


def test_settled_jobs_make_no_board_observations(board):
    import shutil
    _, job = settled_job(board)
    shutil.copytree(job, job.with_name(job.name + '-second'))
    with patch.object(ut, '_sweep_db_stamp', wraps=ut._sweep_db_stamp) as observe:
        for _ in range(4):
            ut.sweep_jobs()
    observe.assert_not_called()
    assert len(ut._SWEEP_FINAL) == 2

def test_idle_hit_performs_no_text_reads_mkdir_or_connect(board):
    settled_job(board)
    ut.sweep_jobs()
    with patch.object(Path, 'read_text', side_effect=AssertionError('read on idle hit')), \
            patch.object(Path, 'mkdir', side_effect=AssertionError('mkdir on idle hit')), \
            patch.object(ut, '_ro_connect', side_effect=AssertionError('connect on idle hit')):
        ut.sweep_jobs()
    # Exceptions are swallowed by the public sweep: inspect the cache as well.
    assert len(ut._SWEEP_FINAL) == 1


def test_legacy_wal_commit_does_not_grant_authority(board):
    path, job, _ = board
    end(job)
    with closing(sqlite3.connect(path)) as writer:
        assert writer.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
        writer.execute("UPDATE tasks SET status='blocked'")
        writer.commit()
        wal = path.with_name(path.name + '-wal')
        before = wal.read_bytes()
        assert_legacy_refusal(path, job)
        assert wal.read_bytes() == before
        assert writer.execute('SELECT status FROM tasks').fetchone()[0] == 'blocked'

@pytest.mark.parametrize('owner_source', ['meta', 'card', 'kanban'])
def test_retired_owner_is_skipped_once_without_observing_db(board, caplog, owner_source):
    import logging
    path, job, _ = board
    end(job)
    if owner_source != 'meta':
        meta = json.loads((job / 'meta.json').read_text())
        meta.pop('owner')
        (job / 'meta.json').write_text(json.dumps(meta))
        (job / 'owner.json').write_text(json.dumps({
            'kind': owner_source, 'task_id': 't_card', 'task': 't_card',
            'db': str(path), 'board_backend': 'sqlite',
        }))
    before = {p: p.read_bytes() for p in job.rglob('*') if p.is_file()}
    with caplog.at_level(logging.DEBUG, logger=ut.log.name), \
            patch.object(ut, '_sweep_db_stamp') as observe, \
            patch.object(ut, 'watch_once') as watch, \
            patch.object(ut, '_job_meta_owner', wraps=ut._job_meta_owner) as inspect:
        for _ in range(8):
            ut.sweep_jobs()
    observe.assert_not_called()
    watch.assert_not_called()
    assert inspect.call_count == 1
    assert job in ut._SWEEP_FINAL
    assert not ut._SWEEP_DBS
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert sum('retired local board owner' in r.getMessage() for r in caplog.records) == 1
    assert {p: p.read_bytes() for p in job.rglob('*') if p.is_file()} == before
    # An edited owner must be inspected again, not permanently blacklisted.
    meta = json.loads((job / 'meta.json').read_text())
    meta['owner'] = {'kind': 'relayed'}
    (job / 'meta.json').write_text(json.dumps(meta))
    with patch.object(ut, '_job_meta_owner', wraps=ut._job_meta_owner) as inspect:
        ut.sweep_jobs()
        ut.sweep_jobs()
    assert inspect.call_count == 1
    assert ut._SWEEP_FINAL[job][1] == ''


def test_cp_snapshot_is_fresh_without_local_file_changes(tmp_path, monkeypatch):
    from cp_lifecycle_fixture import Board
    cp = Board(tmp_path)
    job = cp.job(ut, monkeypatch, opened=False)
    _, owner = ut._job_meta_owner(job)
    created = json.loads((job / 'meta.json').read_text())['created']
    files = {p: p.read_bytes() for p in job.iterdir() if p.is_file()}
    assert ut._board_check(owner, created) is None
    cp.status = 'done'
    assert ut._board_check(owner, created)
    assert {p: p.read_bytes() for p in files} == files

def test_mutation_during_inspection_keeps_preinspection_key(board, monkeypatch):
    _, job = settled_job(board)
    original = ut._job_meta_owner
    calls = []
    def inspect(j):
        result = original(j)
        calls.append(result)
        if len(calls) == 1:
            meta, _ = result
            (j / 'meta.json').write_text(json.dumps({**meta, 'revision': 1}))
        return result
    monkeypatch.setattr(ut, '_job_meta_owner', inspect)
    for _ in range(3):
        ut.sweep_jobs()
    assert len(calls) == 2
    assert calls[1][0]['revision'] == 1
    assert job in ut._SWEEP_FINAL

@pytest.mark.parametrize('failure', ['inspect', 'stat', 'malformed'])
def test_failed_inspection_retries_next_sweep(board, monkeypatch, failure):
    _, job = settled_job(board)
    with monkeypatch.context() as m:
        if failure == 'inspect':
            m.setattr(ut, '_job_meta_owner', lambda *a: (_ for _ in ()).throw(RuntimeError('injected')))
        elif failure == 'stat':
            m.setattr(ut, '_sweep_stat', lambda *a: (_ for _ in ()).throw(PermissionError('injected')))
        else:
            (job / 'status.json').write_text('{')
        ut.sweep_jobs()
    assert job not in ut._SWEEP_FINAL
    if failure == 'malformed':
        (job / 'status.json').write_text('{"status":"ran"}')
    with patch.object(ut, '_job_meta_owner', wraps=ut._job_meta_owner) as inspect:
        ut.sweep_jobs()
        ut.sweep_jobs()
    assert inspect.call_count == 1


def test_nonfinal_clock_and_process_checks_are_not_cached(board, monkeypatch):
    _, job, _ = board
    meta = json.loads((job / 'meta.json').read_text())
    monkeypatch.setattr(ut.time, 'time', lambda: meta['created'] + 1)
    with patch.object(ut, '_runner_gone', return_value=False) as process:
        for _ in range(4):
            ut.sweep_jobs()
        assert process.call_count == 4
        monkeypatch.setattr(ut.time, 'time', lambda: meta['created'] + ut.LAUNCH_GRACE_S + 1)
        ut.sweep_jobs()
    assert ut.read_status(job)['status'] == 'abandoned'


@pytest.mark.parametrize('outcome', ['unavailable', 'contention', 'delivered'])
def test_session_delivery_is_not_cached_as_success(board, monkeypatch, outcome):
    _, job, _ = board
    session_owner(job)
    end(job)
    completion = ut._completion_module()
    calls = []
    def attempt(*args):
        calls.append(True)
        if outcome == 'unavailable':
            raise completion.Unavailable('test')
        if outcome == 'delivered':
            (job / 'completion-receipt.json').write_text('{"status":"admitted"}')
    monkeypatch.setattr(completion, 'deliver', attempt)
    for _ in range(4):
        ut.sweep_jobs()
    assert len(calls) == (1 if outcome == 'delivered' else 4)
    assert (job in ut._SWEEP_FINAL) == (outcome == 'delivered')
    if outcome == 'delivered':
        (job / 'completion-receipt.json').unlink()
        ut.sweep_jobs()
        assert len(calls) == 2


def test_nonfinal_transition_checks_clock_even_when_old_owner_db_unavailable(board, monkeypatch):
    path, job = settled_job(board)
    ut.sweep_jobs()
    (job / 'final.lock' / 'result.json').unlink()
    (job / 'final.lock').rmdir()
    (job / 'status.json').write_text('{"status":"waiting_for_user"}')
    monkeypatch.setattr(ut, '_sweep_db_stamp', lambda *a: (_ for _ in ()).throw(OSError('old DB unavailable')))
    meta = json.loads((job / 'meta.json').read_text())
    monkeypatch.setattr(ut.time, 'time', lambda: meta['created'] + ut.LAUNCH_GRACE_S + 1)
    with patch.object(ut, '_runner_gone', return_value=False), patch.object(ut, 'watch_once', wraps=ut.watch_once) as watch:
        ut.sweep_jobs()
    assert watch.call_count == 1
    assert ut.read_status(job)['status'] == 'abandoned'


def test_replacement_legacy_db_grants_no_authority(board):
    path, job, _ = board
    end(job)
    assert_legacy_refusal(path, job)
    replacement = path.with_name('replacement.db')
    replacement.write_bytes(path.read_bytes())
    replacement.replace(path)
    assert_legacy_refusal(path, job)

def test_missing_legacy_db_is_not_created_or_cached(board):
    path, job, _ = board
    end(job)
    path.unlink()
    assert_legacy_refusal(path, job)
    assert not path.exists()

def test_other_thread_also_refuses_legacy_observer(board):
    from concurrent.futures import ThreadPoolExecutor
    path, job, _ = board
    end(job)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(assert_legacy_refusal, path, job).result(timeout=10)

def test_removed_job_pruned_and_new_root_not_created(board, monkeypatch):
    import shutil
    _, job = settled_job(board)
    ut.sweep_jobs()
    shutil.rmtree(job)
    ut.sweep_jobs()
    assert not ut._SWEEP_FINAL
    missing = job.parent / 'missing-root'
    monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(missing))
    ut.sweep_jobs()
    assert not missing.exists()


def test_skip_leaves_job_for_next_sweep(board):
    _, job = settled_job(board)
    ut.sweep_jobs(skip=job)
    assert not ut._SWEEP_FINAL
    ut.sweep_jobs()
    assert job in ut._SWEEP_FINAL


def session_owner(job):
    meta = json.loads((job / 'meta.json').read_text())
    meta['owner'] = {'kind': 'session', 'session_id': 'synthetic-session'}
    (job / 'meta.json').write_text(json.dumps(meta))


@pytest.mark.parametrize('receipt_status', ['admitted', 'missing'])
def test_settled_session_inspected_once(board, receipt_status):
    _, job, _ = board
    session_owner(job)
    end(job)
    (job / 'completion-receipt.json').write_text(json.dumps({'status': receipt_status}))
    with patch.object(ut, 'read_status', wraps=ut.read_status) as status:
        for _ in range(8):
            ut.sweep_jobs()
    assert status.call_count == 1
