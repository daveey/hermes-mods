"""No production endpoint is used: live selection must fail closed."""
import importlib.util
import os
from pathlib import Path
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).with_name("mods_db_errors.py")
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]

import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('slack_pg_test_core', Path(__file__).with_name('core.py'))
core = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = core
spec.loader.exec_module(core)


class PgSelectionTests(unittest.TestCase):
    def test_canonical_envfile_primary_never_creates_sqlite_on_cp_failure(self):
        with TemporaryDirectory() as d, patch.dict(os.environ, {'HERMES_TEST_ISOLATION': '1'}, clear=True):
            home = Path(d) / '.hermes'
            home.mkdir()
            os.environ['HERMES_HOME'] = str(home)
            (home / 'aurora-cp.env').write_text('export HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:1\n')
            with self.assertRaises(storage.OperationalError):
                core.Store(home / 'slack-workspace').kv_set('key', 'value')
            self.assertFalse((home / 'slack-workspace' / 'observed.sqlite').exists())

    def test_profile_uses_root_config_but_disposable_path_stays_sqlite(self):
        with TemporaryDirectory() as d, patch.dict(os.environ, {'HERMES_TEST_ISOLATION': '1'}, clear=True):
            home = Path(d) / '.hermes'
            home.mkdir()
            os.environ['HERMES_HOME'] = str(home)
            (home / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:1\n')
            with self.assertRaises(storage.OperationalError):
                core.Store(home / 'profiles' / 'example' / 'slack-workspace').kv_get('key')
            from tests_sqlite_fixture import connect
            fixture = core.Store(Path(d) / 'fixture', connection_factory=connect)
            fixture.kv_set('key', {'value': 1})
            self.assertEqual(fixture.kv_get('key'), {'value': 1})


if __name__ == '__main__':
    unittest.main()
