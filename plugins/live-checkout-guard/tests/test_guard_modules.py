"""Compatibility and generation boundaries of the split decision engine."""
import importlib.util
import logging
import os
from pathlib import Path
import py_compile
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

PLUGIN = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GuardModules(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dest = self.temp / "plugin"
        shutil.copytree(PLUGIN, self.dest, ignore=shutil.ignore_patterns("__pycache__"))
        self.enterContext(patch.dict(os.environ, LIVE_CORE_CHECKOUT="off"))

    def test_facade_retains_private_symbols_and_patchable_globals(self):
        guard = load(self.dest / "guard.py", "guard_standalone")
        for name in ("_check_git", "_tokens", "_hd_mask", "_check_update", "check_python"):
            self.assertIs(getattr(guard, name).__globals__, guard.__dict__)
        with patch.object(guard, "write_where", return_value="sentinel"):
            self.assertEqual(guard.check_file_tool("write_file", {"path": "x"}),
                             "write_file would write x, inside sentinel")
        with patch.object(guard, "_check_words", return_value=("patched", None)):
            self.assertEqual(guard.check_shell("echo hello"), "patched")

    def activate(self):
        name = "guard_module_probe_" + uuid.uuid4().hex
        module = load(self.dest / "__init__.py", name)
        self.addCleanup(sys.modules.pop, name + ".guard", None)
        return module

    def test_helper_reload_failure_removal_and_repair(self):
        module = self.activate()
        path = self.dest / "_guard_shell.py"
        source = path.read_text()
        original_facade = (self.dest / "guard.py").read_bytes()
        path.write_text(source + "\ndef check_shell(*a, **kw): return 'version-A'\n")
        py_compile.compile(str(path), doraise=True)
        stamp = path.stat()
        module._refresh_decisions()
        self.assertEqual(module.guard.check_shell("echo"), "version-A")
        path.write_text(source + "\ndef check_shell(*a, **kw): return 'version-B'\n")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1))
        module._refresh_decisions()
        self.assertEqual(module.guard.check_shell("echo"), "version-B")
        previous = module.guard
        with self.assertLogs(level=logging.WARNING) as logs:
            path.write_text("def broken(:\n")
            module._refresh_decisions()
            module._refresh_decisions()
        self.assertEqual(len(logs.records), 1)
        self.assertIs(module.guard, previous)
        with self.assertLogs(level=logging.WARNING):
            path.unlink()
            module._refresh_decisions()
        self.assertIs(module.guard, previous)
        path.write_text(source)
        module._refresh_decisions()
        self.assertIsNot(module.guard, previous)
        self.assertIsNone(module.guard.check_shell("echo"))
        self.assertEqual((self.dest / "guard.py").read_bytes(), original_facade)

    def test_helper_edit_during_reload_retains_previous_generation(self):
        module = self.activate()
        path = self.dest / "_guard_shell.py"
        source = path.read_text()
        previous = module.guard
        path.write_text(source + "\ndef check_shell(*a, **kw): return 'version-A'\n")
        original_load = module._load_decision
        def racing_load():
            fresh = original_load()
            path.write_text(source + "\ndef check_shell(*a, **kw): return 'version-B'\n")
            return fresh
        with patch.object(module, "_load_decision", racing_load), self.assertLogs(level=logging.WARNING):
            module._refresh_decisions()
        self.assertIs(module.guard, previous)
        module._refresh_decisions()
        self.assertEqual(module.guard.check_shell("echo"), "version-B")
