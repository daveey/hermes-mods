"""Production Store has no automatic SQLite backend, including missing config."""
import sqlite3
from unittest.mock import patch

import pytest
from merge_queues_under_test.store import Store


@pytest.mark.parametrize('mode', ['missing', 'disabled', 'foreign', 'custom'])
def test_runtime_store_never_opens_sqlite(tmp_path, monkeypatch, mode):
    home = tmp_path / 'home'
    path = home / 'merge-queues/history.sqlite'
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0' if mode == 'disabled' else '1')
    if mode != 'missing':
        monkeypatch.setenv('HERMES_MERGE_QUEUES_AURORA_HOME', str(home if mode != 'foreign' else tmp_path / 'foreign'))
    if mode == 'custom':
        path = tmp_path / 'custom/history.sqlite'
    with patch.object(sqlite3, 'connect', side_effect=AssertionError('runtime SQLite fallback')):
        with pytest.raises(sqlite3.OperationalError, match='Aurora configuration required'):
            Store(path)
    assert not path.exists()
