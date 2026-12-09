"""Retired local attribution readers refuse without opening or mutating sources."""
import ast
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).parent
READERS = ("context_carry.py", "token_attribution_agg.py")


class ReaderTests(unittest.TestCase):
    def test_populated_local_sources_are_not_read_or_mutated(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'usage?#.db'
            with sqlite3.connect(source) as db:
                db.execute('CREATE TABLE sentinel (value TEXT)')
                db.execute("INSERT INTO sentinel VALUES ('preserve')")
            before = source.read_bytes()
            for reader in READERS:
                with self.subTest(reader=reader):
                    result = subprocess.run([sys.executable, str(SCRIPTS / reader), str(source), '3'],
                                            capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('retired', result.stderr.lower())
                    self.assertEqual(source.read_bytes(), before)
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()), [source.name])

    def test_missing_sources_are_not_created(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / 'missing.db'
            for reader in READERS:
                with self.subTest(reader=reader):
                    result = subprocess.run([sys.executable, str(SCRIPTS / reader), str(missing), '3'],
                                            capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('retired', result.stderr.lower())
                    self.assertFalse(missing.exists())

    def test_refusal_precedes_any_core_or_engine_import(self):
        for reader in READERS:
            with self.subTest(reader=reader):
                tree = ast.parse((SCRIPTS / reader).read_text())
                imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
                for node in imports:
                    names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or '']
                    self.assertFalse(any(name.split('.')[0] in {'sqlite3', '_sqlite3', 'aiosqlite', 'apsw', 'pysqlite3'} for name in names))
                script = "import builtins,runpy,sys\nreal=builtins.__import__\ndef veto(name,*a,**k):\n if name.split('.')[0] in {'sqlite3','_sqlite3','aiosqlite','apsw','pysqlite3','persistence_assembly'}: raise AssertionError('storage import reached')\n return real(name,*a,**k)\nbuiltins.__import__=veto\nrunpy.run_path(sys.argv[1],run_name='__main__')"
                result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(SCRIPTS / reader)],
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('retired', result.stderr.lower())
                self.assertNotIn('storage import reached', result.stderr)


if __name__ == '__main__':
    unittest.main()
