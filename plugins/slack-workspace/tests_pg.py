"""No production endpoint is used: live selection must fail closed."""
import importlib.util
import os
from pathlib import Path
import sqlite3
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
            with self.assertRaises(sqlite3.OperationalError):
                core.Store(home / 'slack-workspace').kv_set('key', 'value')
            self.assertFalse((home / 'slack-workspace' / 'observed.sqlite').exists())

    def test_profile_uses_root_config_but_disposable_path_stays_sqlite(self):
        with TemporaryDirectory() as d, patch.dict(os.environ, {'HERMES_TEST_ISOLATION': '1'}, clear=True):
            home = Path(d) / '.hermes'
            home.mkdir()
            os.environ['HERMES_HOME'] = str(home)
            (home / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:1\n')
            with self.assertRaises(sqlite3.OperationalError):
                core.Store(home / 'profiles' / 'example' / 'slack-workspace').kv_get('key')
            fixture = core.Store(Path(d) / 'fixture')
            fixture.kv_set('key', {'value': 1})
            self.assertEqual(fixture.kv_get('key'), {'value': 1})


if __name__ == '__main__':
    unittest.main()
