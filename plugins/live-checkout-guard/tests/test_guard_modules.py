"""Compatibility and complete-generation reload contracts for the guard split."""
import importlib.util
import os
from pathlib import Path
import py_compile
import shutil
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load(path, name):
    # Deliberately no sys.modules entry: CLI hooks and external tests do this.
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GuardModules(unittest.TestCase):
    def test_facade_exports_private_names_and_shared_globals(self):
        first = load(ROOT / "guard.py", "standalone_guard_a")
        second = load(ROOT / "guard.py", "standalone_guard_b")
        self.assertIsNot(first._SHELL_VARS, second._SHELL_VARS)
        for name in ("check_shell", "check_python", "check_file_tool", "_tokens",
                     "_check_git", "_split_heredocs", "_check_update"):
            self.assertIs(getattr(first, name).__globals__, first.__dict__)
        with patch.object(first, "write_where", return_value="patched-root"):
            self.assertEqual(first.check_file_tool("patch", {"path": "x"}),
                             "patch would write x, inside patched-root")
        self.assertNotEqual(first.__doc__, second._Unclosed.__doc__)

    def test_helper_only_reload_ignores_pyc_and_retains_last_good(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "plugin"
            shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns("__pycache__"))
            plugin = load(dest / "__init__.py", "standalone_plugin")
            helper = dest / "_guard_shell.py"
            original = helper.read_text()
            helper.write_text(original + '\ndef check_shell(*a, **k): return "version-A"\n')
            py_compile.compile(str(helper), doraise=True)
            st = helper.stat()
            helper.write_text(original + '\ndef check_shell(*a, **k): return "version-B"\n')
            os.utime(helper, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
            plugin._refresh_decisions()
            self.assertEqual(plugin.guard.check_shell("pwd"), "version-B")
            last_good = plugin.guard
            for broken in ("syntax", "missing"):
                if broken == "syntax":
                    helper.write_text("def broken(:\n")
                else:
                    helper.unlink()
                with self.assertLogs(level="WARNING"):
                    plugin._refresh_decisions()
                self.assertIs(plugin.guard, last_good)
            helper.write_text(original)
            plugin._refresh_decisions()
            self.assertIsNot(plugin.guard, last_good)
            self.assertIsNone(plugin.guard.check_shell("pwd"))

    def test_helper_edit_during_reload_keeps_complete_previous_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "plugin"
            shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns("__pycache__"))
            plugin = load(dest / "__init__.py", "racing_plugin")
            helper = dest / "_guard_shell.py"
            original = helper.read_text()
            previous = plugin.guard
            helper.write_text(original + '\ndef check_shell(*a, **k): return "version-A"\n')
            real_load = plugin._load_decision

            def racing_load():
                fresh = real_load()
                helper.write_text(original + '\ndef check_shell(*a, **k): return "version-B"\n')
                return fresh

            with patch.object(plugin, "_load_decision", racing_load):
                with self.assertLogs(level="WARNING"):
                    plugin._refresh_decisions()
            self.assertIs(plugin.guard, previous)
            plugin._refresh_decisions()
            self.assertEqual(plugin.guard.check_shell("pwd"), "version-B")


if __name__ == "__main__":
    unittest.main()
