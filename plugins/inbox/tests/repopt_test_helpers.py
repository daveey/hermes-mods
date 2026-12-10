"""Shared module loaders, repository builders, and bridge test fixtures."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import shutil
import sys
import tempfile
from types import SimpleNamespace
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



class RepoptBridgeFixture:
    """Shared unittest setup; deliberately not a TestCase to avoid collection."""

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



class LoopHeartbeatsFixture:
    """Shared unittest setup; deliberately not a TestCase to avoid collection."""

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
