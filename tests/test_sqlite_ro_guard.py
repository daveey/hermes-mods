"""Retirement controls replacing the old read-only SQLite compatibility contract.

A read-only engine opener is no longer permitted in production, even for an
explicit existing archive path or a missing-WAL case. Engine fixtures live only
in tests; the whole-tree engine scanner owns the broader import prohibition.
"""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class SqliteRoGuard(unittest.TestCase):
    def test_shared_helper_refuses_existing_missing_and_special_paths(self):
        helper = _load('plugins/sqlite_ro.py', '_retired_ro').ro_connect
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / 'board ?#%.db'
            with sqlite3.connect(existing) as conn:
                conn.execute('CREATE TABLE t(x)')
                conn.execute('INSERT INTO t VALUES (42)')
            before = existing.read_bytes()
            missing = Path(tmp) / 'missing.db'
            for path in (existing, missing):
                with self.subTest(path=path):
                    with self.assertRaisesRegex(RuntimeError, 'retired'):
                        helper(path, timeout=1, check_same_thread=False)
            self.assertEqual(existing.read_bytes(), before)
            self.assertFalse(missing.exists())

    def test_session_rotate_is_retired(self):
        self.assertFalse((ROOT / 'plugins/session-rotate/core.py').exists())

    def test_imported_readers_cannot_restore_the_shared_opener(self):
        for rel in ('plugins/session-mentions/relay_files.py',
                    'plugins/chrome-recycle-guard/chrome_recycle.py'):
            with self.subTest(path=rel):
                module = _load(rel, '_retired_' + rel.replace('/', '_').replace('-', '_'))
                self.assertFalse(hasattr(module, '_ro_connect'))
                self.assertFalse(hasattr(module, '_sqlite_ro_connect'))


if __name__ == '__main__':
    unittest.main()