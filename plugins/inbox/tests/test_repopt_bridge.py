"""Unit tests for `plugins/inbox/repopt_bridge.py` and `/loops*` FastAPI routes."""
from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
BRIDGE_PATH = HERE / "repopt_bridge.py"
API_PATH = HERE / "dashboard" / "plugin_api.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_git_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").mkdir(exist_ok=True)


def _write_minimal_repopt(repo_dir: Path, lane: str, slug: str) -> None:
    (repo_dir / ".repopt" / "notes").mkdir(parents=True, exist_ok=True)
    (repo_dir / "docs" / "ideas").mkdir(parents=True, exist_ok=True)
    (repo_dir / "docs" / "specs" / "proposed").mkdir(parents=True, exist_ok=True)
    (repo_dir / "docs" / "specs" / "active").mkdir(parents=True, exist_ok=True)
    (repo_dir / "OPTIMIZE.md").write_text(f"# Optimize {slug}\n", encoding="utf-8")
    (repo_dir / "AGENTS.md").write_text("See OPTIMIZE.md and .repopt/.\n", encoding="utf-8")
    (repo_dir / ".repopt" / "SPEC_GUIDE.md").write_text("# Spec Guide\n", encoding="utf-8")
    (repo_dir / ".repopt" / "notes" / "project.md").write_text("# Project\n", encoding="utf-8")
    (repo_dir / ".repopt" / "notes" / "worker.md").write_text("# Worker\n", encoding="utf-8")
    (repo_dir / ".repopt" / "notes" / "judge.md").write_text("# Judge\n", encoding="utf-8")
    (repo_dir / "docs" / "ideas" / "README.md").write_text(
        "# Ideas\n\n| Idea | Status | Priority | Issue | Source Inspiration |\n| --- | --- | --- | --- | --- |\n",
        encoding="utf-8",
    )
    (repo_dir / ".repopt" / "repo-loop.yaml").write_text(
        f"""repo: {slug}
lane: {lane}
merge_mode: merge_queue
subsystems:
  python:
    paths: ["src/", "tests/"]
    fast_check: "python3 -m unittest"
""",
        encoding="utf-8",
    )


def _build_fake_repoptimizer():
    """Minimal faithful fake `repoptimizer` for CI runners without `~/code/repoptimizer`."""

    class LaneNotFound(LookupError):
        pass

    def _read_manifest(repo_path):
        if not repo_path:
            return None, False
        base = Path(repo_path).expanduser()
        for rel in (Path(".repopt") / "repo-loop.yaml", Path(".hermes") / "repo-loop.yaml"):
            p = base / rel
            if not p.is_file():
                continue
            data = {}
            for line in p.read_text(encoding="utf-8").splitlines():
                m = re.match(r"^(lane|repo|merge_mode):\s*(\S+)", line.strip())
                if m:
                    data[m.group(1)] = m.group(2).strip("'\"")
            return data, bool(data.get("lane"))
        return None, False

    def _discover(home=None, *, search_dirs=None, **_kw):
        out = {}
        for root in search_dirs or ():
            rp = Path(root).expanduser()
            if not rp.is_dir():
                continue
            for child in sorted(rp.iterdir(), key=lambda p: p.name):
                if not child.is_dir() or child.name.startswith((".", "_")):
                    continue
                manifest, ok = _read_manifest(str(child))
                if not ok or not manifest:
                    continue
                lane = manifest["lane"]
                out.setdefault(
                    lane,
                    {
                        "lane": lane,
                        "repo": manifest.get("repo") or child.name,
                        "repo_path": str(child),
                        "manifest_ok": True,
                        "merge_mode": manifest.get("merge_mode"),
                        "source": "scan",
                    },
                )
        return sorted(out.values(), key=lambda x: x["lane"])

    def _build_unified_view(getter, lane_name, *, loop=None, repo_dir=None, **_kw):
        matched_lane = None
        if getter is not None:
            lanes = (getter("/v1/lanes", None) or {}).get("lanes") or []
            matched_lane = next((x for x in lanes if isinstance(x, dict) and x.get("name") == lane_name), None)
        if matched_lane is None and loop is None and repo_dir is None:
            raise LaneNotFound(lane_name)
        if matched_lane is not None:
            lane_status = "paused" if matched_lane.get("paused") else "active"
        else:
            lane_status = "missing_lane"
        return {
            "version": 2,
            "lane": lane_name,
            "lane_status": lane_status,
            "header": {"banners": [], "probes": [], "pipeline": {}},
            "queue": {"proposed_specs": [], "active_specs": []},
            "telemetry": {"metrics": {"closed24h": 0}, "kaizen": {"probes": [], "specDetails": {}, "ideaCounts": {}}},
        }

    def _detect_subsystems_and_check(repo_dir):
        subs = {}
        if (repo_dir / "Cargo.toml").exists():
            subs["rust"] = {"paths": ["src/", "Cargo.toml"], "fast_check": "cargo test --workspace"}
        if (repo_dir / "pyproject.toml").exists() or (repo_dir / "setup.py").exists():
            subs["python"] = {"paths": ["src/", "tests/"], "fast_check": "python3 -m unittest"}
        if (repo_dir / "package.json").exists():
            subs["web"] = {"paths": ["package.json"], "fast_check": "npm test"}
        if not subs:
            subs["core"] = {"paths": ["src/"], "fast_check": "python3 -m unittest"}
        first_check = next(iter(subs.values()))["fast_check"]
        return subs, first_check

    def _init_repo(repo_dir, *, repo_slug=None, lane=None, merge_mode=None, merge_command=None, force=False, v2=False):
        rd = Path(repo_dir).resolve()
        eff_slug = repo_slug or f"softmax-universe/{rd.name}"
        eff_lane = lane or re.sub(r"[^a-z0-9_-]", "-", rd.name.lower()).strip("-_") or "default"
        _write_minimal_repopt(rd, lane=eff_lane, slug=eff_slug)
        if v2:
            (rd / ".repopt" / "pop-quiz.jsonl").write_text('{"id":"q1","question":"Q","answer":"A"}\n', encoding="utf-8")
        return {"ok": True, "repo": eff_slug, "lane": eff_lane, "created": [".repopt/repo-loop.yaml"], "updated": [], "skipped": []}

    def _migrate_repo(repo_dir):
        rd = Path(repo_dir).resolve()
        src = rd / ".hermes" / "repo-loop.yaml"
        dst = rd / ".repopt" / "repo-loop.yaml"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_file() and not dst.exists():
            shutil.move(str(src), str(dst))
        return {"ok": True, "moved": [".hermes/repo-loop.yaml -> .repopt/repo-loop.yaml"], "rewritten": []}

    def _run_doctor(repo_dir, *, run_probes=False, quiz=False):
        rd = Path(repo_dir).resolve()
        manifest, ok = _read_manifest(str(rd))
        return {
            "ok": bool(ok),
            "repo_dir": str(rd),
            "repo": (manifest or {}).get("repo"),
            "lane": (manifest or {}).get("lane"),
            "checks_passed": 8 if ok else 0,
            "idea_count": 0,
            "errors": [] if ok else ["missing manifest"],
            "warnings": [],
            "probes": [],
        }

    def _slugify(title):
        s = re.sub(r"^idea:\s*", "", title.strip(), flags=re.I).lower()
        s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
        return s[:64] or "untitled-idea"

    def _create_idea(repo_dir, *, title, slug=None, priority="medium", source="manual", summary="", create_github_issue=False):
        rd = Path(repo_dir).resolve()
        eff_slug = slug or _slugify(title)
        ideas_dir = rd / "docs" / "ideas"
        ideas_dir.mkdir(parents=True, exist_ok=True)
        doc_path = ideas_dir / f"{eff_slug}.md"
        if doc_path.exists():
            raise FileExistsError(f"Idea file already exists: docs/ideas/{eff_slug}.md")
        doc_path.write_text(
            f"---\nstatus: idea\npriority: {priority}\nissue: null\nsource: {source}\ncreated: 2026-01-01\n---\n\n# {title}\n\n{summary}\n",
            encoding="utf-8",
        )
        return {"slug": eff_slug, "path": f"docs/ideas/{eff_slug}.md", "issue": None, "issue_url": None}

    return SimpleNamespace(
        loop_registry=SimpleNamespace(discover=_discover, read_manifest=_read_manifest),
        loop_view=SimpleNamespace(LaneNotFound=LaneNotFound, build_unified_view=_build_unified_view),
        telemetry=SimpleNamespace(collect_snapshot=lambda *a, **kw: {}),
        init_cmd=SimpleNamespace(
            sanitize_remote_url=lambda u: (u or "").strip(),
            detect_github_slug=lambda rd: None,
            scan_workflows=lambda rd: {"files": [], "uses_merge_queue": False},
            detect_subsystems_and_check=_detect_subsystems_and_check,
            init_repo=_init_repo,
            migrate_repo=_migrate_repo,
        ),
        doctor=SimpleNamespace(run_doctor=_run_doctor),
        idea=SimpleNamespace(slugify=_slugify, create_idea=_create_idea),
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


class RepoptBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hermes_home = self.root / "hermes_home"
        self.hermes_home.mkdir()
        self.code_root = self.root / "code"
        self.code_root.mkdir()
        self.bridge = _load_module("_test_repopt_bridge", BRIDGE_PATH)
        self.bridge.invalidate_cache()
        self._repopt_patcher = None
        if self.bridge._load_repoptimizer() is None:
            fake = _build_fake_repoptimizer()
            self._repopt_patcher = mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake)
            self._repopt_patcher.start()

    def tearDown(self) -> None:
        if self._repopt_patcher is not None:
            self._repopt_patcher.stop()
        self.bridge.invalidate_cache()
        sys.modules.pop("_test_repopt_bridge", None)
        self.tmp.cleanup()

    def test_get_loop_view_singleflight_rechecks_cache_after_waiting(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        import threading

        entered = threading.Event()
        release = threading.Event()
        waiting = threading.Event()
        result = {"lane": "alpha"}
        cache_key = (str(self.hermes_home), "alpha", None)
        real_key_lock = self.bridge._key_lock

        def key_lock(locks, key):
            if entered.is_set():
                waiting.set()
            return real_key_lock(locks, key)

        def compute(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("test did not release first computation")
            with self.bridge._CACHE_LOCK:
                self.bridge._VIEW_CACHE[cache_key] = (self.bridge.time.monotonic(), result)
            return result

        with mock.patch.object(self.bridge, "_load_repoptimizer", return_value=object()), \
             mock.patch.object(self.bridge, "_key_lock", side_effect=key_lock), \
             mock.patch.object(self.bridge, "_compute_loop_view", side_effect=compute) as compute_mock:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(self.bridge.get_loop_view, self.hermes_home, "alpha")
                try:
                    self.assertTrue(entered.wait(5), "cold cache did not reach computation")
                    second = pool.submit(self.bridge.get_loop_view, self.hermes_home, "alpha")
                    self.assertTrue(waiting.wait(5), "second caller did not wait for singleflight")
                finally:
                    release.set()
                self.assertIs(first.result(timeout=5), result)
                self.assertIs(second.result(timeout=5), result)
            self.assertEqual(compute_mock.call_count, 1)
            self.assertIs(self.bridge.get_loop_view(self.hermes_home, "alpha"), result)
            self.assertEqual(compute_mock.call_count, 1)

    def _setup_sample_repos(self) -> dict[str, Path]:
        alpha = self.code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        beta = self.code_root / "beta-repo"
        _make_git_dir(beta)
        _write_minimal_repopt(beta, lane="beta", slug="softmax-universe/beta-repo")

        gamma = self.code_root / "gamma-repo"
        _make_git_dir(gamma)
        (gamma / ".hermes").mkdir()
        (gamma / "Cargo.toml").write_text("[package]\nname='gamma'\n", encoding="utf-8")
        (gamma / "pyproject.toml").write_text("[project]\nname='gamma'\n", encoding="utf-8")

        wt_ignored = self.code_root / "_wt_ignored"
        _make_git_dir(wt_ignored)

        return {"alpha": alpha, "beta": beta, "gamma": gamma, "wt": wt_ignored}

    def test_list_loops_and_repos_active_missing_lane_aurora_only_and_unconfigured(self) -> None:
        self._setup_sample_repos()
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: {
                "lanes": [
                    {
                        "name": "alpha",
                        "title": "Alpha Loop",
                        "paused": False,
                        "max_concurrent_runs": 4,
                        "running": 2,
                        "ready": 3,
                        "blocked": 1,
                        "settled": 6,
                        "total": 12,
                        "in_ci_mq": 1,
                        "closed_today": 2,
                    },
                    {
                        "name": "babybear",
                        "title": "BabyBear",
                        "paused": True,
                        "max_concurrent_runs": 2,
                        "running": 0,
                        "ready": 4,
                        "blocked": 0,
                        "settled": 10,
                        "total": 14,
                    },
                ]
            },
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        self.assertTrue(res["available"])
        self.assertTrue(res["cp_available"])

        loops_by_lane = {lp["lane"]: lp for lp in res["loops"]}
        self.assertEqual(set(loops_by_lane.keys()), {"alpha", "beta"})
        self.assertEqual(loops_by_lane["alpha"]["status"], "active")
        self.assertEqual(loops_by_lane["alpha"]["running"], 2)
        self.assertEqual(loops_by_lane["alpha"]["max_concurrent_runs"], 4)
        self.assertEqual(loops_by_lane["alpha"]["settled_pct"], 50.0)
        self.assertEqual(loops_by_lane["beta"]["status"], "missing_lane")

        self.assertEqual([x["lane"] for x in res["lanes_without_loop"]], ["babybear"])
        self.assertEqual(res["lanes_without_loop"][0]["status"], "paused")
        self.assertIn("babybear", res["aurora_lanes"])
        self.assertFalse(res["aurora_lanes"]["babybear"]["has_loop"])
        self.assertTrue(res["aurora_lanes"]["alpha"]["has_loop"])

        self.assertEqual([r["name"] for r in res["unconfigured_repos"]], ["gamma-repo"])
        gamma_entry = res["unconfigured_repos"][0]
        self.assertTrue(gamma_entry["has_non_loop_hermes_dir"])
        self.assertEqual(gamma_entry["detected_subsystems"], ["python", "rust"])

    def test_list_loops_enriches_portfolio_telemetry_from_loop_view(self) -> None:
        self._setup_sample_repos()
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: {
                "lanes": [
                    {
                        "name": "alpha",
                        "title": "Alpha Loop",
                        "paused": False,
                        "max_concurrent_runs": 1,
                        "concurrency_capped": True,
                        "max_concurrent_runs_reason": "Throttle red_main_cap=1",
                        "running": 2,
                        "ready": 0,
                        "blocked": 5,
                    }
                ]
            },
        )
        rich_view = {
            "version": 2,
            "lane": "alpha",
            "lane_status": "active",
            "header": {
                "outcomes": {"r4_fail_timeout_ratio": 0.05},
                "concurrency": {"limiter": {"kind": "concurrency", "text": "at max (2/1)"}},
                "probes": [{"id": "p1", "points": [{"passed": True}]}],
            },
            "queue": {"proposed_specs": [{"file": "docs/specs/proposed/s1.md"}], "active_specs": []},
            "active": [{"id": "c1"}, {"id": "c2"}],
            "telemetry": {
                "metrics": {
                    "done": 75,
                    "total": 100,
                    "settledPct": 75.0,
                    "running": 2,
                    "scheduled": 4,
                    "blocked": 19,
                    "remaining": 25,
                    "closedToday": 12,
                    "closed72h": 30,
                    "rollingRatePerDay": 10.0,
                    "rollingEtaDays": 2.5,
                    "cbTrippedCount": 3,
                },
                "nextFanoutGate": {"nodeKey": "c_gate", "title": "Core Gate", "downstreamCount": 9},
                "rootBlockers": [{"nodeKey": "c_gate", "title": "Core Gate", "transitiveUnblocks": 9}],
                "burnSeries": [{"label": "D1", "scope": 100, "done": 60, "rem": 40}, {"label": "D2", "scope": 100, "done": 75, "rem": 25}],
                "groups": [{"id": "g1", "total": 4, "settled": 4}, {"id": "g2", "total": "bad", "done": 1}],
                "workers": [{"name": "worker-a1", "active": 6, "max": 16}],
            },
        }
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(
                self.bridge,
                "get_loop_view",
                side_effect=lambda home, lane, **_kw: rich_view if lane == "alpha" else {},
            ),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        alpha = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        self.assertEqual(alpha["settled"], 75)
        self.assertEqual(alpha["total"], 100)
        self.assertEqual(alpha["settled_pct"], 75.0)
        self.assertEqual(alpha["closed_today"], 12)
        self.assertEqual(alpha["rolling_rate_per_day"], 10.0)
        self.assertEqual(alpha["rolling_eta_days"], 2.5)
        self.assertEqual(alpha["cb_tripped"], 3)
        self.assertEqual(alpha["pending_specs"], 1)
        self.assertEqual(alpha["r4_health"], "R4 OK")
        self.assertEqual(alpha["max_concurrent_runs_reason"], "Throttle red_main_cap=1")
        self.assertEqual(alpha["next_gate"]["title"], "Core Gate")
        self.assertEqual(alpha["root_blockers_count"], 1)
        self.assertEqual(len(alpha["burn_series"]), 2)
        self.assertEqual(alpha["groups_total"], 2)
        self.assertEqual(alpha["groups_done"], 1)
        self.assertEqual(res["workers"][0]["name"], "worker-a1")

    def test_role_mix_normalization_and_portfolio_aggregation(self) -> None:
        raw_a = {
            "window_days": 7,
            "by_role": [
                {"role": "builder", "lens": None, "runs": 10, "completed_runs": 8, "active_work_seconds": 3600.0, "input_tokens": 800_000, "output_tokens": 200_000, "cost_usd": 4.0},
                {"role": "vetter", "lens": None, "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 200_000, "output_tokens": 50_000, "cost_usd": 1.0},
            ],
            "role_series": {
                "builder": [{"bucket": 0, "runs": 4, "tokens": 400_000, "cost_usd": 1.5, "active_work_seconds": 1200.0}, {"bucket": 1, "runs": 6, "tokens": 600_000, "cost_usd": 2.5, "active_work_seconds": 2400.0}],
                "vetter": [{"bucket": 0, "runs": 2, "tokens": 100_000, "cost_usd": 0.4, "active_work_seconds": 300.0}, {"bucket": 1, "runs": 2, "tokens": 150_000, "cost_usd": 0.6, "active_work_seconds": 300.0}],
            },
        }
        raw_b = {
            "window_days": 7,
            "by_role": [
                {"role": "builder", "lens": None, "runs": 5, "completed_runs": 5, "active_work_seconds": 1800.0, "input_tokens": 500_000, "output_tokens": 250_000, "cost_usd": 3.0},
            ],
            "role_series": {
                "builder": [{"bucket": 0, "runs": 2, "tokens": 250_000, "cost_usd": 1.0, "active_work_seconds": 600.0}, {"bucket": 1, "runs": 3, "tokens": 500_000, "cost_usd": 2.0, "active_work_seconds": 1200.0}],
            },
        }
        mix_a = self.bridge._normalize_role_mix(raw_a)
        mix_b = self.bridge._normalize_role_mix(raw_b)
        self.assertIsNotNone(mix_a)
        self.assertIsNotNone(mix_b)
        self.assertEqual(len(mix_a["series"]), 2)
        self.assertEqual(mix_a["series"][0], {"bucket": 0, "runs": 6, "active_minutes": 25.0, "tokens": 500_000, "cost_usd": 1.9})
        self.assertEqual(mix_a["series"][1], {"bucket": 1, "runs": 8, "active_minutes": 45.0, "tokens": 750_000, "cost_usd": 3.1})
        agg = self.bridge._aggregate_role_mix([mix_a, mix_b])
        self.assertIsNotNone(agg)
        self.assertEqual(agg["totals"]["runs"], 19)
        self.assertEqual(agg["totals"]["active_minutes"], 100.0)
        self.assertEqual(agg["totals"]["tokens"], 2_000_000)
        self.assertEqual(agg["totals"]["cost_usd"], 8.0)
        builder = next(r for r in agg["by_role"] if r["role"] == "builder")
        self.assertEqual(builder["time_pct"], 90.0)
        self.assertEqual(builder["tokens_pct"], 87.5)
        self.assertEqual(builder["cost_pct"], 87.5)
        self.assertEqual(len(builder["series"]), 2)
        self.assertEqual(builder["series"][1]["tokens"], 1_100_000)

    def test_list_loops_builds_project_role_mixes_across_configured_and_aurora_only_lanes(self) -> None:
        self._setup_sample_repos()
        role_calls: list[str] = []

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {
                    "lanes": [
                        {"name": "alpha", "title": "Alpha Loop", "paused": False, "running": 1, "total": 5},
                        {"name": "hermes", "title": "Hermes Core", "paused": False, "running": 2, "total": 20},
                        {"name": "askeve", "title": "AskEve", "paused": True, "running": 0, "total": 4},
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                role_calls.append("alpha")
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 6, "completed_runs": 6, "active_work_seconds": 1800.0, "input_tokens": 400_000, "output_tokens": 100_000, "cost_usd": 2.5},
                        {"role": "accelerate", "runs": 2, "completed_runs": 2, "active_work_seconds": 600.0, "input_tokens": 80_000, "output_tokens": 20_000, "cost_usd": 0.5},
                    ],
                    "role_series": {
                        "builder": [{"bucket": i, "runs": 1 if i >= 8 else 0, "tokens": 50_000, "cost_usd": 0.2, "active_work_seconds": 120.0} for i in range(14)],
                        "accelerate": [{"bucket": i, "runs": 1 if i >= 12 else 0, "tokens": 10_000, "cost_usd": 0.05, "active_work_seconds": 60.0} for i in range(14)],
                    },
                }
            if path == "/v1/lanes/hermes/role-telemetry":
                role_calls.append("hermes")
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 12, "completed_runs": 11, "active_work_seconds": 5400.0, "input_tokens": 900_000, "output_tokens": 300_000, "cost_usd": 6.0},
                        {"role": "retro", "runs": 3, "completed_runs": 3, "active_work_seconds": 600.0, "input_tokens": 150_000, "output_tokens": 50_000, "cost_usd": 1.0},
                    ],
                    "role_series": {
                        "builder": [{"bucket": i, "runs": 1, "tokens": 100_000, "cost_usd": 0.5, "active_work_seconds": 360.0} for i in range(14)],
                        "retro": [{"bucket": i, "runs": 0, "tokens": 10_000, "cost_usd": 0.05, "active_work_seconds": 30.0} for i in range(14)],
                    },
                }
            if path == "/v1/lanes/askeve/role-telemetry":
                role_calls.append("askeve")
                return {"window_days": 7, "by_role": [], "role_series": {}}
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", return_value={"version": 2, "lane": "alpha", "lane_status": "active"}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        # Each active Aurora lane is fetched once; missing_lane `beta` is skipped
        self.assertEqual(sorted(role_calls), ["alpha", "askeve", "hermes"])

        # Sorted descending by active_minutes: hermes (100m) then alpha (40m); empty askeve omitted
        pmixes = res["project_role_mixes"]
        self.assertEqual([p["lane"] for p in pmixes], ["hermes", "alpha"])
        self.assertEqual(pmixes[0]["title"], "Hermes Core")
        self.assertFalse(pmixes[0]["has_loop"])
        self.assertEqual(pmixes[0]["status"], "active")
        self.assertEqual(len(pmixes[0]["series"]), 14)
        self.assertEqual(pmixes[0]["series"][0]["active_minutes"], 6.5)

        self.assertEqual(pmixes[1]["title"], "Alpha Loop")
        self.assertTrue(pmixes[1]["has_loop"])
        self.assertEqual(len(pmixes[1]["series"]), 14)
        self.assertEqual(pmixes[1]["series"][13]["runs"], 2)

        # Attached to loops, aurora_lanes, and lanes_without_loop
        alpha_loop = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        beta_loop = next(lp for lp in res["loops"] if lp["lane"] == "beta")
        self.assertIn("role_mix", alpha_loop)
        self.assertNotIn("role_mix", beta_loop)
        self.assertIn("role_mix", res["aurora_lanes"]["hermes"])
        self.assertNotIn("role_mix", res["aurora_lanes"]["askeve"])
        hermes_no_loop = next(x for x in res["lanes_without_loop"] if x["lane"] == "hermes")
        self.assertIn("role_mix", hermes_no_loop)

        # Portfolio role_mix sums alpha + hermes without double-counting alpha
        self.assertEqual(res["role_mix"]["totals"]["runs"], 23)
        self.assertEqual(res["role_mix"]["totals"]["active_minutes"], 140.0)
        self.assertEqual(res["role_mix"]["totals"]["tokens"], 2_000_000)
        self.assertEqual(res["role_mix"]["totals"]["cost_usd"], 10.0)

    def test_list_loops_shares_lanes_and_workers_and_skips_duplicate_7d_role_mix_retry(self) -> None:
        self._setup_sample_repos()
        calls: list[str] = []

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            calls.append(path)
            if path == "/v1/lanes":
                return {"lanes": [{"name": "alpha", "title": "Alpha Loop", "paused": False, "running": 1, "total": 5}]}
            if path == "/v1/workers":
                return {"workers": [{"worker_id": "w1", "status": "idle"}]}
            if path == "/v1/lanes/alpha/role-telemetry":
                raise TimeoutError("simulated timeout")
            return {}

        seen_shared: list[dict] = []

        def _fake_view(home, lane, campaign_id=None, *, _discovered=None, _raw_lane=None, _shared_responses=None):
            if _shared_responses is not None:
                seen_shared.append(dict(_shared_responses))
            return {"version": 2, "lane": lane, "lane_status": "active", "telemetry": {"roleMix": None}}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", side_effect=_fake_view),
        ):
            self.bridge.list_loops_and_repos(self.hermes_home, window="7d")

        # /v1/lanes and /v1/workers are fetched once and shared; 7d role-telemetry is not retried after get_loop_view
        self.assertEqual(calls.count("/v1/lanes"), 1)
        self.assertEqual(calls.count("/v1/workers"), 1)
        self.assertEqual(calls.count("/v1/lanes/alpha/role-telemetry"), 0)
        self.assertTrue(seen_shared)
        self.assertIn("/v1/lanes", seen_shared[0])
        self.assertIn("/v1/workers", seen_shared[0])

    def test_role_policy_propagation_and_manager_role_metadata(self) -> None:
        self._setup_sample_repos()
        lanes_calls = 0

        alpha_policy = {
            "preset": "blitz_build",
            "dials": {"build": "high", "accelerate": "high", "retro_hygiene": "low", "judge": "low", "discover": "off"},
        }
        hermes_policy = {
            "preset": "custom",
            "dials": {"build": "med", "accelerate": "high", "retro_hygiene": "high", "judge": "med", "discover": "off"},
        }

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            nonlocal lanes_calls
            if path == "/v1/lanes":
                lanes_calls += 1
                return {
                    "lanes": [
                        {
                            "name": "alpha",
                            "title": "Alpha Loop",
                            "paused": False,
                            "running": 1,
                            "total": 5,
                            "role_policy": alpha_policy,
                            "effective_role_policy": alpha_policy,
                            "role_policy_set_by": "david:inbox-ui",
                            "role_policy_set_at": "2026-12-05T01:00:00Z",
                            "role_policy_expires_at": "2026-12-06T01:00:00Z",
                        },
                        {
                            "name": "hermes",
                            "title": "Hermes Core",
                            "paused": False,
                            "running": 2,
                            "total": 20,
                            "role_policy": hermes_policy,
                            "effective_role_policy": hermes_policy,
                            "role_policy_set_by": "david:inbox-ui",
                            "role_policy_set_at": "2026-12-05T02:00:00Z",
                            "role_policy_expires_at": None,
                        },
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "manager", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                        {"role": "accelerate", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                        {"role": "builder", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                    ],
                    "role_series": {},
                }
            if path == "/v1/lanes/hermes/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 5, "completed_runs": 5, "active_work_seconds": 1200.0, "input_tokens": 100_000, "output_tokens": 20_000, "cost_usd": 1.0},
                    ],
                    "role_series": {},
                }
            if path == "/v1/lanes/alpha/situational-slug":
                return {"counts": {"running": 1, "ready": 1}}
            if path == "/v1/cards":
                return {"cards": [], "has_more": False}
            if path == "/v1/lanes/alpha/dependencies":
                return {"edges": [], "truncated": False}
            if path == "/v1/asks":
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        self.assertIn("manager", self.bridge.ROLE_ORDER)
        self.assertEqual(self.bridge.ROLE_META["manager"]["color"], "#6366f1")

        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", return_value={"version": 2, "lane": "alpha", "lane_status": "active"}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        # Single /v1/lanes call — zero N+1 overhead
        self.assertEqual(lanes_calls, 1)
        by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(by_lane["alpha"]["role_policy"], alpha_policy)
        self.assertEqual(by_lane["alpha"]["effective_role_policy"], alpha_policy)
        self.assertEqual(by_lane["alpha"]["role_policy_set_by"], "david:inbox-ui")
        self.assertEqual(by_lane["alpha"]["role_policy_set_at"], "2026-12-05T01:00:00Z")
        self.assertEqual(by_lane["alpha"]["role_policy_expires_at"], "2026-12-06T01:00:00Z")
        self.assertEqual(by_lane["hermes"]["role_policy"], hermes_policy)
        # Canonical tie-break ordering places builder, accelerate, manager cleanly
        self.assertEqual([r["role"] for r in by_lane["alpha"]["by_role"]], ["builder", "accelerate", "manager"])

        # Single-loop view attaches role_policy fields onto telemetry.rolesAndRoi without N+1
        self.bridge.invalidate_cache()
        lanes_calls = 0
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            view = self.bridge.get_loop_view(self.hermes_home, "alpha")
        self.assertEqual(lanes_calls, 1)
        rr = view["telemetry"]["rolesAndRoi"]
        self.assertEqual(rr["role_policy"], alpha_policy)
        self.assertEqual(rr["effective_role_policy"], alpha_policy)
        self.assertEqual(rr["role_policy_set_by"], "david:inbox-ui")
        self.assertEqual(rr["role_policy_expires_at"], "2026-12-06T01:00:00Z")

    def test_concurrency_pin_fields_propagated_to_project_role_mixes(self) -> None:
        self._setup_sample_repos()
        lanes_calls = 0

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            nonlocal lanes_calls
            if path == "/v1/lanes":
                lanes_calls += 1
                return {
                    "lanes": [
                        {
                            "name": "alpha",
                            "title": "Alpha Loop",
                            "paused": False,
                            "running": 2,
                            "total": 10,
                            "max_concurrent_runs": 12,
                            "max_concurrent_runs_set_by": "david",
                            "max_concurrent_runs_reason": "burst for launch",
                            "max_concurrent_runs_expires_at": "2026-12-06T08:00:00Z",
                        },
                        {
                            "name": "hermes",
                            "title": "Hermes Core",
                            "paused": False,
                            "running": 1,
                            "total": 8,
                            "max_concurrent_runs": 1,
                            "max_concurrent_runs_set_by": "repopt:watch-main",
                            "max_concurrent_runs_reason": "red_main_cap=1",
                            "max_concurrent_runs_expires_at": None,
                        },
                    ]
                }
            if path in ("/v1/lanes/alpha/role-telemetry", "/v1/lanes/hermes/role-telemetry"):
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 4, "completed_runs": 4, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.4},
                    ],
                    "role_series": {},
                }
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", return_value={"version": 2, "lane": "alpha", "lane_status": "active"}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        self.assertEqual(lanes_calls, 1)
        by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs"], 12)
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs_set_by"], "david")
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs_reason"], "burst for launch")
        self.assertEqual(by_lane["alpha"]["max_concurrent_runs_expires_at"], "2026-12-06T08:00:00Z")

        self.assertEqual(by_lane["hermes"]["max_concurrent_runs"], 1)
        self.assertEqual(by_lane["hermes"]["max_concurrent_runs_set_by"], "repopt:watch-main")
        self.assertEqual(by_lane["hermes"]["max_concurrent_runs_reason"], "red_main_cap=1")
        self.assertIsNone(by_lane["hermes"]["max_concurrent_runs_expires_at"])

    def test_role_roi_propagation_and_older_cp_fallback(self) -> None:
        self._setup_sample_repos()
        alpha_roi = {
            "judge": {"reviews_total": 8, "revisions_requested": 3, "catch_rate_pct": 37.5},
            "retro": {"cards_done": 4, "runs": 5, "avg_runs_per_card": 1.25, "net_loc_delta": -42, "loc_samples": 4},
            "scout": {
                "cards_done": 2,
                "proposals_total": 5,
                "proposals_shipped": 3,
                "ship_rate_pct": 60.0,
                "friction_runs_24h": 4,
                "friction_runs_prev_24h": 8,
                "friction_delta_pct": -50.0,
            },
        }

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {
                    "lanes": [
                        {"name": "alpha", "title": "Alpha Loop", "paused": False, "running": 1, "total": 5},
                        {"name": "hermes", "title": "Hermes Core", "paused": False, "running": 1, "total": 8},
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 5, "completed_runs": 5, "active_work_seconds": 1200.0, "input_tokens": 100_000, "output_tokens": 20_000, "cost_usd": 1.0},
                    ],
                    "role_series": {},
                    "role_roi": alpha_roi,
                }
            if path == "/v1/lanes/hermes/role-telemetry":
                # Simulate older Aurora CP without `role_roi`
                return {
                    "window_days": 7,
                    "by_role": [
                        {"role": "builder", "runs": 3, "completed_runs": 3, "active_work_seconds": 600.0, "input_tokens": 50_000, "output_tokens": 10_000, "cost_usd": 0.5},
                    ],
                    "role_series": {},
                }
            if path == "/v1/lanes/alpha/situational-slug":
                return {"counts": {"running": 1, "ready": 0}}
            if path == "/v1/cards":
                return {"cards": [], "has_more": False}
            if path == "/v1/lanes/alpha/dependencies":
                return {"edges": [], "truncated": False}
            if path == "/v1/asks":
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "get_loop_view", return_value={"version": 2, "lane": "alpha", "lane_status": "active"}),
        ):
            res = self.bridge.list_loops_and_repos(self.hermes_home)

        by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(by_lane["alpha"]["role_roi"], alpha_roi)
        self.assertIsNone(by_lane["hermes"]["role_roi"])

        self.bridge.invalidate_cache()
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            view = self.bridge.get_loop_view(self.hermes_home, "alpha")
        self.assertEqual(view["telemetry"]["roleMix"]["role_roi"], alpha_roi)
        self.assertEqual(view["telemetry"]["rolesAndRoi"]["role_roi"], alpha_roi)

    def test_update_lane_role_policy_validation_and_forwarding(self) -> None:
        calls: list[tuple[str, str, Any]] = []

        def _fake_req(base, tok, method, path, params=None, body=None, timeout=8.0):
            calls.append((method, path, body))
            return {
                "name": "alpha",
                "role_policy": body.get("role_policy"),
                "effective_role_policy": body.get("role_policy"),
                "role_policy_set_by": body.get("actor"),
                "role_policy_expires_at": "2026-12-06T01:00:00Z" if body.get("role_policy_ttl_seconds") else None,
            }

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            request_json=_fake_req,
        )
        with mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp):
            res = self.bridge.update_lane_role_policy(
                self.hermes_home,
                "alpha",
                {
                    "preset": "blitz_build",
                    "dials": {"build": "high", "retro_hygiene": "low"},
                    "ttl_seconds": 21600,
                },
            )
            self.assertTrue(res["ok"])
            self.assertEqual(calls[-1][0], "PUT")
            self.assertEqual(calls[-1][1], "/v1/lanes/alpha")
            self.assertEqual(calls[-1][2]["actor"], "david:inbox-ui")
            self.assertEqual(calls[-1][2]["role_policy"]["preset"], "blitz_build")
            self.assertEqual(calls[-1][2]["role_policy"]["dials"], {"build": "high", "retro_hygiene": "low"})
            self.assertEqual(calls[-1][2]["role_policy_ttl_seconds"], 21600)

            res_clear = self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"clear": True})
            self.assertTrue(res_clear["ok"])
            self.assertEqual(calls[-1][2], {"actor": "david:inbox-ui", "clear_role_policy": True})

            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"preset": "turbo_bogus"})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"dials": {"unknown_dial": "high"}})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"dials": {"build": "max"}})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"preset": "balanced", "ttl_seconds": -5})
            with self.assertRaises(ValueError):
                self.bridge.update_lane_role_policy(self.hermes_home, "alpha", {"preset": "balanced", "ttl_seconds": True})

    def test_get_loop_view_active_missing_lane_and_unknown(self) -> None:
        self._setup_sample_repos()

        def _fake_get(base, tok, path, params=None, timeout=8.0):
            if path == "/v1/lanes":
                return {"lanes": [{"name": "alpha", "paused": False, "max_concurrent_runs": 3}]}
            if path == "/v1/lanes/alpha/situational-slug":
                return {"counts": {"running": 1, "ready": 1}}
            if path == "/v1/cards":
                return {"cards": [], "has_more": False}
            if path == "/v1/lanes/alpha/dependencies":
                return {"edges": [], "truncated": False}
            if path == "/v1/asks":
                return {"asks": []}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=_fake_get,
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            active_view = self.bridge.get_loop_view(self.hermes_home, "alpha")
            self.assertEqual(active_view["version"], 2)
            self.assertEqual(active_view["lane_status"], "active")
            self.assertIn("telemetry", active_view)
            self.assertIn("metrics", active_view["telemetry"])

            missing_view = self.bridge.get_loop_view(self.hermes_home, "beta")
            self.assertEqual(missing_view["version"], 2)
            self.assertEqual(missing_view["lane_status"], "missing_lane")
            self.assertIn("telemetry", missing_view)

            with self.assertRaises(KeyError):
                self.bridge.get_loop_view(self.hermes_home, "totally-unknown-lane")

    def test_update_lane_governor_forwards_put(self) -> None:
        calls: list[tuple] = []

        def _fake_req(base, tok, method, path, *, params=None, body=None, timeout=8.0):
            calls.append((method, path, body))
            return {"lane": "alpha", "max_concurrent_runs": body["max_concurrent_runs"], "paused": body["paused"]}

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            request_json=_fake_req,
        )
        with mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp):
            out = self.bridge.update_lane_governor(
                self.hermes_home,
                "alpha",
                {"max_concurrent_runs": 5, "paused": True, "reason": "canary pause"},
            )
        self.assertTrue(out["ok"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "PUT")
        self.assertEqual(calls[0][1], "/v1/lanes/alpha")
        self.assertEqual(
            calls[0][2],
            {"actor": "operator:desktop", "max_concurrent_runs": 5, "paused": True, "reason": "canary pause"},
        )

    def test_preview_bootstrap_and_rejects_external_paths(self) -> None:
        repos = self._setup_sample_repos()
        with mock.patch.object(self.bridge, "_code_root", return_value=self.code_root):
            with self.assertRaises(ValueError):
                self.bridge.preview_bootstrap("/tmp")
            with self.assertRaises(ValueError):
                self.bridge.preview_bootstrap(str(self.code_root / ".." / "hermes_home"))

            prev = self.bridge.preview_bootstrap(str(repos["gamma"]))
            self.assertTrue(prev["ok"])
            self.assertEqual(prev["lane"], "gamma-repo")
            self.assertTrue(prev["has_non_loop_hermes_dir"])
            self.assertEqual(prev["detected_subsystems"], ["python", "rust"])
            self.assertTrue(len(prev["probes"]) >= 2)

    def test_apply_bootstrap_protects_live_hermes_mods_and_inits_repo(self) -> None:
        repos = self._setup_sample_repos()
        live_mods = self.code_root / "hermes-mods"
        _make_git_dir(live_mods)
        cp_calls: list[tuple] = []
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            request_json=lambda base, tok, method, path, *, params=None, body=None, timeout=8.0: (
                cp_calls.append((method, path, body)) or {"ok": True}
            ),
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            blocked = self.bridge.apply_bootstrap(self.hermes_home, {"repo_path": str(live_mods)})
            self.assertFalse(blocked["ok"])
            self.assertTrue(blocked["dry_run"])
            self.assertFalse((live_mods / ".repopt").exists())

            applied = self.bridge.apply_bootstrap(self.hermes_home, {"repo_path": str(repos["gamma"]), "lane": "gamma"})
            self.assertTrue(applied["ok"])
            self.assertEqual(applied["action"], "init")
            self.assertEqual(applied["lane"], "gamma")
            self.assertTrue((repos["gamma"] / ".repopt" / "repo-loop.yaml").is_file())
            self.assertIsInstance(applied["doctor"], dict)
            self.assertGreaterEqual(applied["doctor"]["checks_passed"], 7)
            self.assertEqual(cp_calls[-1][0], "PUT")
            self.assertEqual(cp_calls[-1][1], "/v1/lanes/gamma")

    def test_create_repo_idea_and_run_repo_doctor(self) -> None:
        repos = self._setup_sample_repos()
        with mock.patch.object(self.bridge, "_code_root", return_value=self.code_root):
            idea_res = self.bridge.create_repo_idea(
                self.hermes_home,
                {"lane": "alpha", "title": "Speed up batch parser", "priority": "high", "summary": "Avoid regex rebuild"},
            )
            self.assertTrue(idea_res["ok"])
            self.assertTrue((repos["alpha"] / idea_res["path"]).is_file())

            doc_res = self.bridge.run_repo_doctor(self.hermes_home, {"lane": "alpha", "run_probes": False})
            self.assertTrue(doc_res["ok"])
            self.assertEqual(doc_res["lane"], "alpha")

    def test_v2_bootstrap_and_quiz_doctor_signature(self) -> None:
        repos = self._setup_sample_repos()
        gamma = repos["gamma"]
        alpha = repos["alpha"]
        (gamma / ".git" / "config").write_text('[remote "origin"]\n\turl = git@github.com:softmax-universe/gamma-repo.git\n', encoding="utf-8")

        init_calls: list[dict] = []
        quiz_calls: list[dict] = []

        fake_v2 = _build_fake_repoptimizer()
        orig_init = fake_v2.init_cmd.init_repo
        orig_doc = fake_v2.doctor.run_doctor

        def _init_with_v2(repo_dir, *, repo_slug=None, lane=None, merge_mode=None, merge_command=None, force=False, v2=False):
            init_calls.append({"repo_dir": Path(repo_dir), "v2": v2})
            return orig_init(repo_dir, repo_slug=repo_slug, lane=lane, merge_mode=merge_mode, merge_command=merge_command, force=force, v2=v2)

        def _doc_with_quiz(repo_dir, *, run_probes=False, quiz=False):
            quiz_calls.append({"run_probes": run_probes, "quiz": quiz})
            return orig_doc(repo_dir, run_probes=run_probes, quiz=quiz)

        fake_v2.init_cmd.init_repo = _init_with_v2
        fake_v2.doctor.run_doctor = _doc_with_quiz

        fake_cp = SimpleNamespace(
            config=lambda home: None,
            request_json=lambda *a, **kw: {"ok": True},
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_v2),
        ):
            applied = self.bridge.apply_bootstrap(self.hermes_home, {"repo_path": str(gamma), "lane": "gamma"})
            self.assertTrue(applied["ok"])
            self.assertEqual(self.bridge._read_git_origin_slug(gamma), "softmax-universe/gamma-repo")
            self.assertEqual(len(init_calls), 1)
            self.assertTrue(init_calls[0]["v2"])
            self.assertEqual(quiz_calls[-1], {"run_probes": False, "quiz": True})

            # alpha has no .repopt/pop-quiz.jsonl yet -> quiz=False
            self.bridge.run_repo_doctor(self.hermes_home, {"lane": "alpha", "run_probes": True})
            self.assertEqual(quiz_calls[-1], {"run_probes": True, "quiz": False})

            # Create .repopt/pop-quiz.jsonl in alpha -> quiz=True
            (alpha / ".repopt" / "pop-quiz.jsonl").write_text('{"id":"q1"}\n', encoding="utf-8")
            self.bridge.run_repo_doctor(self.hermes_home, {"lane": "alpha", "run_probes": False})
            self.assertEqual(quiz_calls[-1], {"run_probes": False, "quiz": True})

    def test_create_repo_idea_rejects_malicious_slugs(self) -> None:
        self._setup_sample_repos()
        with mock.patch.object(self.bridge, "_code_root", return_value=self.code_root):
            for bad_slug in ("../escape", "/tmp/pwn", "nested/path", "foo\\bar", ".."):
                with self.assertRaises(ValueError, msg=f"expected ValueError for slug={bad_slug!r}"):
                    self.bridge.create_repo_idea(
                        self.hermes_home,
                        {"lane": "alpha", "title": "Bad Slug Test", "slug": bad_slug},
                    )

    def test_decide_proposed_spec_approve_and_reject(self) -> None:
        repos = self._setup_sample_repos()
        alpha = repos["alpha"]
        prop_ok = alpha / "docs" / "specs" / "proposed" / "fast-cache.md"
        prop_ok.write_text("# Fast Cache Spec\n\nDetails.\n", encoding="utf-8")

        prop_rej = alpha / "docs" / "specs" / "proposed" / "overengineered-queue.md"
        prop_rej.write_text("# Overengineered Queue\n\nDetails.\n", encoding="utf-8")

        with mock.patch.object(self.bridge, "_code_root", return_value=self.code_root):
            with self.assertRaises(ValueError):
                self.bridge.decide_proposed_spec(
                    self.hermes_home,
                    {"lane": "alpha", "spec_file": "../escape.md", "decision": "approve"},
                )

            appr = self.bridge.decide_proposed_spec(
                self.hermes_home,
                {"lane": "alpha", "spec_file": "fast-cache.md", "decision": "approve"},
            )
            self.assertTrue(appr["ok"])
            self.assertFalse(prop_ok.exists())
            self.assertTrue((alpha / "docs" / "specs" / "active" / "fast-cache.md").is_file())

            rej = self.bridge.decide_proposed_spec(
                self.hermes_home,
                {
                    "lane": "alpha",
                    "spec_file": "overengineered-queue.md",
                    "decision": "reject",
                    "reason": "Benchmarks show zero p95 win.",
                },
            )
            self.assertTrue(rej["ok"])
            self.assertFalse(prop_rej.exists())
            idea_file = alpha / rej["idea_path"]
            self.assertTrue(idea_file.is_file())
            txt = idea_file.read_text(encoding="utf-8")
            self.assertIn("status: rejected", txt)
            self.assertIn("## Evidence & Outcome", txt)
            self.assertIn("Benchmarks show zero p95 win.", txt)

            prop_defer = alpha / "docs" / "specs" / "proposed" / "batched-writes.md"
            prop_defer.write_text(
                "---\nstatus: proposed\npriority: high\nissue: 42\n---\n\n# Batched Writes Spec\n\n## Architecture\n\nPreserve full spec body and batching invariants.\n",
                encoding="utf-8",
            )
            def_spec = self.bridge.decide_proposed_spec(
                self.hermes_home,
                {"lane": "alpha", "spec_file": "batched-writes.md", "decision": "defer", "reason": "After M4 lands."},
            )
            self.assertTrue(def_spec["ok"])
            self.assertFalse(prop_defer.exists())
            def_spec_txt = (alpha / def_spec["idea_path"]).read_text(encoding="utf-8")
            self.assertIn("status: idea", def_spec_txt)
            self.assertIn("priority: high", def_spec_txt)
            self.assertIn("issue: 42", def_spec_txt)
            self.assertIn("Preserve full spec body and batching invariants.", def_spec_txt)
            self.assertIn("After M4 lands.", def_spec_txt)

            # Pending ideas in docs/ideas/<slug>.md (status: proposed) support approve, defer/backlog, and reject
            ideas_dir = alpha / "docs" / "ideas"
            ideas_dir.mkdir(parents=True, exist_ok=True)
            readme = ideas_dir / "README.md"
            readme.write_text(
                "# Ideas\n\n| Idea | Status | Priority | Issue | Source |\n| --- | --- | --- | --- | --- |\n"
                "| [Measure Arc Rates](arc-rates.md) | `proposed` | high | #139 | `scout` |\n",
                encoding="utf-8",
            )
            idea_doc = ideas_dir / "arc-rates.md"
            idea_doc.write_text(
                "---\nstatus: proposed\npriority: high\nissue: 139\nrequires_human_choice: true\n---\n\n# Measure Arc Rates\n\nBody.\n",
                encoding="utf-8",
            )

            appr_idea = self.bridge.decide_proposed_spec(
                self.hermes_home,
                {"lane": "alpha", "spec_file": "docs/ideas/arc-rates.md", "decision": "approve"},
            )
            self.assertTrue(appr_idea["ok"])
            self.assertEqual(appr_idea["source_kind"], "idea")
            self.assertEqual(appr_idea["status"], "ready")
            appr_txt = idea_doc.read_text(encoding="utf-8")
            self.assertIn("status: ready", appr_txt)
            self.assertIn("approved_by: david", appr_txt)
            self.assertNotIn("requires_human_choice:", appr_txt)
            self.assertIn("`ready`", readme.read_text(encoding="utf-8"))

            defer_idea = self.bridge.decide_proposed_spec(
                self.hermes_home,
                {"lane": "alpha", "spec_file": "arc-rates.md", "decision": "defer"},
            )
            self.assertTrue(defer_idea["ok"])
            self.assertEqual(defer_idea["status"], "idea")
            defer_txt = idea_doc.read_text(encoding="utf-8")
            self.assertIn("status: idea", defer_txt)
            self.assertNotIn("approved_by:", defer_txt)
            self.assertIn("`idea`", readme.read_text(encoding="utf-8"))

            rej_idea = self.bridge.decide_proposed_spec(
                self.hermes_home,
                {"lane": "alpha", "spec_file": "docs/ideas/arc-rates.md", "decision": "reject", "reason": "Superseded."},
            )
            self.assertTrue(rej_idea["ok"])
            self.assertEqual(rej_idea["status"], "rejected")
            rej_txt = idea_doc.read_text(encoding="utf-8")
            self.assertIn("status: rejected", rej_txt)
            self.assertIn("Superseded.", rej_txt)
            self.assertIn("`rejected`", readme.read_text(encoding="utf-8"))

    def test_mirror_discuss_comment_best_effort(self) -> None:
        posted: list[tuple] = []
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            request_json=lambda base, tok, method, path, *, params=None, body=None, timeout=5.0: (
                posted.append((method, path, body)) or {"ok": True}
            ),
        )
        with mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp):
            ok = self.bridge.mirror_discuss_comment(self.hermes_home, "card-123", "Check worker timeout")
        self.assertTrue(ok)
        self.assertEqual(posted[0][0], "POST")
        self.assertEqual(posted[0][1], "/v1/cards/card-123/comments")
        self.assertTrue(posted[0][2]["cb_exempt"])

        failing_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            request_json=mock.Mock(side_effect=OSError("connection refused")),
        )
        with mock.patch.object(self.bridge, "_aurora_cp", return_value=failing_cp):
            ok2 = self.bridge.mirror_discuss_comment(self.hermes_home, "card-123", "Check worker timeout")
        self.assertFalse(ok2)

    def test_list_loops_propagates_role_policy_presets_from_cp(self) -> None:
        self._setup_sample_repos()
        cp_presets = {
            "blitz_build": {
                "build": "high",
                "accelerate": "high",
                "retro_hygiene": "low",
                "judge": "low",
                "discover": "off",
            },
            "balanced": {
                "build": "med",
                "accelerate": "med",
                "retro_hygiene": "med",
                "judge": "med",
                "discover": "low",
            },
            "turbo_ship": {
                "build": "high",
                "accelerate": "high",
                "retro_hygiene": "off",
                "judge": "med",
                "discover": "off",
            },
        }
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {
                    "lanes": [{"name": "alpha", "running": 1, "ready": 2, "paused": False}],
                    "role_policy_presets": cp_presets,
                }
                if path == "/v1/lanes"
                else {}
            ),
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            self.bridge.invalidate_cache()
            res = self.bridge.list_loops_and_repos(self.hermes_home)
        self.assertTrue(res["cp_available"])
        self.assertEqual(res["role_policy_presets"], cp_presets)

        # Absent role_policy_presets from CP -> None (UI falls back to built-in)
        fake_cp_no_presets = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {"lanes": [{"name": "alpha", "running": 1, "ready": 2, "paused": False}]}
                if path == "/v1/lanes"
                else {}
            ),
        )
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp_no_presets),
        ):
            self.bridge.invalidate_cache()
            res2 = self.bridge.list_loops_and_repos(self.hermes_home)
        self.assertIsNone(res2["role_policy_presets"])

    def test_proposal_decompose_preserves_cp_fallback_and_child_environment(self) -> None:
        alpha = self._setup_sample_repos()["alpha"]
        context = {
            "choice_id": "approve_build",
            "repo_path": str(alpha),
            "spec_path": "docs/specs/active/proposal.md",
        }
        # Fallback remains canonical-process-env-only, even if files/aliases exist.
        (self.hermes_home / "aurora-cp.env").write_text(
            "HERMES_AURORA_CP_URL=http://127.0.0.1:19111\n"
            "HERMES_AURORA_CP_TOKEN=file-token\n", encoding="utf-8",
        )
        cases = (
            (("http://127.0.0.1:19112", "configured-token"), "http://127.0.0.1:19113",
             "http://127.0.0.1:19112", "configured-token"),
            (None, " http://127.0.0.1:19113/ ", "http://127.0.0.1:19113/", "env-token"),
            (None, "", "http://127.0.0.1:19114/", "env-token"),
        )
        for cfg, context_url, expected_url, expected_token in cases:
            with (
                self.subTest(cfg=cfg, context_url=context_url),
                mock.patch.dict(os.environ, {
                    "HERMES_AURORA_CP_URL": " http://127.0.0.1:19114/ ",
                    "HERMES_AURORA_CP_TOKEN": " env-token ",
                    "PRESERVE_CHILD_ENV": "unchanged",
                }, clear=True),
                mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
                mock.patch.object(self.bridge, "_cp_config", return_value=cfg),
                mock.patch.object(self.bridge, "_find_repopt_bin", return_value="repopt"),
                mock.patch.object(self.bridge.subprocess, "run", return_value=SimpleNamespace(
                    returncode=0, stdout='{"created_card_ids": []}', stderr="",
                )) as run,
            ):
                thread = self.bridge.maybe_trigger_proposal_decompose(
                    {**context, "cp_url": context_url}, hermes_home=self.hermes_home,
                )
                self.assertIsNotNone(thread)
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
                run.assert_called_once()
                cmd = run.call_args.args[0]
                self.assertEqual(cmd[cmd.index("--cp-url") + 1], expected_url)
                env = run.call_args.kwargs["env"]
                self.assertEqual(env["HERMES_AURORA_CP_URL"], expected_url)
                self.assertEqual(env["HERMES_AURORA_CP_TOKEN"], expected_token)
                self.assertEqual(env["PRESERVE_CHILD_ENV"], "unchanged")

        with (
            mock.patch.dict(os.environ, {
                "HERMES_CONTROL_PLANE_URL": "http://127.0.0.1:19115",
                "HERMES_CP_API_TOKEN": "alias-token",
            }, clear=True),
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_cp_config", return_value=None),
            mock.patch.object(self.bridge, "_find_repopt_bin", return_value="repopt"),
            mock.patch.object(self.bridge.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout="{}", stderr="",
            )) as run,
        ):
            thread = self.bridge.maybe_trigger_proposal_decompose(context, hermes_home=self.hermes_home)
            self.assertIsNotNone(thread)
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())
            run.assert_called_once()
            self.assertNotIn("--cp-url", run.call_args.args[0])
            self.assertNotIn("HERMES_AURORA_CP_URL", run.call_args.kwargs["env"])
            self.assertNotIn("HERMES_AURORA_CP_TOKEN", run.call_args.kwargs["env"])

    def test_maybe_trigger_proposal_decompose_positive_noop_and_traversal(self) -> None:
        repos = self._setup_sample_repos()
        alpha = repos["alpha"]
        spec_file = alpha / "docs" / "specs" / "active" / "instant-decompose.md"
        spec_file.write_text("# Instant Decompose\n", encoding="utf-8")

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "secret-tok"),
        )

        # 1. Matching proposal ask (via lane resolution) triggers `repopt decompose ... --cp-url ... --post-cards`
        calls: list[tuple[list[str], Path]] = []

        def _ok_runner(cmd: list[str], cwd: Path):
            calls.append((cmd, cwd))
            return SimpleNamespace(
                returncode=0,
                stdout='{"spec": "docs/specs/active/instant-decompose.md", "slice_count": 3, "created_card_ids": ["c1", "c2", "c3"]}',
                stderr="",
            )

        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            with self.assertLogs("inbox.repopt_bridge", level="INFO") as cm:
                t = self.bridge.maybe_trigger_proposal_decompose(
                    {
                        "choice_id": "approve_build",
                        "card": {
                            "lane": "alpha",
                            "metadata": {"proposal_path": "docs/specs/active/instant-decompose.md"},
                        },
                    },
                    hermes_home=self.hermes_home,
                    runner=_ok_runner,
                )
                self.assertIsNotNone(t)
                assert t is not None
                self.assertTrue(t.daemon)
                t.join(timeout=5.0)
            self.assertTrue(any("spawned_cards=3" in line for line in cm.output))

        self.assertEqual(len(calls), 1)
        cmd, cwd = calls[0]
        self.assertEqual(cwd, alpha.resolve())
        self.assertEqual(cmd[1], "decompose")
        self.assertEqual(cmd[2], "docs/specs/active/instant-decompose.md")
        self.assertIn("--cp-url", cmd)
        self.assertIn("http://127.0.0.1:9999", cmd)
        self.assertIn("--post-cards", cmd)

        # 2. Non-proposal ask (no proposal_path / spec_path) -> no-op
        noop_runner = mock.Mock()
        with (
            mock.patch.object(self.bridge, "_code_root", return_value=self.code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
        ):
            res_noop = self.bridge.maybe_trigger_proposal_decompose(
                {"choice_id": "approve", "lane": "alpha", "metadata": {"role": "builder"}},
                hermes_home=self.hermes_home,
                runner=noop_runner,
            )
            self.assertIsNone(res_noop)
            noop_runner.assert_not_called()

            # 3. Non-approval choice (reject / defer_7d) -> no-op even for a proposal ask
            res_rej = self.bridge.maybe_trigger_proposal_decompose(
                {
                    "choice_id": "reject",
                    "lane": "alpha",
                    "proposal_path": "docs/specs/active/instant-decompose.md",
                },
                hermes_home=self.hermes_home,
                runner=noop_runner,
            )
            self.assertIsNone(res_rej)
            noop_runner.assert_not_called()

            # 4. Path traversal (`..`, absolute outside repo, symlink escape) -> rejected safely
            outside = self.code_root / "outside-secret.md"
            outside.write_text("# Secret\n", encoding="utf-8")
            evil_link = alpha / "docs" / "specs" / "active" / "escape-link.md"
            evil_link.symlink_to(outside)

            for bad_path in (
                "../outside-secret.md",
                "docs/specs/../../outside-secret.md",
                str(outside),
                "docs/specs/active/escape-link.md",
            ):
                res_bad = self.bridge.maybe_trigger_proposal_decompose(
                    {
                        "choice_id": "approve_build",
                        "repo_path": str(alpha),
                        "spec_path": bad_path,
                    },
                    hermes_home=self.hermes_home,
                    runner=noop_runner,
                )
                self.assertIsNone(res_bad, msg=f"expected None for unsafe spec_path={bad_path!r}")
            noop_runner.assert_not_called()

            # 5. Runner error is caught safely inside the daemon thread (never raises)
            def _boom_runner(cmd: list[str], cwd: Path):
                raise RuntimeError("repopt exploded")

            t_err = self.bridge.maybe_trigger_proposal_decompose(
                {
                    "choice_id": "approve_build",
                    "repo_path": str(alpha),
                    "spec_path": "docs/specs/active/instant-decompose.md",
                },
                hermes_home=self.hermes_home,
                runner=_boom_runner,
            )
            self.assertIsNotNone(t_err)
            assert t_err is not None
            t_err.join(timeout=5.0)

    def test_enrich_pending_idea_approvals_extracts_sections_summary_and_metadata(self) -> None:
        repos = self._setup_sample_repos()
        alpha = repos["alpha"]
        ideas_dir = alpha / "docs" / "ideas"
        ideas_dir.mkdir(parents=True, exist_ok=True)
        (ideas_dir / "arc-rates.md").write_text(
            "---\n"
            "status: proposed\n"
            "priority: high\n"
            "issue: 139\n"
            "source: scout\n"
            "created: 2026-12-08\n"
            "---\n\n"
            "# Measure Arc program parse and one-repair rates\n\n"
            "- **Subsystem:** `client_adapter`, minds\n"
            "- **Goal:** Evaluate parse pass rates across 120 realistic Minecraft building prompts.\n\n"
            "## Problem / Motivation\n\n"
            "Current prompt benchmarks do not distinguish syntax failures from world-state preconditions.\n\n"
            "## Proposed Design\n\n"
            "Add a deterministic replay harness under `evals/arc_rates.py`.\n",
            encoding="utf-8",
        )
        outside = alpha / "CHANGELOG.md"
        outside.write_text("# Should not be read\n", encoding="utf-8")

        view: dict[str, Any] = {
            "pending_idea_approvals": [
                {"file": "docs/ideas/arc-rates.md", "title": "Measure Arc program parse and one-repair rates"},
                {"file": "../CHANGELOG.md", "title": "Traversal attempt"},
                {"file": "README.md", "title": "Index table ignored"},
                {"file": "CHANGELOG.md", "title": "Outside allowed idea/spec parents"},
            ]
        }
        self.bridge._enrich_pending_idea_approvals(view, alpha)

        enriched = view["pending_idea_approvals"][0]
        self.assertEqual(enriched["priority"], "high")
        self.assertEqual(enriched["issue"], "139")
        self.assertEqual(enriched["source"], "scout")
        self.assertEqual(enriched["created"], "2026-12-08")
        self.assertEqual(
            enriched["summary"],
            "Subsystem: client_adapter, minds · Goal: Evaluate parse pass rates across 120 realistic Minecraft building prompts.",
        )
        self.assertIn("**Subsystem:** `client_adapter`", enriched["body_markdown"])
        self.assertEqual(
            [s["heading"] for s in enriched["sections"]],
            ["Context", "Problem / Motivation", "Proposed Design"],
        )
        self.assertIn("evals/arc_rates.py", enriched["sections"][2]["body"])
        self.assertNotIn("sections", view["pending_idea_approvals"][1])
        self.assertNotIn("sections", view["pending_idea_approvals"][2])
        self.assertNotIn("sections", view["pending_idea_approvals"][3])


class FastApiLoopRoutesTests(unittest.TestCase):
    def test_loop_routes_and_discuss_mirror_wiring(self) -> None:
        try:
            import fastapi
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi/httpx not installed in this python interpreter")

        api = _load_module("_test_inbox_plugin_api_loops", API_PATH)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                home = Path(tmpdir)
                mirror_evt = threading.Event()
                mirror_calls: list[tuple] = []

                def _fake_mirror(h, card_id, text, author="operator:inbox-discuss"):
                    mirror_calls.append((h, card_id, text, author))
                    mirror_evt.set()
                    return True

                fake_repopt = SimpleNamespace(
                    list_loops_and_repos=lambda h, window="7d": {
                        "available": True,
                        "cp_available": True,
                        "window": window,
                        "loops": [{"lane": "alpha", "status": "active"}],
                        "lanes_without_loop": [],
                        "aurora_lanes": {},
                        "unconfigured_repos": [],
                    },
                    get_loop_view=lambda h, lane, campaign_id=None: (
                        (_ for _ in ()).throw(KeyError(f"unknown lane: {lane}"))
                        if lane == "missing"
                        else {"version": 2, "lane_status": "active", "lane": lane, "campaign_id": campaign_id}
                    ),
                    update_lane_governor=lambda h, lane, payload: {"ok": True, "lane": lane, **payload},
                    update_lane_role_policy=lambda h, lane, payload: (
                        (_ for _ in ()).throw(ValueError("invalid preset"))
                        if payload.get("preset") == "bogus"
                        else {"ok": True, "lane": lane, "role_policy": payload}
                    ),
                    preview_bootstrap=lambda rp: (
                        (_ for _ in ()).throw(ValueError("outside ~/code"))
                        if rp == "/etc"
                        else {"ok": True, "repo_path": rp, "lane": "demo"}
                    ),
                    apply_bootstrap=lambda h, payload: {"ok": True, "action": "init", "lane": "demo"},
                    create_repo_idea=lambda h, payload: {"ok": True, "slug": "my-idea", "path": "docs/ideas/my-idea.md"},
                    run_repo_doctor=lambda h, payload: {"ok": True, "lane": payload.get("lane")},
                    decide_proposed_spec=lambda h, payload: {"ok": True, "decision": payload.get("decision")},
                    run_loops_saturate=lambda h, payload: (
                        (_ for _ in ()).throw(KeyError("unknown lane: missing"))
                        if payload.get("lane") == "missing"
                        else (_ for _ in ()).throw(ValueError("invalid lane"))
                        if payload.get("lane") == "../bad"
                        else (_ for _ in ()).throw(RuntimeError("repopt saturate timed out after 45s"))
                        if payload.get("lane") == "timeout"
                        else {"ok": True, "lane": payload.get("lane"), "spawned_count": 1, "spawned_cards": [{"lane": payload.get("lane") or "alpha", "tier": "promote"}]}
                    ),
                    mirror_discuss_comment=_fake_mirror,
                )

                fake_inbox = SimpleNamespace(
                    home=home,
                    ensure_discussion=lambda key, **kw: {"ok": True, "session_id": "sess-1", "created": False},
                    _format_discussion_messages=lambda msgs, limit=6: [],
                )

                async def _noop_changed():
                    return None

                app = fastapi.FastAPI()
                app.include_router(api.router)

                with (
                    mock.patch.object(api, "_repopt", return_value=fake_repopt),
                    mock.patch.object(api, "_inbox", return_value=fake_inbox),
                    mock.patch.object(api, "_store", return_value=SimpleNamespace()),
                    mock.patch.object(api, "_changed", side_effect=_noop_changed),
                ):
                    client = TestClient(app)

                    r = client.get("/loops")
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["loops"][0]["lane"], "alpha")

                    r = client.get("/loops/view?lane=alpha&campaign=c1")
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["version"], 2)
                    self.assertEqual(r.json()["campaign_id"], "c1")

                    self.assertEqual(client.get("/loops/view?lane=missing").status_code, 404)

                    r = client.put("/loops/alpha/governor", json={"max_concurrent_runs": 4, "paused": False})
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["max_concurrent_runs"], 4)

                    r = client.put(
                        "/loops/lanes/alpha/role-policy",
                        json={"preset": "harden_simplify", "ttl_seconds": 86400},
                    )
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["lane"], "alpha")
                    self.assertEqual(r.json()["role_policy"]["preset"], "harden_simplify")

                    r = client.post("/loops/lanes/alpha/role-policy", json={"clear": True})
                    self.assertEqual(r.status_code, 200)
                    self.assertTrue(r.json()["role_policy"]["clear"])

                    self.assertEqual(
                        client.put("/loops/lanes/alpha/role-policy", json={"preset": "bogus"}).status_code,
                        400,
                    )

                    self.assertEqual(
                        client.post("/loops/bootstrap/preview", json={"repo_path": "/etc"}).status_code,
                        400,
                    )
                    self.assertEqual(
                        client.post("/loops/bootstrap/preview", json={"repo_path": "/code/demo"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post("/loops/bootstrap", json={"repo_path": "/code/demo"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post("/loops/idea", json={"lane": "alpha", "title": "My Idea"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post("/loops/doctor", json={"lane": "alpha"}).status_code,
                        200,
                    )
                    self.assertEqual(
                        client.post(
                            "/loops/spec-decision",
                            json={"lane": "alpha", "spec_file": "x.md", "decision": "approve"},
                        ).status_code,
                        200,
                    )

                    r_sat_all = client.post("/loops/saturate")
                    self.assertEqual(r_sat_all.status_code, 200)
                    self.assertIsNone(r_sat_all.json()["lane"])
                    self.assertEqual(r_sat_all.json()["spawned_count"], 1)

                    r_sat_one = client.post("/loops/saturate", json={"lane": "alpha"})
                    self.assertEqual(r_sat_one.status_code, 200)
                    self.assertEqual(r_sat_one.json()["lane"], "alpha")

                    self.assertEqual(client.post("/loops/saturate", json={"lane": "../bad"}).status_code, 400)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "missing"}).status_code, 404)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "timeout"}).status_code, 503)

                    r = client.post(
                        "/discuss",
                        json={
                            "target_key": "card:c_42",
                            "title": "Fix timeout",
                            "message": "Please inspect worker logs",
                            "context": {"card_id": "c_42"},
                        },
                    )
                    self.assertEqual(r.status_code, 200)
                    self.assertTrue(mirror_evt.wait(timeout=2.0))
                    self.assertEqual(mirror_calls[0][1], "c_42")
                    self.assertEqual(mirror_calls[0][2], "Please inspect worker logs")

                    # POST /decide approval on a proposal ask triggers instant decompose non-blockingly
                    decompose_calls: list[dict] = []
                    fake_repopt.is_proposal_approval_choice = lambda cid, cact=None: str(cid or "").startswith("approve")
                    fake_repopt.has_proposal_spec_path = lambda ctx: bool(
                        isinstance(ctx, dict)
                        and isinstance(ctx.get("metadata"), dict)
                        and ctx["metadata"].get("proposal_path")
                    )
                    fake_repopt.maybe_trigger_proposal_decompose = lambda ctx, *, hermes_home: decompose_calls.append(ctx)

                    fake_aa = SimpleNamespace(
                        AuroraAsksError=RuntimeError,
                        submit_decide=lambda **kw: {
                            "ok": True,
                            "state": "delivered",
                            "ask_id": kw.get("ask_id"),
                            "card_id": kw.get("card_id"),
                            "result": {"ok": True},
                        },
                    )
                    with mock.patch.object(api, "_aurora_asks", return_value=fake_aa):
                        r_dec = client.post(
                            "/decide",
                            json={
                                "askId": "ask-prop-1",
                                "cardId": "card-prop-1",
                                "choiceId": "approve_build",
                                "metadata": {
                                    "proposal_path": "docs/specs/active/foo.md",
                                    "lane": "alpha",
                                },
                            },
                        )
                    self.assertEqual(r_dec.status_code, 200)
                    self.assertEqual(len(decompose_calls), 1)
                    self.assertEqual(decompose_calls[0]["choice_id"], "approve_build")

                    # POST /loops/saturate covers 200 (empty body + lane), 400 invalid payload/lane, 404 unknown lane, and 503 timeout
                    saturate_calls: list[dict] = []

                    def _fake_saturate(home_arg, payload_arg):
                        saturate_calls.append(dict(payload_arg))
                        lane_val = payload_arg.get("lane")
                        if lane_val == "bad/lane":
                            raise ValueError("invalid lane name")
                        if lane_val == "missing":
                            raise KeyError("unknown lane: missing")
                        if lane_val == "timeout":
                            raise RuntimeError("repopt saturate timed out after 45s")
                        return {"ok": True, "lane": lane_val, "spawned_count": 1, "spawned_cards": [{"lane": lane_val or "alpha"}]}

                    fake_repopt.run_loops_saturate = _fake_saturate
                    r_sat_all = client.post("/loops/saturate")
                    self.assertEqual(r_sat_all.status_code, 200)
                    self.assertEqual(r_sat_all.json()["spawned_count"], 1)
                    self.assertEqual(saturate_calls[-1], {})

                    r_sat_lane = client.post("/loops/saturate", json={"lane": "alpha"})
                    self.assertEqual(r_sat_lane.status_code, 200)
                    self.assertEqual(r_sat_lane.json()["lane"], "alpha")

                    self.assertEqual(client.post("/loops/saturate", json=["not-a-dict"]).status_code, 422)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "bad/lane"}).status_code, 400)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "missing"}).status_code, 404)
                    self.assertEqual(client.post("/loops/saturate", json={"lane": "timeout"}).status_code, 503)
        finally:
            sys.modules.pop("_test_inbox_plugin_api_loops", None)


    def test_compute_factory_share_splits_hermes_product_and_default(self):
        rb = _load_module("_test_repopt_bridge_factory_share", BRIDGE_PATH)
        try:
            res = rb._compute_factory_share(
                [
                    {"lane": "hermes", "totals": {"active_minutes": 180.0, "runs": 40}},
                    {"lane": "babybear", "totals": {"active_minutes": 240.0, "runs": 50}},
                    {"lane": "coglet", "totals": {"active_minutes": 120.0, "runs": 20}},
                    {"lane": "default", "totals": {"active_minutes": 60.0, "runs": 10}},
                ],
                window="1d",
                window_hours=24,
            )
            self.assertIsNotNone(res)
            self.assertEqual(res["window"], "1d")
            self.assertEqual(res["hermes_pct"], 30.0)
            self.assertEqual(res["product_pct"], 60.0)
            self.assertEqual(res["default_pct"], 10.0)
            self.assertEqual(res["hermes_runs"], 40)
            self.assertEqual(res["product_runs"], 70)
            self.assertIsNone(rb._compute_factory_share([]))
        finally:
            sys.modules.pop("_test_repopt_bridge_factory_share", None)


class LoopHeartbeatsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "hermes_home"
        self.home.mkdir(parents=True)
        self.bridge = _load_module("_test_repopt_heartbeats", BRIDGE_PATH)
        self.bridge.invalidate_cache()

    def tearDown(self) -> None:
        self.bridge.invalidate_cache()
        sys.modules.pop("_test_repopt_heartbeats", None)
        self.tmp.cleanup()

    def test_graceful_fallback_when_files_absent(self) -> None:
        with mock.patch.object(sys, "platform", "darwin"):
            res = self.bridge._collect_loop_heartbeats(self.home, ["babybear"], now=1_700_000_000.0)
        sh = res["system_health"]
        self.assertIsNone(sh["gateway"])
        self.assertFalse(sh["watch_main"]["present"])
        self.assertFalse(sh["watch_main"]["stale"])
        self.assertEqual(sh["degraded_count"], 0)
        self.assertEqual(sh["alerts"], [])
        self.assertEqual(
            res["per_lane"]["babybear"],
            {"manager": None, "watch_main": None, "stalled": False, "status": "ok"},
        )

    def test_healthy_state_across_watch_main_cron_and_gateway(self) -> None:
        import json

        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        (self.home / "state").mkdir(parents=True)
        (self.home / "cron").mkdir(parents=True)
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": "2026-12-06T15:58:00Z",
                "lanes": {
                    "babybear": {
                        "ok": True,
                        "action": "steady",
                        "main_state": "green",
                        "error": None,
                        "consecutive_errors": 0,
                        "last_run_at": "2026-12-06T15:58:00Z",
                        "last_ok_at": "2026-12-06T15:58:00Z",
                    }
                },
            }),
            encoding="utf-8",
        )
        (self.home / "cron" / "jobs.json").write_text(
            json.dumps({
                "jobs": [
                    {
                        "id": "job-bb-1",
                        "name": "repo-manager-babybear",
                        "enabled": True,
                        "schedule": {"kind": "interval", "minutes": 120},
                        "last_status": "ok",
                        "last_run_at": "2026-12-06T15:42:00Z",
                        "last_error": None,
                        "failure_streak": 0,
                    }
                ]
            }),
            encoding="utf-8",
        )
        fake_proc = SimpleNamespace(
            returncode=0,
            stdout=(
                "ActiveState=active\n"
                "SubState=running\n"
                "NRestarts=0\n"
                "ActiveEnterTimestamp=Sun 2026-12-06 10:00:00 UTC\n"
            ),
        )
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(self.bridge.subprocess, "run", return_value=fake_proc),
        ):
            res = self.bridge._collect_loop_heartbeats(self.home, ["babybear"], now=now_ts)

        sh = res["system_health"]
        self.assertEqual(sh["degraded_count"], 0)
        self.assertEqual(sh["alerts"], [])
        self.assertFalse(sh["gateway"]["degraded"])
        self.assertFalse(sh["gateway"]["crash_looping"])
        self.assertTrue(sh["watch_main"]["present"])
        self.assertFalse(sh["watch_main"]["stale"])
        self.assertAlmostEqual(sh["watch_main"]["age_s"], 120.0, places=1)

        bb = res["per_lane"]["babybear"]
        self.assertEqual(bb["status"], "ok")
        self.assertFalse(bb["stalled"])
        self.assertFalse(bb["manager"]["stale"])
        self.assertEqual(bb["manager"]["consecutive_failures"], 0)
        self.assertTrue(bb["watch_main"]["ok"])
        self.assertFalse(bb["watch_main"]["stale"])

    def test_failing_cron_consecutive_failures_and_stale(self) -> None:
        import json

        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        (self.home / "cron").mkdir(parents=True)
        (self.home / "cron" / "jobs.json").write_text(
            json.dumps({
                "jobs": [
                    {
                        "id": "job-bb-fail",
                        "name": "repo-manager-babybear",
                        "enabled": True,
                        "schedule": {"kind": "interval", "minutes": 120},
                        "last_status": "error",
                        "last_run_at": "2026-12-06T14:00:00Z",
                        "last_success_at": "2026-12-06T10:00:00Z",
                        "last_error": "Subscription quota unavailable",
                        "failure_streak": 3,
                    }
                ]
            }),
            encoding="utf-8",
        )
        with mock.patch.object(sys, "platform", "darwin"):
            res = self.bridge._collect_loop_heartbeats(self.home, ["babybear"], now=now_ts)

        bb = res["per_lane"]["babybear"]
        self.assertEqual(bb["status"], "error")
        self.assertTrue(bb["stalled"])
        self.assertEqual(bb["manager"]["consecutive_failures"], 3)
        self.assertTrue(bb["manager"]["stale"])
        self.assertAlmostEqual(bb["manager"]["last_success_age_s"], 21600.0, places=1)
        self.assertEqual(bb["manager"]["last_error"], "Subscription quota unavailable")

        alerts = res["system_health"]["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["source"], "manager")
        self.assertEqual(alerts[0]["severity"], "error")
        self.assertIn("x3", alerts[0]["title"])
        self.assertIn("Subscription quota unavailable", alerts[0]["detail"])

    def test_watch_main_error_and_stale_over_10m(self) -> None:
        import json

        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        (self.home / "state").mkdir(parents=True)
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": "2026-12-06T15:40:00Z",  # 20m ago (> 600s)
                "lanes": {
                    "hermes": {
                        "ok": False,
                        "action": "error",
                        "main_state": "unknown",
                        "error": "gh api rate limit exceeded",
                        "consecutive_errors": 2,
                        "last_run_at": "2026-12-06T15:40:00Z",
                        "last_ok_at": "2026-12-06T15:00:00Z",
                    }
                },
            }),
            encoding="utf-8",
        )
        with mock.patch.object(sys, "platform", "darwin"):
            res = self.bridge._collect_loop_heartbeats(self.home, ["hermes"], now=now_ts)

        sh = res["system_health"]
        self.assertTrue(sh["watch_main"]["stale"])
        self.assertAlmostEqual(sh["watch_main"]["age_s"], 1200.0, places=1)
        self.assertEqual(sh["degraded_count"], 2)
        alert_ids = {a["id"] for a in sh["alerts"]}
        self.assertEqual(alert_ids, {"watch-main:global", "watch-main:hermes"})
        lane_alert = next(a for a in sh["alerts"] if a["id"] == "watch-main:hermes")
        self.assertEqual(lane_alert["severity"], "error")
        self.assertIn("gh api rate limit exceeded", lane_alert["detail"])

        h = res["per_lane"]["hermes"]
        self.assertEqual(h["status"], "error")
        self.assertTrue(h["stalled"])
        self.assertFalse(h["watch_main"]["ok"])
        self.assertTrue(h["watch_main"]["stale"])

    def test_gateway_crash_loop_detection(self) -> None:
        now_ts = 1_796_572_800.0  # 2026-12-06T16:00:00Z
        fake_proc = SimpleNamespace(
            returncode=0,
            stdout=(
                "ActiveState=active\n"
                "SubState=running\n"
                "NRestarts=7\n"
                "ActiveEnterTimestamp=Sun 2026-12-06 15:59:30 UTC\n"
            ),
        )
        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch.object(self.bridge.subprocess, "run", return_value=fake_proc),
        ):
            res = self.bridge._collect_loop_heartbeats(self.home, [], now=now_ts)

        gw = res["system_health"]["gateway"]
        self.assertIsNotNone(gw)
        self.assertTrue(gw["crash_looping"])
        self.assertTrue(gw["degraded"])
        self.assertEqual(gw["n_restarts"], 7)
        self.assertAlmostEqual(gw["uptime_s"], 30.0, places=1)
        self.assertEqual(res["system_health"]["degraded_count"], 1)
        self.assertEqual(res["system_health"]["alerts"][0]["source"], "gateway")
        self.assertEqual(res["system_health"]["alerts"][0]["severity"], "error")
        self.assertIn("crash-looping", res["system_health"]["alerts"][0]["title"])

    def test_cron_jobs_json_and_list_loops_attaches_system_health_and_lane_health(self) -> None:
        import json

        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        (self.home / "cron").mkdir(parents=True)
        (self.home / "cron" / "jobs.json").write_text(
            json.dumps({
                "jobs": [
                    {
                        "id": "job-alpha",
                        "name": "repo-manager-alpha",
                        "enabled": True,
                        "schedule": {"kind": "interval", "minutes": 60},
                        "last_status": "error",
                        "last_run_at": "2026-12-06T14:00:00Z",
                        "last_error": "boom 2",
                        "consecutive_failures": 2,
                    }
                ]
            }),
            encoding="utf-8",
        )
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {"lanes": [{"name": "alpha", "title": "Alpha", "paused": False, "running": 1, "ready": 1, "total": 5}]}
                if path == "/v1/lanes"
                else {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 3, "completed_runs": 3, "active_work_seconds": 600.0, "input_tokens": 1000, "output_tokens": 500, "cost_usd": 0.5}],
                    "role_series": {},
                }
            ),
        )
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            res = self.bridge.list_loops_and_repos(self.home)

        self.assertIn("system_health", res)
        self.assertEqual(res["system_health"]["degraded_count"], 1)
        alpha_loop = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        alpha_pm = next(pm for pm in res["project_role_mixes"] if pm["lane"] == "alpha")
        for obj in (alpha_loop, alpha_pm):
            self.assertEqual(obj["health"]["status"], "error")
            self.assertTrue(obj["health"]["stalled"])
            self.assertEqual(obj["health"]["manager"]["consecutive_failures"], 2)
            self.assertEqual(obj["health"]["manager"]["last_error"], "boom 2")

    def test_fleet_saturation_per_lane_saturation_and_starved_alerts(self) -> None:
        from datetime import datetime, timezone
        import json

        code_root = Path(self.tmp.name) / "code"
        # alpha: starved by manifest concurrency.min_active_runs=3 (running=1, ready=1 -> 2 < 3)
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")
        (alpha / ".repopt" / "repo-loop.yaml").write_text(
            "version: 2\nlane: alpha\nrepo: softmax-universe/alpha-repo\nconcurrency:\n  min_active_runs: 3\n  research_cap: 4\n",
            encoding="utf-8",
        )
        # beta: healthy + burst_active via max_concurrent_runs_set_by == "repopt:saturate"
        beta = code_root / "beta-repo"
        _make_git_dir(beta)
        _write_minimal_repopt(beta, lane="beta", slug="softmax-universe/beta-repo")
        # gamma: red main + starved via watch-main saturation.min_active_runs=4 + burst_active via status file
        gamma = code_root / "gamma-repo"
        _make_git_dir(gamma)
        _write_minimal_repopt(gamma, lane="gamma", slug="softmax-universe/gamma-repo")
        # delta: paused lane (must be excluded from fleet totals and not marked starved)
        delta = code_root / "delta-repo"
        _make_git_dir(delta)
        _write_minimal_repopt(delta, lane="delta", slug="softmax-universe/delta-repo")

        (self.home / "state").mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": now_iso,
                "repos": {
                    "gamma": {
                        "ok": True,
                        "main_state": "red",
                        "action": "throttle",
                        "last_run_at": now_iso,
                        "saturation": {
                            "min_active_runs": 4,
                            "research_cap": 1,
                            "tier": "fix_main",
                            "burst_active": True,
                        },
                    },
                    "beta": {
                        "ok": True,
                        "main_state": "green",
                        "last_run_at": now_iso,
                    },
                },
            }),
            encoding="utf-8",
        )

        lanes_payload = [
            {"name": "alpha", "title": "Alpha", "paused": False, "running": 1, "ready": 1, "max_concurrent_runs": 4, "total": 10},
            {
                "name": "beta",
                "title": "Beta",
                "paused": False,
                "running": 5,
                "ready": 2,
                "max_concurrent_runs": 8,
                "max_concurrent_runs_set_by": "repopt:saturate",
                "total": 10,
            },
            {"name": "gamma", "title": "Gamma", "paused": False, "running": 1, "ready": 0, "max_concurrent_runs": 2, "total": 10},
            {"name": "delta", "title": "Delta", "paused": True, "running": 0, "ready": 0, "max_concurrent_runs": 6, "total": 10},
            # Aurora-only active lane rolls into fleet_saturation totals but not starved_lanes
            {"name": "ops", "title": "Ops", "paused": False, "running": 2, "ready": 3, "max_concurrent_runs": 6, "total": 10},
        ]

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {"lanes": lanes_payload}
            return {
                "window_days": 7,
                "by_role": [
                    {
                        "role": "builder",
                        "runs": 2,
                        "completed_runs": 2,
                        "active_work_seconds": 300.0,
                        "input_tokens": 500,
                        "output_tokens": 250,
                        "cost_usd": 0.25,
                    }
                ],
                "role_series": {},
            }

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_fake_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            res = self.bridge.list_loops_and_repos(self.home)

        fs = res["fleet_saturation"]
        # Non-paused Aurora lanes: alpha(1r,1rd,4c) + beta(5r,2rd,8c) + gamma(1r,0rd,2c) + ops(2r,3rd,6c)
        self.assertEqual(fs["active_runs"], 9)
        self.assertEqual(fs["ready_cards"], 6)
        self.assertEqual(fs["total_cap"], 20)
        self.assertEqual(fs["utilization_pct"], 45.0)
        self.assertEqual(fs["starved_lanes"], ["alpha", "gamma"])
        self.assertEqual(fs["throttled_lanes"], ["gamma"])

        loops_by = {lp["lane"]: lp for lp in res["loops"]}
        pms_by = {pm["lane"]: pm for pm in res["project_role_mixes"]}

        # alpha: manifest min_active_runs=3, research_cap=4, starved=True, tier=ideate, burst_active=False
        for obj in (loops_by["alpha"], pms_by["alpha"]):
            sat = obj["saturation"]
            self.assertEqual(sat["running"], 1)
            self.assertEqual(sat["ready"], 1)
            self.assertEqual(sat["cap"], 4)
            self.assertEqual(sat["min_active_runs"], 3)
            self.assertEqual(sat["research_cap"], 4)
            self.assertTrue(sat["starved"])
            self.assertEqual(sat["tier"], "ideate")
            self.assertFalse(sat["burst_active"])

        # beta: default min_active_runs=2, not starved, burst_active via repopt:saturate, tier=build
        for obj in (loops_by["beta"], pms_by["beta"]):
            sat = obj["saturation"]
            self.assertEqual(sat["min_active_runs"], 2)
            self.assertEqual(sat["research_cap"], 2)
            self.assertFalse(sat["starved"])
            self.assertEqual(sat["tier"], "build")
            self.assertTrue(sat["burst_active"])

        # gamma: watch-main override min_active_runs=4, research_cap=1, starved=True, tier=fix_main, burst_active=True
        for obj in (loops_by["gamma"], pms_by["gamma"]):
            sat = obj["saturation"]
            self.assertEqual(sat["min_active_runs"], 4)
            self.assertEqual(sat["research_cap"], 1)
            self.assertTrue(sat["starved"])
            self.assertEqual(sat["tier"], "fix_main")
            self.assertTrue(sat["burst_active"])

        # delta: paused -> not starved
        self.assertFalse(loops_by["delta"]["saturation"]["starved"])

        # Starved-lane warning alerts in system_health
        sat_alerts = [a for a in res["system_health"]["alerts"] if a.get("source") == "saturation"]
        self.assertEqual(len(sat_alerts), 2)
        by_lane_alert = {a["lane"]: a for a in sat_alerts}
        self.assertEqual(by_lane_alert["alpha"]["severity"], "warn")
        self.assertEqual(by_lane_alert["alpha"]["title"], "alpha starved (1+1 < floor 3)")
        self.assertEqual(by_lane_alert["gamma"]["severity"], "warn")
        self.assertEqual(by_lane_alert["gamma"]["title"], "gamma starved (1+0 < floor 4)")
        self.assertEqual(res["system_health"]["degraded_count"], len(res["system_health"]["alerts"]))
        self.assertGreaterEqual(res["system_health"]["degraded_count"], 2)

    def test_fleet_saturation_zero_cap_returns_none_utilization(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        code_root.mkdir(parents=True, exist_ok=True)
        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:9999", "tok"),
            get=lambda base, tok, path, params=None, timeout=6.0: (
                {"lanes": [{"name": "uncapped", "paused": False, "running": 3, "ready": 1, "max_concurrent_runs": None}]}
                if path == "/v1/lanes"
                else {"window_days": 7, "by_role": [], "role_series": {}}
            ),
        )
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            res = self.bridge.list_loops_and_repos(self.home)

        fs = res["fleet_saturation"]
        self.assertEqual(fs["active_runs"], 3)
        self.assertEqual(fs["ready_cards"], 1)
        self.assertEqual(fs["total_cap"], 0)
        self.assertIsNone(fs["utilization_pct"])

    def test_list_loops_populates_tokens_per_sec_and_needs_you_per_lane(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        def _cp_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {
                    "lanes": [
                        {"name": "alpha", "paused": False, "running": 2, "ready": 1, "max_concurrent_runs": 6},
                        {"name": "default", "paused": False, "running": 1, "ready": 0, "max_concurrent_runs": None},
                        {"name": "idle_lane", "paused": True, "running": 0, "ready": 0, "max_concurrent_runs": 4},
                    ]
                }
            if path == "/v1/asks":
                return {
                    "asks": [
                        {"ask_id": "a1", "lane": "alpha"},
                        {"ask_id": "a2", "session_id": "project_inbox_alpha"},
                        {"ask_id": "a3", "context": {"lane": "default"}},
                    ]
                }
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 4, "completed_runs": 4, "input_tokens": 360000, "output_tokens": 72000, "active_work_seconds": 600, "cost_usd": 1.2}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 1, "tokens": 0}, {"bucket": 1, "runs": 3, "tokens": 30240000}]},
                }
            if path == "/v1/lanes/default/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 2, "completed_runs": 2, "input_tokens": 100000, "output_tokens": 8000, "active_work_seconds": 300, "cost_usd": 0.4}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 0, "tokens": 0}, {"bucket": 1, "runs": 2, "tokens": 6048000}]},
                }
            if path == "/v1/lanes/idle_lane/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 5, "completed_runs": 5, "input_tokens": 900000, "output_tokens": 100000, "active_work_seconds": 1200, "cost_usd": 2.0}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 5, "tokens": 1000000}, {"bucket": 1, "runs": 0, "tokens": 0}]},
                }
            return {}

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_cp_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            res = self.bridge.list_loops_and_repos(self.home)

        alpha_loop = next(lp for lp in res["loops"] if lp["lane"] == "alpha")
        # 2 buckets over 168h -> 84h (302,400s) per bucket: 30,240,000 / 302,400 = 100.0 tok/s (6000.0 tok/m)
        self.assertEqual(alpha_loop["tokens_per_sec"], 100.0)
        self.assertEqual(alpha_loop["tokens_per_min"], 6000.0)
        self.assertEqual(alpha_loop["needs_you"], 2)

        def_lane = next(ln for ln in res["lanes_without_loop"] if ln["lane"] == "default")
        self.assertEqual(def_lane["tokens_per_sec"], 20.0)
        self.assertEqual(def_lane["tokens_per_min"], 1200.0)
        self.assertEqual(def_lane["needs_you"], 1)

        idle_lane = next(ln for ln in res["lanes_without_loop"] if ln["lane"] == "idle_lane")
        # Latest bucket has 0 tokens -> must report 0.0 tok/s & 0.0 tok/m (not 7d average) so paused/idle displays properly
        self.assertEqual(idle_lane["tokens_per_sec"], 0.0)
        self.assertEqual(idle_lane["tokens_per_min"], 0.0)
        self.assertEqual(idle_lane["needs_you"], 0)

        pm_by_lane = {p["lane"]: p for p in res["project_role_mixes"]}
        self.assertEqual(pm_by_lane["alpha"]["tokens_per_sec"], 100.0)
        self.assertEqual(pm_by_lane["alpha"]["tokens_per_min"], 6000.0)
        self.assertEqual(pm_by_lane["alpha"]["running"], 2)
        self.assertEqual(pm_by_lane["alpha"]["needs_you"], 2)
        self.assertEqual(pm_by_lane["default"]["tokens_per_sec"], 20.0)
        self.assertEqual(pm_by_lane["default"]["tokens_per_min"], 1200.0)
        self.assertEqual(pm_by_lane["default"]["needs_you"], 1)

    def test_extract_portfolio_telemetry_prefers_pipeline_running_and_projects_ci_mq(self):
        view = {
            "header": {
                "pipeline": {"running": 1, "pr_ci": 2, "merge_queue": 1},
                "concurrency": {"running": 1, "max": 4},
                "counts": {"running": 1},
            },
            "telemetry": {
                "metrics": {"total": 100, "done": 70, "running": 16, "scheduled": 3, "blocked": 10},
            },
        }
        out, _ = self.bridge._extract_portfolio_telemetry(view, {"running": 1, "total": 100})
        self.assertEqual(out["running"], 1)
        self.assertEqual(out["in_ci_mq"], 3)

    def test_fleet_saturation_aligns_with_loop_pipeline_running_and_force_refresh_bypasses_cache(self):
        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        calls = {"lanes": 0, "view": 0}
        pipeline_running = [2]

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                calls["lanes"] += 1
                # Raw /v1/lanes running (5) includes vetter runs not in status=running cards
                return {"lanes": [{"name": "alpha", "title": "Alpha", "paused": False, "running": 5, "ready": 1, "max_concurrent_runs": 10, "total": 20}]}
            if path == "/v1/workers":
                return {"workers": []}
            return {}

        def _fake_view(home, lane, campaign_id=None, *, _discovered=None, _raw_lane=None, _shared_responses=None):
            calls["view"] += 1
            return {
                "version": 2,
                "lane": lane,
                "lane_status": "active",
                "header": {"pipeline": {"running": pipeline_running[0]}},
                "telemetry": {"metrics": {"total": 20, "done": 10, "running": 9}},
            }

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_fake_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
            mock.patch.object(self.bridge, "get_loop_view", side_effect=_fake_view),
        ):
            r1 = self.bridge.list_loops_and_repos(self.home)
            self.assertEqual(r1["loops"][0]["running"], 2)
            # fleet_saturation.active_runs matches enriched loop pipeline.running (2), not raw /v1/lanes (5)
            self.assertEqual(r1["fleet_saturation"]["active_runs"], 2)
            self.assertEqual(calls["lanes"], 1)

            # Cached call does not re-fetch
            r2 = self.bridge.list_loops_and_repos(self.home)
            self.assertEqual(calls["lanes"], 1)
            self.assertEqual(r2["fleet_saturation"]["active_runs"], 2)

            # force_refresh=True bypasses cache and picks up fresh counts
            pipeline_running[0] = 4
            r3 = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            self.assertEqual(calls["lanes"], 2)
            self.assertEqual(r3["loops"][0]["running"], 4)
            self.assertEqual(r3["fleet_saturation"]["active_runs"], 4)

    def test_singleflight_shared_asks_captured_role_telemetry_and_clean_repo_title(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")
        unlinked = code_root / "repoptimizer"
        _make_git_dir(unlinked)
        _write_minimal_repopt(unlinked, lane="repoptimizer", slug="softmax-universe/repoptimizer")

        call_lock = threading.Lock()
        cp_calls: list[tuple[str, Any]] = []
        entered_evt = threading.Event()
        release_evt = threading.Event()

        def _cp_get(base, tok, path, params=None, timeout=6.0):
            with call_lock:
                cp_calls.append((path, params))
            if path == "/v1/lanes":
                entered_evt.set()
                release_evt.wait(timeout=3.0)
                return {
                    "lanes": [
                        {"name": "alpha", "paused": False, "running": 2, "ready": 1, "max_concurrent_runs": 6},
                        {"name": "default", "paused": False, "running": 1, "ready": 0, "max_concurrent_runs": 4},
                    ]
                }
            if path == "/v1/asks":
                return {
                    "asks": [
                        {"ask_id": "a1", "card": {"lane": "alpha"}},
                        {"ask_id": "a2", "session_id": "hub:project_inbox_alpha"},
                        {"ask_id": "a3", "lane": "other"},
                    ]
                }
            if path == "/v1/workers":
                return {"workers": []}
            if path == "/v1/lanes/alpha/role-telemetry":
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 3, "completed_runs": 3, "input_tokens": 200000, "output_tokens": 50000, "active_work_seconds": 300, "cost_usd": 0.9}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 3, "tokens": 6048000}]},
                }
            return {}

        seen_lane_asks: list[list[dict]] = []
        fake_repopt = _build_fake_repoptimizer()
        orig_build = fake_repopt.loop_view.build_unified_view

        def _realistic_build(getter, lane_name, **kw):
            base = orig_build(getter, lane_name, **kw)
            if getter is not None and base.get("lane_status") != "missing_lane":
                asks_for_lane = getter("/v1/asks", {"lane": lane_name, "limit": 500})
                seen_lane_asks.append(list(asks_for_lane.get("asks") or []))
                getter(f"/v1/lanes/{lane_name}/role-telemetry", None)
            return base

        fake_repopt.loop_view.build_unified_view = _realistic_build
        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_cp_get)

        results: list[dict] = []
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            t1 = threading.Thread(target=lambda: results.append(self.bridge.list_loops_and_repos(self.home)))
            t2 = threading.Thread(target=lambda: results.append(self.bridge.list_loops_and_repos(self.home)))
            t1.start()
            self.assertTrue(entered_evt.wait(timeout=2.0))
            t2.start()
            release_evt.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        self.assertEqual(len(results), 2)
        paths = [p for p, _ in cp_calls]
        self.assertEqual(paths.count("/v1/lanes"), 1, "concurrent cold list_loops_and_repos calls coalesce via singleflight")
        self.assertEqual(paths.count("/v1/asks"), 1, "shared /v1/asks response serves per-lane asks filter with 1 HTTP call")
        self.assertEqual(paths.count("/v1/lanes/alpha/role-telemetry"), 1, "captured 7d role-telemetry avoids duplicate second fetch")
        self.assertEqual(len(seen_lane_asks), 1)
        self.assertEqual([a["ask_id"] for a in seen_lane_asks[0]], ["a1", "a2"])

        loops_by = {lp["lane"]: lp for lp in results[0]["loops"]}
        self.assertEqual(loops_by["repoptimizer"]["title"], "repoptimizer", "strips owner/ org prefix from missing_lane repo slug")
        self.assertEqual(loops_by["alpha"]["needs_you"], 2)
        self.assertEqual(loops_by["alpha"]["tokens_per_sec"], 10.0)
        self.assertEqual(loops_by["alpha"]["tokens_per_min"], 600.0)
        unlinked_aurora = {ln["lane"]: ln for ln in results[0]["lanes_without_loop"]}
        self.assertIn("health", unlinked_aurora["default"], "lanes_without_loop carries health from aurora_lanes")
        self.assertIn("saturation", unlinked_aurora["default"], "lanes_without_loop carries saturation from aurora_lanes")

        # Transient role-telemetry timeout preserves last-good role_mix & tokens_per_min when CP is available
        fail_default_rt = [False]

        def _cp_get_with_default_rt(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes/default/role-telemetry":
                if fail_default_rt[0]:
                    raise TimeoutError("simulated transient role-telemetry timeout")
                return {
                    "window_days": 7,
                    "by_role": [{"role": "builder", "runs": 5, "completed_runs": 5, "input_tokens": 300000, "output_tokens": 80000, "active_work_seconds": 600, "cost_usd": 1.2}],
                    "role_series": {"builder": [{"bucket": 0, "runs": 5, "tokens": 3024000}]},
                }
            return _cp_get(base, tok, path, params=params, timeout=timeout)

        flaky_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_cp_get_with_default_rt)
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=flaky_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            ok_res = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            def_ok = next(ln for ln in ok_res["lanes_without_loop"] if ln["lane"] == "default")
            self.assertEqual(def_ok["tokens_per_min"], 300.0)
            fail_default_rt[0] = True
            degraded_res = self.bridge.list_loops_and_repos(self.home, force_refresh=True)
            def_deg = next(ln for ln in degraded_res["lanes_without_loop"] if ln["lane"] == "default")
            self.assertEqual(def_deg["tokens_per_min"], 300.0, "retains last-good role_mix across transient role-telemetry timeout")
            self.assertIn("default", {p["lane"] for p in degraded_res["project_role_mixes"]})

    def test_rich_saturation_telemetry_backlog_restore_cap_and_aurora_only_parity(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        code_root.mkdir(parents=True, exist_ok=True)

        # alpha: red main with backlog in watch-main status + red_main_research_active
        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        # beta: elastic burst with [restore_cap=4] + local docs/ backlog fallback
        beta = code_root / "beta-repo"
        _make_git_dir(beta)
        _write_minimal_repopt(beta, lane="beta", slug="softmax-universe/beta-repo")
        (beta / "docs" / "ideas").mkdir(parents=True, exist_ok=True)
        (beta / "docs" / "ideas" / "README.md").write_text("# Ideas\n", encoding="utf-8")
        (beta / "docs" / "ideas" / "idea-1.md").write_text("# Idea 1\n", encoding="utf-8")
        (beta / "docs" / "ideas" / "idea-2.md").write_text("# Idea 2\n", encoding="utf-8")
        (beta / "docs" / "specs" / "proposed").mkdir(parents=True, exist_ok=True)
        (beta / "docs" / "specs" / "proposed" / "prop-1.md").write_text("# Prop 1\n", encoding="utf-8")
        (beta / "docs" / "specs" / "active").mkdir(parents=True, exist_ok=True)
        (beta / "docs" / "specs" / "active" / "act-1.md").write_text("# Act 1\n", encoding="utf-8")
        (beta / "docs" / "specs" / "active" / "act-2.md").write_text("# Act 2\n", encoding="utf-8")
        (beta / "docs" / "specs" / "active" / "act-3.md").write_text("# Act 3\n", encoding="utf-8")

        (self.home / "state").mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.home / "state" / "repopt-watch-main-status.json").write_text(
            json.dumps({
                "updated_at": now_iso,
                "repos": {
                    "alpha": {
                        "ok": True,
                        "main_state": "red",
                        "action": "throttled",
                        "last_run_at": now_iso,
                        "saturation": {
                            "min_active_runs": 2,
                            "research_cap": 2,
                            "starved": True,
                            "tier": "fix_main",
                            "burst_active": False,
                            "ideas_count": 12,
                            "proposed_count": 3,
                            "active_specs_count": 4,
                        },
                    },
                    "beta": {
                        "ok": True,
                        "main_state": "green",
                        "action": "noop_green",
                        "last_run_at": now_iso,
                        "saturation": {
                            "min_active_runs": 2,
                            "research_cap": 3,
                            "starved": False,
                            "tier": "burst_build",
                            "burst_active": True,
                        },
                    },
                },
            }),
            encoding="utf-8",
        )

        lanes_payload = [
            {
                "name": "alpha",
                "title": "Alpha",
                "paused": False,
                "running": 1,
                "ready": 0,
                "max_concurrent_runs": 1,
                "max_concurrent_runs_set_by": "repopt:watch-main",
                "max_concurrent_runs_reason": "red_main_cap=1 [restore_cap=6]",
                "total": 10,
            },
            {
                "name": "beta",
                "title": "Beta",
                "paused": False,
                "running": 6,
                "ready": 3,
                "max_concurrent_runs": 8,
                "max_concurrent_runs_set_by": "repopt:saturate",
                "max_concurrent_runs_reason": "saturation_burst: util=0.35 ready=5 [restore_cap=4]",
                "total": 20,
            },
            {
                "name": "ops-aurora",
                "title": "Ops Aurora",
                "paused": False,
                "running": 3,
                "ready": 2,
                "max_concurrent_runs": 6,
                "max_concurrent_runs_set_by": "repopt:saturate",
                "max_concurrent_runs_reason": "saturation_burst: util=0.40 ready=4 [restore_cap=2]",
                "total": 15,
            },
        ]

        def _fake_get(base, tok, path, params=None, timeout=6.0):
            if path == "/v1/lanes":
                return {"lanes": lanes_payload}
            return {
                "window_days": 7,
                "by_role": [
                    {
                        "role": "builder",
                        "runs": 4,
                        "completed_runs": 4,
                        "active_work_seconds": 600.0,
                        "input_tokens": 1000,
                        "output_tokens": 500,
                        "cost_usd": 0.5,
                    }
                ],
                "role_series": {},
            }

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), get=_fake_get)
        fake_repopt = _build_fake_repoptimizer()
        with (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
        ):
            self.bridge.invalidate_cache()
            res = self.bridge.list_loops_and_repos(self.home)
            self.bridge.invalidate_cache()
            beta_view = self.bridge.get_loop_view(self.home, "beta")

        loops_by = {lp["lane"]: lp for lp in res["loops"]}
        a_sat = loops_by["alpha"]["saturation"]
        self.assertEqual(a_sat["tier"], "fix_main")
        self.assertEqual(a_sat["main_state"], "red")
        self.assertTrue(a_sat["red_main_research_active"])
        self.assertEqual(a_sat["restore_cap"], 6)
        self.assertEqual(a_sat["ideas_count"], 12)
        self.assertEqual(a_sat["proposed_count"], 3)
        self.assertEqual(a_sat["active_specs_count"], 4)
        self.assertEqual(a_sat["utilization_pct"], 100.0)
        self.assertFalse(a_sat["floor_met"])

        b_sat = loops_by["beta"]["saturation"]
        self.assertEqual(b_sat["tier"], "burst_build")
        self.assertTrue(b_sat["burst_active"])
        self.assertEqual(b_sat["restore_cap"], 4)
        self.assertEqual(b_sat["utilization_pct"], 75.0)
        self.assertTrue(b_sat["floor_met"])
        # Local docs/ fallback when watch-main status omitted backlog counts
        self.assertEqual(b_sat["ideas_count"], 2)
        self.assertEqual(b_sat["proposed_count"], 1)
        self.assertEqual(b_sat["active_specs_count"], 3)

        # Aurora-only lane parity across lanes_without_loop, aurora_lanes, and project_role_mixes
        lwl_by = {ln["lane"]: ln for ln in res["lanes_without_loop"]}
        pms_by = {pm["lane"]: pm for pm in res["project_role_mixes"]}
        for holder in (lwl_by["ops-aurora"], res["aurora_lanes"]["ops-aurora"], pms_by["ops-aurora"]):
            self.assertEqual(holder["running"], 3)
            self.assertEqual(holder["ready"], 2)
            self.assertIn("health", holder)
            o_sat = holder["saturation"]
            self.assertEqual(o_sat["running"], 3)
            self.assertEqual(o_sat["ready"], 2)
            self.assertEqual(o_sat["cap"], 6)
            self.assertEqual(o_sat["utilization_pct"], 50.0)
            self.assertEqual(o_sat["min_active_runs"], 2)
            self.assertTrue(o_sat["floor_met"])
            self.assertTrue(o_sat["burst_active"])
            self.assertEqual(o_sat["restore_cap"], 2)
            self.assertIsNone(o_sat["ideas_count"])

        # get_loop_view enriches view.saturation and view.header.concurrency attribution
        self.assertTrue(beta_view["saturation"]["has_loop"])
        self.assertEqual(beta_view["saturation"]["tier"], "burst_build")
        self.assertEqual(beta_view["saturation"]["restore_cap"], 4)
        self.assertTrue(beta_view["saturation"]["burst_active"])
        self.assertEqual(beta_view["header"]["concurrency"]["restore_cap"], 4)
        self.assertTrue(beta_view["header"]["concurrency"]["burst_active"])
        self.assertIn("[restore_cap=4]", beta_view["header"]["concurrency"]["reason"])

        # Stale wm_sat.burst_active=True in status file must not override live human pin, watch-main red throttle, or saturate-restore
        for live_actor, live_reason, live_cap in (
            ("david", "manual override", 5),
            ("repopt:watch-main", "red_main_cap=1 [restore_cap=6]", 1),
            ("repopt:saturate-restore", "step down [restore_cap=4]", 4),
        ):
            stale_sat = self.bridge._compute_lane_saturation(
                running=1,
                ready=0,
                cap=live_cap,
                paused=False,
                missing_lane=False,
                set_by=live_actor,
                set_reason=live_reason,
                wm_entry={"main_state": "green", "saturation": {"burst_active": True}},
                manifest_conc=None,
                repo_dir=None,
                has_loop=False,
            )
            self.assertFalse(stale_sat["has_loop"])
            self.assertFalse(stale_sat["burst_active"], f"stale burst_active leaked for actor={live_actor}")

    def test_run_loops_saturate_executes_validates_paths_and_invalidates_cache(self) -> None:
        code_root = Path(self.tmp.name) / "code"
        code_root.mkdir(parents=True, exist_ok=True)

        alpha = code_root / "alpha-repo"
        _make_git_dir(alpha)
        _write_minimal_repopt(alpha, lane="alpha", slug="softmax-universe/alpha-repo")

        beta = code_root / "beta-repo"
        _make_git_dir(beta)
        _write_minimal_repopt(beta, lane="beta", slug="softmax-universe/beta-repo")

        unconfigured = code_root / "plain-repo"
        _make_git_dir(unconfigured)

        outside = Path(self.tmp.name) / "outside-repo"
        _make_git_dir(outside)
        _write_minimal_repopt(outside, lane="outside", slug="softmax-universe/outside")

        (self.home / "state").mkdir(parents=True, exist_ok=True)
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        status_file = self.home / "state" / "repopt-watch-main-status.json"
        status_file.write_text(
            json.dumps({
                "updated_at": now_iso,
                "repos": {
                    "alpha": {
                        "ok": True,
                        "main_state": "green",
                        "last_run_at": now_iso,
                        "saturation": {"starved": True, "tier": "idle", "ideas_count": 1, "proposed_count": 0, "active_specs_count": 0},
                    }
                },
            }),
            encoding="utf-8",
        )

        fake_cp = SimpleNamespace(
            config=lambda home: ("http://127.0.0.1:8780", "secret-cp-token"),
            URL_KEYS=("HERMES_AURORA_CP_URL",),
            TOKEN_KEYS=("HERMES_AURORA_CP_TOKEN",),
        )
        fake_repopt = _build_fake_repoptimizer()

        recorded_calls: list[tuple[list[str], dict[str, str], float]] = []

        def _fake_runner(cmd: list[str], env: dict[str, str], timeout_s: float):
            recorded_calls.append((list(cmd), dict(env), timeout_s))
            out_json = {
                "ok": True,
                "execute": True,
                "fleet": {"running": 3, "ready": 4, "total_cap": 12, "utilization": 0.25, "starved_lanes": []},
                "repos": {
                    "alpha": {
                        "lane": "alpha",
                        "tier": "ideate_research",
                        "starved": False,
                        "burst_active": False,
                        "min_active_runs": 2,
                        "research_cap": 2,
                        "ideas_count": 2,
                        "proposed_count": 0,
                        "active_specs_count": 1,
                        "actions": [
                            {
                                "kind": "spawn_card",
                                "tier": "ideate_research",
                                "lane": "alpha",
                                "title": "scout: performance research & ideation on alpha [repopt:saturate:ideate_research]",
                                "executed": True,
                            }
                        ],
                    }
                },
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(out_json), stderr="")

        with (
            mock.patch.object(self.bridge, "_code_root", return_value=code_root),
            mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp),
            mock.patch.object(self.bridge, "_load_repoptimizer", return_value=fake_repopt),
            mock.patch.object(self.bridge, "_find_repopt_bin", return_value="/usr/local/bin/repopt"),
        ):
            # Seed caches to verify invalidation
            with self.bridge._CACHE_LOCK:
                self.bridge._LIST_CACHE["seed"] = (time.monotonic(), {"seeded": True})
                self.bridge._VIEW_CACHE[(str(self.home), "alpha", None)] = (time.monotonic(), {"seeded": True})

            # 1. All watched repos
            res_all = self.bridge.run_loops_saturate(self.home, {}, runner=_fake_runner)
            self.assertTrue(res_all["ok"])
            self.assertIsNone(res_all["lane"])
            self.assertEqual(res_all["lanes"], ["alpha", "beta"])
            self.assertEqual(res_all["repo_paths"], [str(alpha.resolve()), str(beta.resolve())])
            self.assertEqual(res_all["spawned_count"], 1)
            self.assertEqual(res_all["spawned_cards"][0]["tier"], "ideate_research")

            cmd0, env0, timeout0 = recorded_calls[0]
            self.assertEqual(
                cmd0,
                ["/usr/local/bin/repopt", "saturate", str(alpha.resolve()), str(beta.resolve()), "--execute", "--json"],
            )
            self.assertEqual(env0["HERMES_AURORA_CP_URL"], "http://127.0.0.1:8780")
            self.assertEqual(env0["HERMES_AURORA_CP_TOKEN"], "secret-cp-token")
            self.assertEqual(timeout0, 45.0)

            with self.bridge._CACHE_LOCK:
                self.assertEqual(len(self.bridge._LIST_CACHE), 0)
                self.assertEqual(len(self.bridge._VIEW_CACHE), 0)

            # Watch-main status file merged fresh saturation snapshot
            merged_status = json.loads(status_file.read_text(encoding="utf-8"))
            self.assertEqual(merged_status["repos"]["alpha"]["saturation"]["tier"], "ideate_research")
            self.assertEqual(merged_status["repos"]["alpha"]["saturation"]["ideas_count"], 2)
            self.assertFalse(merged_status["repos"]["alpha"]["saturation"]["starved"])

            # 2. Single lane refill
            res_alpha = self.bridge.run_loops_saturate(self.home, {"lane": "alpha"}, runner=_fake_runner)
            self.assertEqual(res_alpha["lane"], "alpha")
            self.assertEqual(res_alpha["lanes"], ["alpha"])
            self.assertEqual(
                recorded_calls[1][0],
                ["/usr/local/bin/repopt", "saturate", str(alpha.resolve()), "--execute", "--json"],
            )

            # 3. Strict validation rejections
            with self.assertRaises(KeyError):
                self.bridge.run_loops_saturate(self.home, {"lane": "nonexistent-lane"}, runner=_fake_runner)
            for bad_payload in (
                "not-a-dict",
                {"lane": "../etc/passwd"},
                {"lane": "--execute"},
                {"lane": True},
                {"repo_path": "../outside-repo"},
                {"repo_path": str(outside)},
                {"repo_path": "--flag-injection"},
                {"repo_path": str(unconfigured)},
                {"repo_paths": []},
            ):
                with self.assertRaises(ValueError):
                    self.bridge.run_loops_saturate(self.home, bad_payload, runner=_fake_runner)  # type: ignore[arg-type]

            # 4. Bounded timeout surfaces clean RuntimeError (503 in plugin_api)
            def _timeout_runner(cmd, env, timeout_s):
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout_s)

            with self.assertRaisesRegex(RuntimeError, "timed out"):
                self.bridge.run_loops_saturate(self.home, {"lane": "alpha"}, runner=_timeout_runner)

            # 4b. Traceback stderr tail extraction + missing status-file lane insertion + immediate unstarve
            long_tb = (
                "Traceback (most recent call last):\n"
                + ("  File \"/very/long/path/frame.py\", line 123, in helper\n    do_something()\n" * 12)
                + "urllib.error.HTTPError: HTTP Error 404: Not Found\n"
            )
            def _tb_runner(cmd, env, timeout_s):
                return SimpleNamespace(returncode=1, stdout="", stderr=long_tb)

            with self.assertRaisesRegex(RuntimeError, "HTTP Error 404: Not Found"):
                self.bridge.run_loops_saturate(self.home, {"lane": "alpha"}, runner=_tb_runner)

            def _beta_decompose_runner(cmd, env, timeout_s):
                out_json = {
                    "ok": True,
                    "execute": True,
                    "fleet": {"running": 0, "ready": 0, "total_cap": 8, "utilization": 0.0, "starved_lanes": ["beta"]},
                    "repos": {
                        "beta": {
                            "lane": "beta",
                            "repo": "softmax-universe/beta-repo",
                            "main_state": "green",
                            "running": 0,
                            "ready": 0,
                            "min_active_runs": 2,
                            "tier": "burst_build",
                            "starved": True,
                            "burst_active": True,
                            "actions": [
                                {"kind": "cap_burst", "lane": "beta", "from_cap": 4, "to_cap": 6, "executed": True},
                                {"kind": "in_process_decompose", "tier": "decompose", "lane": "beta", "posted_count": 3, "executed": True},
                            ],
                        }
                    },
                }
                return SimpleNamespace(returncode=0, stdout=json.dumps(out_json), stderr="")

            res_beta = self.bridge.run_loops_saturate(self.home, {"lane": "beta"}, runner=_beta_decompose_runner)
            self.assertEqual(res_beta["decomposed_count"], 3)
            self.assertEqual(len(res_beta["burst_actions"]), 1)
            merged_beta = json.loads(status_file.read_text(encoding="utf-8"))
            self.assertIn("beta", merged_beta["repos"])
            self.assertFalse(merged_beta["repos"]["beta"]["saturation"]["starved"])
            self.assertEqual(merged_beta["fleet"]["starved_lanes"], [])

        # 5. Single-worker uvicorn stampede & poll-TTL regression guard
        self.assertGreaterEqual(self.bridge._TTL_S, 30.0)
        self.assertLessEqual(self.bridge._PORTFOLIO_ENRICH_MAX_WORKERS, 4)
        self.assertGreaterEqual(self.bridge._CP_VIEW_GET_TIMEOUT_S, 15.0)


if __name__ == "__main__":
    unittest.main()


def test_cron_delivery_warning_does_not_mask_as_stale_execution_failure(tmp_path):
    import json, time
    import repopt_bridge

    cron_dir = tmp_path / "cron"
    cron_dir.mkdir(parents=True)
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (cron_dir / "jobs.json").write_text(json.dumps({"jobs": [{
        "id": "job1",
        "name": "repo-manager-craftmax",
        "enabled": True,
        "schedule": {"minutes": 120},
        "last_status": "ran, but the result was not delivered (AuthorityRefusal)",
        "last_run_at": now_iso,
        "consecutive_failures": 0,
        "last_failure": {"detail": "GatewayUnavailableError: Gateway starting: deadline"},
    }]}), encoding="utf-8")

    with mock.patch.object(repopt_bridge, "_collect_gateway_health", return_value=None):
        hb = repopt_bridge._collect_loop_heartbeats(tmp_path, lanes=["craftmax"])
    alerts = hb["system_health"]["alerts"]
    assert len(alerts) == 1
    assert alerts[0]["severity"] == "warn"
    assert alerts[0]["title"] == "repo-manager-craftmax delivery warning"
    assert "GatewayUnavailableError" not in alerts[0]["detail"]
    assert "ran, but" in alerts[0]["detail"]


def test_get_loop_view_serves_stale_while_revalidating_in_background(tmp_path) -> None:
    import repopt_bridge as bridge
    bridge.invalidate_cache()
    home = tmp_path / "hermes"
    home.mkdir()
    cache_key = (str(home), "hermes", None)
    stale_payload = {"lane": "hermes", "version": 1}
    fresh_payload = {"lane": "hermes", "version": 2}
    refreshed = threading.Event()

    def _fake_compute(*_args, **_kwargs):
        with bridge._CACHE_LOCK:
            bridge._VIEW_CACHE[cache_key] = (time.monotonic(), fresh_payload)
        refreshed.set()
        return fresh_payload

    with bridge._CACHE_LOCK:
        bridge._VIEW_CACHE[cache_key] = (time.monotonic() - (bridge._TTL_S + 5.0), stale_payload)

    with (
        mock.patch.object(bridge, "_load_repoptimizer", return_value=SimpleNamespace()),
        mock.patch.object(bridge, "_compute_loop_view", side_effect=_fake_compute),
    ):
        first = bridge.get_loop_view(home, "hermes")
        assert first == stale_payload
        assert refreshed.wait(timeout=3.0)
        second = bridge.get_loop_view(home, "hermes")
        assert second == fresh_payload
    bridge.invalidate_cache()
