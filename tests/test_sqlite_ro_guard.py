"""Guard: no bare SQLite ``mode=ro`` open in plugin/skill code.

Root cause: SQLite cannot open a WAL database with ``mode=ro`` while its ``-wal`` / ``-shm`` file is absent.
Hermes writers (state.db, kanban.db) delete those files on each last-close checkpoint, so a ``mode=ro`` reader
fails at random with ``sqlite3.OperationalError: unable to open database file``. ``mode=rw`` + ``PRAGMA
query_only=ON`` opens fine, reads the same data and never creates a missing db.

Run: ``python -m pytest tests/test_sqlite_ro_guard.py`` or ``python tests/test_sqlite_ro_guard.py``.
"""
import ast
import importlib.util
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
# Spelled in two halves so this file does not trip its own scan.
NEEDLE = "mode=" + "ro"
URI_FLAG = re.compile(r"[?&]" + NEEDLE + r"\b")  # a URI flag, not prose that mentions the mode
FIX = "query_" + "only"
EXCLUDE_PREFIX = ("core/patches/",)


def _tracked(*suffixes):
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.splitlines() if f.endswith(suffixes) and not f.startswith(EXCLUDE_PREFIX)]


def _is_test(rel):
    parts = rel.split("/")
    return "tests" in parts[:-1] or parts[-1].startswith(("test_", "tests_")) or parts[-1] == "conftest.py"


def _function_offenders(text, hits):
    """(line, function, source) of each hit inside a function where neither it nor any function around it has the
    fallback. A file-wide check let a bare open pass in any file whose OTHER function had a fallback helper."""
    lines = text.splitlines()
    funcs = [f for f in ast.walk(ast.parse(text)) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))]
    bad = []
    for n, src in hits:
        around = [f for f in funcs if f.lineno <= n <= f.end_lineno]
        if around and not any(FIX in "\n".join(lines[f.lineno - 1:f.end_lineno]) for f in around):
            bad.append((n, max(around, key=lambda f: f.lineno).name, src))
    return bad


def offenders():
    """Non-comment lines holding the ro URI flag with no fallback (``query_only``) to go with them. In plugin and skill
    code a line inside a function needs the fallback in that function (or one around it); module-level lines, tests
    (which open ro on purpose) and shell scripts need it somewhere in the file."""
    bad = []
    for rel in _tracked(".py", ".sh"):
        p = ROOT / rel
        if not p.is_file():
            continue
        text = p.read_text(errors="replace")
        hits = [(n, ln.strip()) for n, ln in enumerate(text.splitlines(), 1)
                if URI_FLAG.search(ln) and not ln.lstrip().startswith("#")]
        if not hits:
            continue
        if FIX not in text:
            bad.append(f"{rel}:{hits[0][0]}: {hits[0][1][:100]}" + (f"  (+{len(hits) - 1} more)" if len(hits) > 1 else ""))
        elif rel.endswith(".py") and not _is_test(rel):
            try:
                found = _function_offenders(text, hits)
            except SyntaxError:  # newer syntax than this interpreter parses: the file-wide check above still held
                continue
            bad += [f"{rel}:{n} in {func}(): {src[:100]}" for n, func, src in found]
    return bad


def _wal_db_without_sidecars(tmp):
    """A WAL db whose -wal/-shm files are gone, as left by a writer's last-close checkpoint."""
    db = Path(tmp) / "t.db"
    c = sqlite3.connect(db)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("create table t(x)")
    c.execute("insert into t values (42)")
    c.commit()
    c.close()  # last close checkpoints and normally deletes the sidecars
    for suffix in ("-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    return db


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _plain_ro_opens(db) -> bool:
    try:
        c = sqlite3.connect(f"file:{db}?{NEEDLE}", uri=True)
        c.execute("select 1 from sqlite_master limit 1")
        c.close()
    except sqlite3.OperationalError:
        return False
    return True


class SqliteRoGuard(unittest.TestCase):
    def test_no_bare_ro_open(self):
        bad = offenders()
        self.assertEqual(bad, [], "bare ?" + NEEDLE + " opens without a query_only fallback "
                         "(use a _ro_connect helper: ro first, rw + PRAGMA query_only on OperationalError):\n  "
                         + "\n  ".join(bad))

    def test_plain_ro_fails_without_wal_sidecars_but_helper_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = _wal_db_without_sidecars(tmp)
            try:
                c = sqlite3.connect(f"file:{db}?{NEEDLE}", uri=True)
                c.execute("select 1 from sqlite_master limit 1")
                c.close()
            except sqlite3.OperationalError:
                pass
            else:
                self.skipTest("this SQLite build opens a WAL db read-only without -wal/-shm")
            for rel in ("plugins/follow-through/core.py",
                        "plugins/coach/origin_authority.py",
                        "plugins/skill-outcomes/outcomes.py"):
                helper = _load(rel, "_ro_guard_" + rel.replace("/", "_").replace("-", "_")[:-3]).__dict__.get("_ro_connect")
                self.assertIsNotNone(helper, f"{rel} has no _ro_connect")
                c = helper(db, timeout=1)
                try:
                    self.assertEqual(c.execute("select x from t").fetchall(), [(42,)])
                    with self.assertRaises(sqlite3.OperationalError):  # still read-only
                        c.execute("insert into t values (1)")
                finally:
                    c.close()

    def test_kanban_readers_open_a_board_whose_wal_sidecars_are_gone(self):
        """The coach's origin-chat lookup (a hub worker's spend approval) and the wait-chain guard read kanban.db.
        A bare ro open there raised 'unable to open database file' whenever the board's -wal/-shm were gone."""
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "kanban.db"
            c = sqlite3.connect(db)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("create table kanban_notify_subs (task_id, platform, chat_id, delivery_metadata)")
            c.execute("insert into kanban_notify_subs values ('t_1', 'hub', 'macbook/default/s1', ?)",
                      ('{"reason": "origin"}',))
            c.execute("create table tasks (id)")
            c.execute("insert into tasks values ('t_1')")
            c.commit()
            c.close()
            for suffix in ("-wal", "-shm"):
                Path(str(db) + suffix).unlink(missing_ok=True)
            if _plain_ro_opens(db):
                self.skipTest("this SQLite build opens a WAL db read-only without -wal/-shm")
            oa = _load("plugins/coach/origin_authority.py", "_ro_guard_entry_origin_authority")
            self.assertEqual(oa.card_origins("t_1", db), [("macbook", "default", "s1")])

    def test_helper_never_creates_a_missing_db(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.db"
            helper = _load("plugins/follow-through/core.py", "_ro_guard_missing")._ro_connect
            with self.assertRaises(sqlite3.OperationalError):
                helper(missing, timeout=1)
            self.assertFalse(missing.exists())

    def test_shared_sqlite_ro_helper(self):
        mod = _load("plugins/sqlite_ro.py", "_ro_guard_sqlite_ro")
        with tempfile.TemporaryDirectory() as tmp:
            db = _wal_db_without_sidecars(tmp)
            special = Path(tmp) / "board ?#%.db"
            c0 = sqlite3.connect(special)
            c0.execute("create table t(x)")
            c0.execute("insert into t values (7)")
            c0.commit()
            c0.close()

            for target, expected in ((db, [(42,)]), (special, [(7,)])):
                c = mod.ro_connect(target, timeout=1, check_same_thread=False)
                try:
                    self.assertEqual(c.execute("select x from t").fetchall(), expected)
                    self.assertEqual(c.execute("PRAGMA query_only").fetchone(), (1,))
                    with self.assertRaises(sqlite3.OperationalError):
                        c.execute("insert into t values (1)")
                finally:
                    c.close()

            missing = Path(tmp) / "missing ?#%.db"
            with self.assertRaises(sqlite3.OperationalError):
                mod.ro_connect(missing, timeout=1)
            self.assertFalse(missing.exists())

            # Failed mode=ro probe closes ro handle before falling back to mode=rw + query_only.
            real_connect = sqlite3.connect
            failed_ro = mock.Mock()
            failed_ro.execute.side_effect = sqlite3.OperationalError("missing WAL sidecar")

            def fake_connect(target, *args, **kwargs):
                if str(target).endswith("?" + NEEDLE):
                    return failed_ro
                failed_ro.close.assert_called_once_with()
                return real_connect(target, *args, **kwargs)

            with mock.patch.object(mod.sqlite3, "connect", side_effect=fake_connect):
                c = mod.ro_connect(special, timeout=1)
                try:
                    self.assertEqual(c.execute("select x from t").fetchall(), [(7,)])
                    self.assertEqual(c.execute("PRAGMA query_only").fetchone(), (1,))
                finally:
                    c.close()

            # Failed PRAGMA query_only=ON closes fallback handle and propagates.
            bad_rw = mock.Mock()
            bad_rw.execute.side_effect = sqlite3.OperationalError("cannot set query_only")
            with mock.patch.object(mod.sqlite3, "connect", side_effect=[
                sqlite3.OperationalError("ro failed"), bad_rw
            ]):
                with self.assertRaises(sqlite3.OperationalError):
                    mod.ro_connect(special, timeout=1)
            bad_rw.close.assert_called_once_with()

    def test_refactored_plugins_enforce_ro_and_query_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = _wal_db_without_sidecars(tmp)
            for rel in (
                "plugins/core-update/blockers.py",
                "plugins/core-update/summary.py",
                "plugins/user-terminal/__init__.py",
                "plugins/session-mentions/relay_files.py",
                "plugins/session-rotate/core.py",
                "plugins/kanban-honest-done/acceptance.py",
                "plugins/chrome-recycle-guard/chrome_recycle.py",
            ):
                mod = _load(rel, "_ro_guard_" + rel.replace("/", "_").replace("-", "_")[:-3])
                helper = mod.__dict__.get("_ro_connect")
                self.assertIsNotNone(helper, f"{rel} has no _ro_connect")
                c = helper(db)
                try:
                    self.assertEqual(c.execute("select x from t").fetchall(), [(42,)])
                    self.assertEqual(c.execute("PRAGMA query_only").fetchone(), (1,))
                    with self.assertRaises(sqlite3.OperationalError):
                        c.execute("insert into t values (1)")
                finally:
                    c.close()


if __name__ == "__main__":
    unittest.main()
