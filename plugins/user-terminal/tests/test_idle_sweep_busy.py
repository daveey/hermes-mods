"""A busy board (core ``BoardLifecycleBusy`` / SQLITE_BUSY) is a normal "retry next pass", never an ERROR.

The self-heal error detector files every ERROR record as a defect: a sweep that logged a busy board
via ``log.exception`` raised false alarms (defect plugin-efe5866d0e).
"""
import logging
import sqlite3
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.requires_core  # tests/conftest.py: skipped when no Hermes core is importable

from idle_fixture import board, ut  # noqa: F401 -- fixture
from test_idle_sweep import clear_sweep_cache
from test_completed_jobs import end  # noqa: F401 -- autouse fixture


def _errors(caplog):
    return [r for r in caplog.records if r.name == 'user_terminal' and r.levelno >= logging.ERROR]


@pytest.mark.parametrize('busy', [True, False])
def test_cp_job_observation_failures_retry_without_caching(board, caplog, busy):
    from persistence import StoreContention
    _, job, _ = board
    end(job)
    # A pending typed CP job must re-enter reconciliation on every pass.
    (job / 'terminal-enrollment.json').write_text('{}')
    exc = StoreContention() if busy else RuntimeError('observation failed')
    with caplog.at_level(logging.DEBUG, logger='user_terminal'), \
            patch.object(ut, 'watch_once', side_effect=exc) as watch, \
            patch.object(ut, '_sweep_db_stamp', wraps=ut._sweep_db_stamp) as local:
        ut.sweep_jobs()
        ut.sweep_jobs()
    assert watch.call_count == 2
    local.assert_not_called()
    assert len(_errors(caplog)) == (0 if busy else 2)
    assert job not in ut._SWEEP_FINAL
    assert not (job / 'terminal-result-receipt.json').exists()


def test_reconcile_busy_is_quiet(board, caplog):
    from persistence import StoreContention as BoardLifecycleBusy
    _, job, _ = board
    with caplog.at_level(logging.DEBUG, logger='user_terminal'), \
            patch.object(ut, 'watch_once', side_effect=BoardLifecycleBusy()):
        ut._reconcile(job)
    assert _errors(caplog) == []
    with caplog.at_level(logging.DEBUG, logger='user_terminal'), \
            patch.object(ut, 'watch_once', side_effect=sqlite3.OperationalError('disk I/O error')):
        ut._reconcile(job)
    assert len(_errors(caplog)) == 1


def test_retired_native_sqlite_errors_are_not_cp_contention():
    from persistence import DeletedWalGeneration
    locked = sqlite3.OperationalError('database table is locked')
    locked.sqlite_errorcode = sqlite3.SQLITE_LOCKED
    assert not ut._is_board_busy(locked)
    assert ut._is_board_busy(DeletedWalGeneration('retry'))
    assert not ut._is_board_busy(sqlite3.OperationalError('disk I/O error'))
    assert not ut._is_board_busy(ValueError('x'))