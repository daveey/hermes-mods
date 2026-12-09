"""Production Store has no automatic SQLite backend, including missing config."""
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).resolve().parents[1] / "mods_db_errors.py"
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]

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
        with pytest.raises(storage.OperationalError, match='Aurora configuration required'):
            Store(path)
    assert not path.exists()
