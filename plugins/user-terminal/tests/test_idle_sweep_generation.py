"""Deleted WAL observers and quiet memo edge cases on actual current-core schema.

Local SQLite is observation only: eviction/reopen is not CP reconciliation.
There is no public current-core reader-cache registry or board recover() API;
exercise the plugin's nonblocking retirement and its polled SHM fallback rather
than silently skipping retired kanban_generation/lockguard modules.
"""
import builtins
import logging
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.requires_core

from idle_generation_fixture import board, clear_generation_cache, settled_card, ut  # noqa: F401

linux = pytest.mark.skipif(not sys.platform.startswith('linux'), reason='/proc/self/fd generation probe')


def _deleted_maps(path):
    watched = {os.path.realpath(path) + s for s in ('-wal', '-shm')}
    out = []
    for name in os.listdir('/proc/self/fd'):
        try:
            target = os.readlink(f'/proc/self/fd/{name}')
        except OSError:
            continue
        if target.endswith(' (deleted)') and target.removesuffix(' (deleted)') in watched:
            out.append(target)
    return out


def _wal_settled(board):
    path, job = settled_card(board)
    with closing(sqlite3.connect(path)) as con:
        assert con.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
    ut.sweep_jobs()
    assert job in ut._SWEEP_FINAL and str(path) in ut._SWEEP_DBS
    observer = ut._SWEEP_DBS[str(path)][1]
    assert observer.execute('PRAGMA query_only').fetchone()[0] == 1
    assert not observer.in_transaction
    with pytest.raises(sqlite3.OperationalError, match='readonly'):
        observer.execute("UPDATE tasks SET status='ready'")
    return path, job


def _lose_sidecars_and_publish(path):
    """Checkpoint fixture data before actual unlink; publish metadata in a sibling.

    Do not mutate local cards to simulate an authoritative completion. The
    externally committed user_version is an exact new-generation read oracle.
    """
    with closing(sqlite3.connect(path)) as con:
        assert con.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
    for suffix in ('-wal', '-shm'):
        os.unlink(str(path) + suffix)
    subprocess.run([sys.executable, '-c',
                    'import sqlite3,sys\n'
                    'from contextlib import closing\n'
                    'with closing(sqlite3.connect(sys.argv[1])) as c:\n'
                    '    c.execute("PRAGMA user_version=41")\n'
                    '    c.commit()\n', str(path)], check=True, timeout=30)
    assert _deleted_maps(path), 'fixture must strand the actual observer on deleted sidecars'


def _assert_current_readonly(path):
    observer = ut._SWEEP_DBS[str(path)][1]
    assert observer.execute('PRAGMA user_version').fetchone()[0] == 41
    assert observer.execute('SELECT status FROM tasks').fetchone()[0] == 'done'
    assert observer.execute('SELECT count(*) FROM task_comments').fetchone()[0] == 0
    assert observer.execute('PRAGMA query_only').fetchone()[0] == 1
    assert not observer.in_transaction
    assert not _deleted_maps(path)


@linux
def test_sweep_observer_sidecar_loss_then_core_connect_recovers(board):
    from hermes_cli.kanban_db_connect import connect
    from hermes_cli.sqlite_safe_read import has_live_connection
    path, _job = _wal_settled(board)
    tracked = has_live_connection(path)
    _lose_sidecars_and_publish(path)
    # Current core has no board reader-cache recovery registry. Explicitly
    # retire the plugin reader BEFORE opening; never claim core auto-evicts it.
    ut._sweep_evict(os.path.realpath(path))
    assert not _deleted_maps(path)
    assert str(path) not in ut._SWEEP_DBS
    with closing(connect(path)) as con:
        assert con.execute('PRAGMA user_version').fetchone()[0] == 41
        assert con.execute('SELECT status FROM tasks').fetchone()[0] == 'done'
    assert tracked, 'retained observers must participate in core byte-probe safety'
    assert not has_live_connection(path), 'retirement and close must release core tracking'


@linux
def test_polled_sweep_reconciles_after_sidecar_loss(board):
    """Next sweep observes the new generation; it does NOT mutate a local card."""
    from persistence import CapabilityUnsupported
    path, job = _wal_settled(board)
    old_generation = ut._SWEEP_DBS[str(path)][2]
    _lose_sidecars_and_publish(path)
    ut.sweep_jobs()
    assert ut._SWEEP_DBS[str(path)][2] != old_generation
    _assert_current_readonly(path)
    assert job in ut._SWEEP_FINAL
    # A local observation is not an enrollment: exact production refusal, not
    # a fake authority/classifier or an invented ready-state expectation.
    from agent.delegation_context import is_delegated_child_process_context
    delegated = is_delegated_child_process_context()
    error_type = PermissionError if delegated else CapabilityUnsupported
    expected = ('delegated child cannot mutate terminal completion authority' if delegated
                else 'completions.explicit_terminal_enrollment_required')
    with pytest.raises(error_type) as error:
        ut._terminal_reconcile_module().reconcile(
            job, job.parent.parent, ut.read_status(job), ut._completion_module().save)
    if delegated:
        assert str(error.value) == expected
    else:
        assert error.value.capability == expected
    _assert_current_readonly(path)
    assert not (job / 'terminal-result-receipt.json').exists()


@linux
def test_borrowed_sweep_observer_refuses_recovery_without_waiting(board):
    from persistence import DeletedWalGeneration
    path, _job = _wal_settled(board)
    _lose_sidecars_and_publish(path)
    result = []

    def retire():
        try:
            ut._sweep_evict(os.path.realpath(path))
            result.append('ok')
        except Exception as exc:  # noqa: BLE001 -- asserted below
            result.append(exc)

    with ut._SWEEP_DB_LOCK:
        worker = threading.Thread(target=retire, daemon=True)
        worker.start()
        worker.join(2)
        assert not worker.is_alive(), 'retirement must never wait on a borrowed observer'
        assert str(path) in ut._SWEEP_DBS
        assert _deleted_maps(path)
    assert len(result) == 1
    assert isinstance(result[0], DeletedWalGeneration)
    assert 'in use; retry' in str(result[0])
    ut._sweep_evict(os.path.realpath(path))
    ut.sweep_jobs()
    _assert_current_readonly(path)


@linux
def test_older_core_without_generation_registry_drops_on_shm_change(board, monkeypatch):
    """No registry API is fabricated: old-core imports really fail; SHM still wins."""
    original_import = builtins.__import__

    def without_retired_generation(name, *args, **kwargs):
        if name in {'hermes_cli.kanban_generation', 'hermes_cli.kanban_lockguard'}:
            raise ImportError('old core has no generation registry')
        # The historical ``from hermes_cli import kanban_generation`` form.
        if name == 'hermes_cli' and 'kanban_generation' in (kwargs.get('fromlist') or (args[2] if len(args) > 2 else ())):
            raise ImportError('old core has no generation registry')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_retired_generation)
    monkeypatch.setattr(ut, '_SWEEP_GENERATION_HOOK', False)
    path, job = _wal_settled(board)
    old_generation = ut._SWEEP_DBS[str(path)][2]
    _lose_sidecars_and_publish(path)
    ut.sweep_jobs()
    assert ut._SWEEP_DBS[str(path)][2] != old_generation
    _assert_current_readonly(path)
    assert job in ut._SWEEP_FINAL


def test_relative_skip_matches_the_absolute_job(board, monkeypatch):
    _, job = settled_card(board)
    monkeypatch.chdir(job.parent)
    ut.sweep_jobs(skip=type(job)(job.name))
    assert job not in ut._SWEEP_FINAL
    ut.sweep_jobs()
    assert job in ut._SWEEP_FINAL


@pytest.mark.parametrize('name', ['final.lock/result.json', 'meta.json', 'owner.json'])
def test_malformed_settled_file_is_rechecked_quietly(board, caplog, name):
    """Malformed readers' fallback is not memoized and does not emit warnings."""
    _, job = settled_card(board)
    (job / name).write_text('{')
    with caplog.at_level(logging.DEBUG, logger='user_terminal'), \
            patch.object(ut, 'read_status', wraps=ut.read_status) as status:
        for _ in range(3):
            ut.sweep_jobs()
    assert status.call_count == 3
    assert job not in ut._SWEEP_FINAL
    assert [r for r in caplog.records if r.name == 'user_terminal' and r.levelno >= logging.WARNING] == []
