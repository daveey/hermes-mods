"""Repoptimizer discovery, hot reload, and fallback isolation."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

if __package__:
    from .repopt_test_helpers import (
        BRIDGE_PATH,
        _load_module,
    )
else:
    from repopt_test_helpers import (
        BRIDGE_PATH,
        _load_module,
    )


class RepoptimizerDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.bridge = _load_module("_test_repopt_discovery", BRIDGE_PATH)
        self.addCleanup(sys.modules.pop, "_test_repopt_discovery", None)

    def test_inaccessible_optional_candidates_return_unavailable(self):
        # Python <=3.13 propagates EACCES from is_file(); do not depend on
        # the runner having a particular user's checkout or permissions.
        with (
            mock.patch.dict(sys.modules, {"repoptimizer": None}),
            mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")),
        ):
            self.assertIsNone(self.bridge._load_repoptimizer())

    def test_inaccessible_candidate_does_not_hide_later_usable_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "code" / "repoptimizer" / "src"
            pkg = src / "repoptimizer"
            pkg.mkdir(parents=True)
            init = pkg / "__init__.py"
            init.write_text(
                "from types import SimpleNamespace\n"
                "loop_view = SimpleNamespace(build_unified_view=lambda: None)\n"
                "telemetry = SimpleNamespace(collect_snapshot=lambda: None)\n",
                encoding="utf-8",
            )

            def candidate_exists(path):
                if path == init:
                    return True
                raise PermissionError("denied")

            with (
                mock.patch.dict(sys.modules, {"repoptimizer": None}),
                mock.patch.dict("os.environ", {"REPOPT_SRC": "/unreadable/repopt/src"}),
                mock.patch.object(Path, "home", return_value=Path(tmp)),
                mock.patch.object(Path, "is_file", autospec=True, side_effect=candidate_exists),
            ):
                # Skip the inaccessible explicit candidate and import the
                # next actual source package under the fixture home.
                result = self.bridge._load_repoptimizer()
                self.assertIsNotNone(result)
                self.assertEqual(Path(result.__file__), init)

    def test_hot_reloads_repoptimizer_on_submodule_mtime_advance_and_clears_caches(self):
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "hermes_home"
            home.mkdir()
            code_dir = root / "code"
            code_dir.mkdir()
            src = root / "ext_src"
            pkg = src / "repoptimizer"
            pkg.mkdir(parents=True)

            (pkg / "__init__.py").write_text('__version__ = "0.1.9"\n', encoding="utf-8")
            (pkg / "loop_registry.py").write_text(
                "def discover(home=None, *, search_dirs=None, **kw):\n"
                "    return [{'lane': 'alpha', 'repo': 'org/alpha', 'repo_path': ''}]\n",
                encoding="utf-8",
            )
            (pkg / "telemetry.py").write_text(
                "SCHEMA_REV = 'old'\n"
                "def collect_snapshot(*a, **kw):\n"
                "    return {'rev': SCHEMA_REV}\n",
                encoding="utf-8",
            )
            (pkg / "loop_view.py").write_text(
                "from . import telemetry\n"
                "class LaneNotFound(LookupError): pass\n"
                "def build_unified_view(getter, lane_name, **kw):\n"
                "    return {'version': 2, 'lane': lane_name, 'lane_status': 'active', 'telemetry': telemetry.collect_snapshot()}\n",
                encoding="utf-8",
            )

            saved_mods = {
                k: v for k, v in sys.modules.items() if k == "repoptimizer" or k.startswith("repoptimizer.")
            }
            for k in list(saved_mods):
                sys.modules.pop(k, None)
            self.bridge._REPOPT_STAMP = None
            self.bridge.invalidate_cache()
            try:
                fake_cp = SimpleNamespace(config=lambda h: None)
                with (
                    mock.patch.dict("os.environ", {"REPOPT_SRC": str(src)}),
                    mock.patch.object(self.bridge, "_code_root", return_value=code_dir),
                    mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
                ):
                    loops_v1 = self.bridge.list_loops_and_repos(home)
                    view_v1 = self.bridge.get_loop_view(home, "alpha")
                    self.assertEqual(loops_v1["loops"][0]["lane"], "alpha")
                    self.assertEqual(view_v1["telemetry"]["rev"], "old")
                    self.assertTrue(bool(self.bridge._LIST_CACHE))
                    self.assertTrue(bool(self.bridge._VIEW_CACHE))
                    self.assertIn("repoptimizer.telemetry", sys.modules)

                    # Advance submodule mtimes without touching __init__.py
                    telem_py = pkg / "telemetry.py"
                    reg_py = pkg / "loop_registry.py"
                    prev_stat = telem_py.stat()
                    telem_py.write_text(
                        "SCHEMA_REV = 'v0.2.0-rootBlockers'\n"
                        "def collect_snapshot(*a, **kw):\n"
                        "    return {'rev': SCHEMA_REV, 'rootBlockers': [{'id': 'c1', 'fanout': 4}]}\n",
                        encoding="utf-8",
                    )
                    reg_py.write_text(
                        "def discover(home=None, *, search_dirs=None, **kw):\n"
                        "    return [\n"
                        "        {'lane': 'alpha', 'repo': 'org/alpha', 'repo_path': ''},\n"
                        "        {'lane': 'craftmax', 'repo': 'org/craftmax', 'repo_path': ''},\n"
                        "    ]\n",
                        encoding="utf-8",
                    )
                    bumped_ns = max(prev_stat.st_mtime_ns, reg_py.stat().st_mtime_ns) + 5_000_000_000
                    os.utime(telem_py, ns=(prev_stat.st_atime_ns, bumped_ns))
                    os.utime(reg_py, ns=(prev_stat.st_atime_ns, bumped_ns))

                    # Immediate call within 10s TTL must hot-reload submodules and bust caches
                    view_v2 = self.bridge.get_loop_view(home, "alpha")
                    loops_v2 = self.bridge.list_loops_and_repos(home)
                    self.assertEqual(view_v2["telemetry"]["rev"], "v0.2.0-rootBlockers")
                    self.assertEqual(view_v2["telemetry"]["rootBlockers"][0]["fanout"], 4)
                    self.assertEqual([lp["lane"] for lp in loops_v2["loops"]], ["alpha", "craftmax"])
            finally:
                for k in [k for k in list(sys.modules) if k == "repoptimizer" or k.startswith("repoptimizer.")]:
                    sys.modules.pop(k, None)
                sys.modules.update(saved_mods)
                self.bridge._REPOPT_STAMP = None
                self.bridge.invalidate_cache()

    def test_transient_broken_reload_preserves_v1_without_fallback_hijack_then_recovers_to_v2(self):
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "hermes_home"
            home.mkdir()
            code_dir = root / "code"
            code_dir.mkdir()

            # Create a competing fallback checkout under fake Path.home()/code/repoptimizer/src
            # so any accidental fallback hijack off REPOPT_SRC would visibly return 'wrong-fallback'!
            fallback_pkg = code_dir / "repoptimizer" / "src" / "repoptimizer"
            fallback_pkg.mkdir(parents=True)
            (fallback_pkg / "__init__.py").write_text('__version__ = "fallback"\n', encoding="utf-8")
            (fallback_pkg / "loop_registry.py").write_text(
                "def discover(*a, **kw): return [{'lane': 'alpha', 'repo': 'org/alpha', 'repo_path': ''}]\n",
                encoding="utf-8",
            )
            (fallback_pkg / "telemetry.py").write_text(
                "def collect_snapshot(*a, **kw): return {'rev': 'wrong-fallback'}\n",
                encoding="utf-8",
            )
            (fallback_pkg / "loop_view.py").write_text(
                "from . import telemetry\n"
                "class LaneNotFound(LookupError): pass\n"
                "def build_unified_view(getter, lane_name, **kw):\n"
                "    return {'version': 2, 'lane': lane_name, 'lane_status': 'active', 'telemetry': telemetry.collect_snapshot()}\n",
                encoding="utf-8",
            )

            src = root / "explicit_repopt_src"
            pkg = src / "repoptimizer"
            pkg.mkdir(parents=True)
            init_py = pkg / "__init__.py"
            telem_py = pkg / "telemetry.py"
            init_py.write_text('__version__ = "0.1.9"\n', encoding="utf-8")
            (pkg / "loop_registry.py").write_text(
                "def discover(*a, **kw): return [{'lane': 'alpha', 'repo': 'org/alpha', 'repo_path': ''}]\n",
                encoding="utf-8",
            )
            telem_py.write_text(
                "def collect_snapshot(*a, **kw): return {'rev': 'v1'}\n",
                encoding="utf-8",
            )
            (pkg / "loop_view.py").write_text(
                "from . import telemetry\n"
                "class LaneNotFound(LookupError): pass\n"
                "def build_unified_view(getter, lane_name, **kw):\n"
                "    return {'version': 2, 'lane': lane_name, 'lane_status': 'active', 'telemetry': telemetry.collect_snapshot()}\n",
                encoding="utf-8",
            )

            saved_mods = {
                k: v for k, v in sys.modules.items() if k == "repoptimizer" or k.startswith("repoptimizer.")
            }
            for k in list(saved_mods):
                sys.modules.pop(k, None)
            self.bridge._REPOPT_STAMP = None
            self.bridge.invalidate_cache()
            try:
                fake_cp = SimpleNamespace(config=lambda h: None)
                with (
                    mock.patch.dict("os.environ", {"REPOPT_SRC": str(src)}),
                    mock.patch.object(Path, "home", return_value=root),
                    mock.patch.object(self.bridge, "_code_root", return_value=code_dir),
                    mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
                ):
                    # 1. Load V1 from REPOPT_SRC
                    v1_view = self.bridge.get_loop_view(home, "alpha")
                    self.assertEqual(v1_view["telemetry"]["rev"], "v1")
                    v1_stamp = self.bridge._REPOPT_STAMP
                    self.assertIsNotNone(v1_stamp)
                    self.assertEqual(Path(sys.modules["repoptimizer"].__file__), init_py)

                    # 2. Simulate transient broken SyntaxError mid-git-pull with bumped mtime
                    st1 = telem_py.stat()
                    telem_py.write_text("def collect_snapshot(*a, **kw):\n    return (\n", encoding="utf-8")
                    broken_ns = max(st1.st_mtime_ns, init_py.stat().st_mtime_ns) + 5_000_000_000
                    os.utime(telem_py, ns=(st1.st_atime_ns, broken_ns))

                    # Bust TTL cache too so get_loop_view executes repoptimizer directly
                    self.bridge.invalidate_cache()
                    during_broken = self.bridge.get_loop_view(home, "alpha")
                    self.assertEqual(during_broken["telemetry"]["rev"], "v1")
                    self.assertEqual(Path(sys.modules["repoptimizer"].__file__), init_py)
                    # Stamp must stay at V1 so next valid save triggers reload
                    self.assertEqual(self.bridge._REPOPT_STAMP, v1_stamp)

                    # Also check momentary atomic rename where __init__.py is transiently missing
                    init_backup = init_py.read_text(encoding="utf-8")
                    init_py.unlink()
                    try:
                        mod_unlinked = self.bridge._load_repoptimizer()
                        self.assertIsNotNone(mod_unlinked)
                        self.assertEqual(Path(mod_unlinked.__file__), init_py)
                    finally:
                        init_py.write_text(init_backup, encoding="utf-8")

                    # 3. Valid V2 save advances mtime -> hot-reloads cleanly to V2
                    telem_py.write_text(
                        "def collect_snapshot(*a, **kw): return {'rev': 'v2-recovered'}\n",
                        encoding="utf-8",
                    )
                    v2_ns = broken_ns + 5_000_000_000
                    os.utime(telem_py, ns=(st1.st_atime_ns, v2_ns))
                    os.utime(init_py, ns=(st1.st_atime_ns, v2_ns))

                    v2_view = self.bridge.get_loop_view(home, "alpha")
                    self.assertEqual(v2_view["telemetry"]["rev"], "v2-recovered")
                    self.assertEqual(Path(sys.modules["repoptimizer"].__file__), init_py)
            finally:
                for k in [k for k in list(sys.modules) if k == "repoptimizer" or k.startswith("repoptimizer.")]:
                    sys.modules.pop(k, None)
                sys.modules.update(saved_mods)
                self.bridge._REPOPT_STAMP = None
                self.bridge.invalidate_cache()


if __name__ == "__main__":
    unittest.main()
