"""Tests for tools/repo-loop/hermes_repo_init.py (`init` and `takeover` subcommands)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLI_PATH = HERE / "hermes_repo_init.py"


def _load_cli():
    name = "_test_hermes_repo_init_mod"
    spec = importlib.util.spec_from_file_location(name, CLI_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


def _parse_yaml_optional(raw: str):
    try:
        import yaml  # type: ignore[import-not-found]
        return yaml.safe_load(raw)
    except ImportError:
        try:
            from ruamel.yaml import YAML  # type: ignore[import-not-found]
            return YAML(typ="safe").load(raw)
        except ImportError:
            return None


GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test User",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test User",
    "GIT_COMMITTER_EMAIL": "test@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=GIT_ENV,
        check=True,
    )
    return res.stdout.strip()


class HermesRepoInitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CLI_PATH), *args],
            capture_output=True,
            text=True,
            env=GIT_ENV,
            check=False,
        )

    def test_executable_bit_set(self) -> None:
        self.assertTrue(os.access(CLI_PATH, os.X_OK), f"{CLI_PATH} must be executable")

    def test_init_detects_stack_subsystems_and_writes_valid_manifest_and_guides(self) -> None:
        repo = self.tmp / "daveey-widget-hub"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _git(repo, "remote", "add", "origin", "https://github.com/Softmax-Universe/daveey-widget-hub.git")

        (repo / "pyproject.toml").write_text(
            '[project]\nname = "widget-hub"\ndependencies = ["fastapi"]\n'
            '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
            encoding="utf-8",
        )
        (repo / "package.json").write_text(
            json.dumps({
                "name": "widget-web",
                "scripts": {"test": "vitest run"},
                "devDependencies": {"typescript": "^5.0.0", "vitest": "^1.0.0"},
            }),
            encoding="utf-8",
        )
        (repo / "Cargo.toml").write_text('[package]\nname = "widget-core"\nversion = "0.1.0"\n', encoding="utf-8")
        (repo / "Package.swift").write_text("// swift-tools-version: 5.9\n", encoding="utf-8")
        for sub in ("src", "hub", "ios", "crates", "tools"):
            (repo / sub).mkdir()
            (repo / sub / "mod.py").write_text("x = 1\n", encoding="utf-8")
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / ".github" / "workflows" / "ci.yml").write_text(
            "name: ci\non:\n  pull_request:\n  merge_group:\njobs:\n  test:\n    steps:\n      - run: pytest -q\n",
            encoding="utf-8",
        )
        (repo / "AGENTS.md").write_text("# Widget Repo Rules\n\nFollow standard conventions.\n", encoding="utf-8")

        res = self._run_cli("init", "--repo", str(repo), "--lane", "widget-hub", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertTrue(out["ok"])
        self.assertEqual(out["lane"], "widget-hub")
        self.assertEqual(out["manager_session"], "project_inbox_widget-hub")
        self.assertEqual(out["merge_mode"], "merge_queue")

        # Verify all expected files exist
        for rel in (
            ".hermes/repo-loop.yaml",
            ".hermes/SPEC_GUIDE.md",
            ".hermes/notes/project.md",
            ".hermes/notes/worker.md",
            ".hermes/notes/judge.md",
            "docs/specs/proposed/.gitkeep",
            "docs/specs/active/.gitkeep",
            "docs/specs/implemented/.gitkeep",
        ):
            self.assertTrue((repo / rel).exists(), f"missing {rel}")

        yaml_text = (repo / ".hermes/repo-loop.yaml").read_text(encoding="utf-8")
        self.assertIn("lane: widget-hub", yaml_text)
        self.assertIn("manager_session: project_inbox_widget-hub", yaml_text)
        self.assertIn("merge_queue_backpressure_limit: 5", yaml_text)
        self.assertIn('"builder:queued"', yaml_text)
        parsed = _parse_yaml_optional(yaml_text)
        if parsed is not None:
            self.assertEqual(parsed["lane"], "widget-hub")
            self.assertEqual(parsed["manager_session"], "project_inbox_widget-hub")
            self.assertEqual(
                parsed["concurrency"],
                {"min": 1, "default": 3, "max": 6, "merge_queue_backpressure_limit": 5},
            )
            self.assertEqual(parsed["merge_mode"], "merge_queue")
            sub_names = [s["name"] for s in parsed["subsystems"]]
            for expected_sub in ("src", "hub", "ios", "crates", "tools"):
                self.assertIn(expected_sub, sub_names)
            for s in parsed["subsystems"]:
                self.assertEqual(s["fast_check"], "python3 -m pytest -q")
            self.assertEqual(parsed["verification"]["fast_check"], "python3 -m pytest -q")
            self.assertEqual(
                parsed["ideation"],
                {"approval_required": True, "max_open_proposals": 3, "spec_dir": "docs/specs"},
            )
            self.assertEqual(
                parsed["intake"],
                {"github_issues": {"enabled": False, "label": "builder:queued"}},
            )
            self.assertEqual(parsed["self_assessment"]["cadence_minutes"], 120)
            self.assertEqual(parsed["self_assessment"]["require_measurable_delta"], True)
            self.assertGreaterEqual(len(parsed["self_assessment"]["probes"]), 2)
            self.assertTrue(all(p["direction"] == "pass_required" for p in parsed["self_assessment"]["probes"]))

        # Verify SPEC_GUIDE.md covers lifecycle dirs, 5 required sections, and 3-altitude memory
        guide = (repo / ".hermes/SPEC_GUIDE.md").read_text(encoding="utf-8")
        for needle in (
            "docs/specs/proposed/",
            "docs/specs/active/",
            "docs/specs/implemented/",
            "1. Problem & Measurable Goal",
            "2. Black-Box Behavioral Contract & Edge Cases",
            "3. Executable Acceptance / Blind-Check Command",
            "4. Subsystem Touch-Set",
            "5. Decomposition Slices",
            ".hermes/notes/project.md",
            ".hermes/notes/worker.md",
            ".hermes/notes/judge.md",
            "<= 4,000",
        ):
            self.assertIn(needle, guide)

        # Verify notes seeded with detected test commands & subsystems
        worker_notes = (repo / ".hermes/notes/worker.md").read_text(encoding="utf-8")
        self.assertIn("python3 -m pytest -q", worker_notes)
        self.assertIn("npm test", worker_notes)
        self.assertIn("cargo test", worker_notes)
        self.assertIn("swift test", worker_notes)

        # Verify AGENTS.md received the pointer section
        agents_text = (repo / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("## Optimizable Repo Contract (.hermes/)", agents_text)
        self.assertIn(".hermes/repo-loop.yaml", agents_text)

        # Idempotency check: custom edits are preserved when re-running without --force
        (repo / ".hermes/notes/project.md").write_text("# Custom Project Note\nKeep me.\n", encoding="utf-8")
        res2 = self._run_cli("init", "--repo", str(repo), "--lane", "widget-hub", "--json")
        self.assertEqual(res2.returncode, 0, res2.stderr)
        out2 = json.loads(res2.stdout)
        self.assertEqual(out2["created"], [])
        self.assertEqual(out2["updated"], [])
        self.assertIn(".hermes/notes/project.md", out2["skipped"])
        self.assertIn("AGENTS.md", out2["skipped"])
        self.assertEqual((repo / ".hermes/notes/project.md").read_text(encoding="utf-8"), "# Custom Project Note\nKeep me.\n")
        self.assertEqual(agents_text.count("## Optimizable Repo Contract (.hermes/)"), 1)

        # With --force, managed files are refreshed
        res3 = self._run_cli("init", "--repo", str(repo), "--lane", "widget-hub", "--merge-mode", "direct_judge", "--force", "--json")
        self.assertEqual(res3.returncode, 0, res3.stderr)
        out3 = json.loads(res3.stdout)
        self.assertIn(".hermes/notes/project.md", out3["updated"])
        self.assertIn("merge_mode: direct_judge", (repo / ".hermes/repo-loop.yaml").read_text(encoding="utf-8"))

    def test_init_ensure_agents_md_creates_when_absent(self) -> None:
        repo = self.tmp / "minimal-py"
        repo.mkdir()
        (repo / "app.py").write_text("print('hi')\n", encoding="utf-8")

        res1 = self._run_cli("init", "--repo", str(repo), "--json")
        self.assertEqual(res1.returncode, 0)
        self.assertFalse((repo / "AGENTS.md").exists())

        res2 = self._run_cli("init", "--repo", str(repo), "--ensure-agents-md", "--json")
        self.assertEqual(res2.returncode, 0)
        self.assertTrue((repo / "AGENTS.md").is_file())
        self.assertIn(".hermes/repo-loop.yaml", (repo / "AGENTS.md").read_text(encoding="utf-8"))

    def test_takeover_validates_card_id_and_branch_names(self) -> None:
        mod = _load_cli()
        for bad_id in ("", ".", "..", "../escape", "-evil", "card/slash", "card space", "a" * 129):
            with self.assertRaises(ValueError):
                mod.validate_card_id(bad_id)
        for good_id in ("t_01a19e09ae7c3790", "card_123.v2-alpha", "A_1"):
            self.assertEqual(mod.validate_card_id(good_id), good_id)

        for bad_branch in ("", "-flag", "--upload-pack=sh", "wip/../main", "wip//foo", "wip/bad space", "wip/foo.lock"):
            with self.assertRaises(ValueError):
                mod.validate_branch_name(bad_branch)

        res = self._run_cli("takeover", "--card-id", "../escape", "--repo", str(self.tmp), "--json")
        self.assertNotEqual(res.returncode, 0)
        payload = json.loads(res.stdout)
        self.assertFalse(payload["ok"])

    def test_takeover_fetches_wip_branch_creates_and_updates_worktree_and_preserves_dirty_edits(self) -> None:
        # Set up origin repo + hub mirror clone
        origin = self.tmp / "origin"
        origin.mkdir()
        _git(origin, "init", "-b", "main")
        (origin / "README.md").write_text("base\n", encoding="utf-8")
        _git(origin, "add", "README.md")
        _git(origin, "commit", "-m", "initial")

        hub_mirror = self.tmp / "mirror.git"
        subprocess.run(
            ["git", "clone", "--bare", str(origin), str(hub_mirror)],
            capture_output=True,
            text=True,
            env=GIT_ENV,
            check=True,
        )

        # Worker pushes a WIP branch to origin
        card_id = "t_01a19e09ae7c3790"
        wip_branch = f"wip/{card_id}"
        _git(origin, "checkout", "-b", wip_branch)
        (origin / "feature.py").write_text("v = 1\n", encoding="utf-8")
        _git(origin, "add", "feature.py")
        _git(origin, "commit", "-m", "wip checkpoint 1")
        sha_v1 = _git(origin, "rev-parse", "HEAD")

        wt_root = self.tmp / "_card_wt"
        res1 = self._run_cli(
            "takeover",
            "--card-id", card_id,
            "--repo", str(hub_mirror),
            "--branch", wip_branch,
            "--worktree-root", str(wt_root),
            "--json",
        )
        self.assertEqual(res1.returncode, 0, res1.stderr)
        p1 = json.loads(res1.stdout)
        self.assertEqual(p1["ok"], True)
        self.assertEqual(p1["card_id"], card_id)
        self.assertEqual(p1["branch"], wip_branch)
        self.assertEqual(p1["head_sha"], sha_v1)
        wt_dir = Path(p1["worktree_path"])
        self.assertEqual(wt_dir.resolve(), (wt_root / card_id).resolve())
        self.assertEqual((wt_dir / "feature.py").read_text(encoding="utf-8"), "v = 1\n")

        # Advance WIP branch on origin -> clean takeover updates worktree to sha_v2
        (origin / "feature.py").write_text("v = 2\n", encoding="utf-8")
        _git(origin, "add", "feature.py")
        _git(origin, "commit", "-m", "wip checkpoint 2")
        sha_v2 = _git(origin, "rev-parse", "HEAD")

        res2 = self._run_cli(
            "takeover",
            "--card-id", card_id,
            "--repo", str(hub_mirror),
            "--branch", wip_branch,
            "--worktree-root", str(wt_root),
            "--json",
        )
        self.assertEqual(res2.returncode, 0, res2.stderr)
        p2 = json.loads(res2.stdout)
        self.assertEqual(p2["head_sha"], sha_v2)
        self.assertEqual((wt_dir / "feature.py").read_text(encoding="utf-8"), "v = 2\n")

        # Human edits file in worktree -> re-running takeover without --force preserves uncommitted edits
        (origin / "feature.py").write_text("v = 3\n", encoding="utf-8")
        _git(origin, "add", "feature.py")
        _git(origin, "commit", "-m", "wip checkpoint 3")
        sha_v3 = _git(origin, "rev-parse", "HEAD")

        (wt_dir / "feature.py").write_text("v = 'human_edit'\n", encoding="utf-8")
        res3 = self._run_cli(
            "takeover",
            "--card-id", card_id,
            "--repo", str(hub_mirror),
            "--branch", wip_branch,
            "--worktree-root", str(wt_root),
            "--json",
        )
        self.assertEqual(res3.returncode, 0, res3.stderr)
        p3 = json.loads(res3.stdout)
        self.assertTrue(p3.get("preserved_dirty_worktree"))
        self.assertEqual(p3["head_sha"], sha_v2)
        self.assertEqual((wt_dir / "feature.py").read_text(encoding="utf-8"), "v = 'human_edit'\n")

        # With --force, dirty worktree resets cleanly to sha_v3
        res4 = self._run_cli(
            "takeover",
            "--card-id", card_id,
            "--repo", str(hub_mirror),
            "--branch", wip_branch,
            "--worktree-root", str(wt_root),
            "--force",
            "--json",
        )
        self.assertEqual(res4.returncode, 0, res4.stderr)
        p4 = json.loads(res4.stdout)
        self.assertEqual(p4["head_sha"], sha_v3)
        self.assertEqual((wt_dir / "feature.py").read_text(encoding="utf-8"), "v = 3\n")

    def test_init_rejects_symlink_escapes_and_takeover_rejects_enclosing_or_foreign_repo(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        secret_agents = outside / "AGENTS.md"
        secret_agents.write_text("# Secret Outside File\n", encoding="utf-8")

        repo = self.tmp / "sym-repo"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "init")

        # 1. Symlinked .hermes directory must fail closed without writing outside
        (repo / ".hermes").symlink_to(outside, target_is_directory=True)
        r_sym = self._run_cli("init", "--repo", str(repo), "--json")
        self.assertEqual(r_sym.returncode, 2)
        self.assertFalse(json.loads(r_sym.stdout)["ok"])
        self.assertFalse((outside / "repo-loop.yaml").exists())
        (repo / ".hermes").unlink()

        # 2. Symlinked AGENTS.md must fail closed without modifying outside target
        (repo / "AGENTS.md").symlink_to(secret_agents)
        r_ag = self._run_cli("init", "--repo", str(repo), "--json")
        self.assertEqual(r_ag.returncode, 2)
        self.assertEqual(secret_agents.read_text(encoding="utf-8"), "# Secret Outside File\n")
        (repo / "AGENTS.md").unlink()

        # 3. Takeover pointing into a subdirectory of a DIFFERENT enclosing git repo must NEVER detach the enclosing repo!
        enclosing = self.tmp / "enclosing-repo"
        enclosing.mkdir()
        _git(enclosing, "init", "-b", "main")
        (enclosing / "keep.txt").write_text("do not switch me\n", encoding="utf-8")
        _git(enclosing, "add", "keep.txt")
        _git(enclosing, "commit", "-m", "enclosing init")
        enclosing_head_before = _git(enclosing, "symbolic-ref", "HEAD")

        nested_wt_root = enclosing / "_card_wt"
        nested_target = nested_wt_root / "t_foreign1"
        nested_target.mkdir(parents=True)
        (nested_target / "marker.txt").write_text("occupied\n", encoding="utf-8")

        r_take = self._run_cli(
            "takeover",
            "--card-id", "t_foreign1",
            "--repo", str(repo),
            "--worktree-root", str(nested_wt_root),
            "--force",
            "--json",
        )
        self.assertNotEqual(r_take.returncode, 0)
        self.assertFalse(json.loads(r_take.stdout)["ok"])
        self.assertEqual(_git(enclosing, "symbolic-ref", "HEAD"), enclosing_head_before)

        # 4. SSH transport preserves core.sshCommand / GIT_SSH / quoted paths while enforcing first-match BatchMode=yes
        cli = _load_cli()
        self.assertEqual(
            cli._enforce_batchmode_ssh_command("ssh -i /tmp/batchmode-key"),
            "ssh -oBatchMode=yes -i /tmp/batchmode-key",
        )
        self.assertEqual(
            cli._enforce_batchmode_ssh_command("ssh -oBatchMode=no -i /tmp/key"),
            "ssh -oBatchMode=yes -oBatchMode=no -i /tmp/key",
        )
        self.assertEqual(
            cli._enforce_batchmode_ssh_command('ssh -i "/keys/service -oBatchMode=no identity"'),
            'ssh -oBatchMode=yes -i "/keys/service -oBatchMode=no identity"',
        )
        self.assertEqual(
            cli._enforce_batchmode_ssh_command('ssh -i "$HOME/.ssh/id_ed25519"'),
            'ssh -oBatchMode=yes -i "$HOME/.ssh/id_ed25519"',
        )
        self.assertEqual(
            cli._enforce_batchmode_ssh_command("env SSH_AUTH_SOCK=/tmp/agent.sock ssh -p 2222"),
            "env SSH_AUTH_SOCK=/tmp/agent.sock ssh -oBatchMode=yes -p 2222",
        )
        self.assertEqual(
            cli._enforce_batchmode_ssh_command("/usr/bin/ssh -oBatchMode=no"),
            "/usr/bin/ssh -oBatchMode=yes -oBatchMode=no",
        )
        self.assertEqual(
            cli._enforce_batchmode_ssh_command('"/opt/my ssh/bin/ssh" -o BatchMode=no -p 2222'),
            '"/opt/my ssh/bin/ssh" -oBatchMode=yes -o BatchMode=no -p 2222',
        )
        with unittest.mock.patch.dict(os.environ, {"GIT_SSH_COMMAND": "ssh -oBatchMode=no -i /tmp/batchmode-key"}, clear=False):
            with unittest.mock.patch.object(cli.subprocess, "Popen") as mock_popen:
                mock_popen.return_value.communicate.return_value = ("", "")
                mock_popen.return_value.returncode = 0
                mock_popen.return_value.args = ["git"]
                cli._git(repo, "status")
                passed_env = mock_popen.call_args.kwargs["env"]
                self.assertEqual(passed_env["GIT_SSH_COMMAND"], "ssh -oBatchMode=yes -oBatchMode=no -i /tmp/batchmode-key")

        # Configured core.sshCommand is preserved on fetch when GIT_SSH_COMMAND and GIT_SSH are unset
        _git(repo, "config", "core.sshCommand", "ssh -i /custom/deploy_key -o IdentitiesOnly=yes")
        real_popen_for_cfg = cli.subprocess.Popen
        captured_fetch_calls: list[tuple[list[str], dict[str, str]]] = []

        def popen_capture_fetch(*a: object, **kw: object) -> object:
            cmd = a[0] if a else kw.get("args")
            if isinstance(cmd, list) and "fetch" in cmd:
                captured_fetch_calls.append((list(cmd), dict(kw.get("env") or {})))
                m = unittest.mock.MagicMock()
                m.communicate.return_value = ("", "")
                m.returncode = 0
                m.args = list(cmd)
                return m
            return real_popen_for_cfg(*a, **kw)

        with unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIT_SSH_COMMAND", None)
            os.environ.pop("GIT_SSH", None)
            with unittest.mock.patch.object(cli.subprocess, "Popen", side_effect=popen_capture_fetch):
                cli._git(repo, "fetch", "origin")
                self.assertEqual(len(captured_fetch_calls), 1)
                called_argv, passed_env = captured_fetch_calls[0]
                self.assertNotIn("GIT_SSH_COMMAND", passed_env)
                self.assertIn("core.sshCommand=ssh -oBatchMode=yes -i /custom/deploy_key -o IdentitiesOnly=yes", called_argv)
        _git(repo, "config", "--unset", "core.sshCommand")

        # Custom GIT_SSH wrapper is not overridden by GIT_SSH_COMMAND
        with unittest.mock.patch.dict(os.environ, {"GIT_SSH": "/opt/corp/git-ssh-wrapper"}, clear=False):
            os.environ.pop("GIT_SSH_COMMAND", None)
            with unittest.mock.patch.object(cli.subprocess, "Popen") as mock_popen:
                mock_popen.return_value.communicate.return_value = ("", "")
                mock_popen.return_value.returncode = 0
                mock_popen.return_value.args = ["git"]
                cli._git(repo, "fetch", "origin")
                passed_env = mock_popen.call_args.kwargs["env"]
                self.assertNotIn("GIT_SSH_COMMAND", passed_env)
                self.assertEqual(passed_env["GIT_SSH"], "/opt/corp/git-ssh-wrapper")

    def test_takeover_preserves_local_commits_yaml_types_and_group_leader_timeout_kills_descendants(self) -> None:
        import time

        cli = _load_cli()

        # 1. YAML scalar quoting preserves string types for numeric, date, and YAML-1.1 boolean-looking values
        for raw_s in ("123", "1.0", ".5", "-1", "2026-12-02", "y", "n", "on", "off", "yes", "no", "true", "null"):
            emitted = cli._yaml_scalar(raw_s)
            self.assertTrue(emitted.startswith('"') and emitted.endswith('"'), f"Expected quoted YAML string for {raw_s!r}, got {emitted!r}")
        self.assertEqual(cli._yaml_scalar("main"), "main")
        self.assertEqual(cli._yaml_scalar(4), "4")
        self.assertEqual(cli._yaml_scalar(True), "true")

        # 2. Repeat takeover preserves clean local commits on detached HEAD unless --force, while fast-forwarding remote WIP advances
        origin_bare = self.tmp / "origin-preserve.git"
        _git(self.tmp, "init", "--bare", str(origin_bare))
        repo = self.tmp / "clone-preserve"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _git(repo, "remote", "add", "origin", str(origin_bare))
        (repo / "app.py").write_text("v1\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        _git(repo, "commit", "-m", "v1")
        _git(repo, "push", "-u", "origin", "main")

        _git(repo, "checkout", "-b", "wip/t_local_commit")
        (repo / "app.py").write_text("v2-worker\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        _git(repo, "commit", "-m", "worker wip v2")
        worker_sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "push", "-u", "origin", "wip/t_local_commit")
        _git(repo, "checkout", "main")

        wt_root = self.tmp / "_wt_preserve"
        r1 = self._run_cli("takeover", "--card-id", "t_local_commit", "--repo", str(repo), "--worktree-root", str(wt_root), "--json")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        wt_path = Path(json.loads(r1.stdout)["worktree_path"])
        self.assertEqual(_git(wt_path, "rev-parse", "HEAD"), worker_sha)

        # Human commits locally in detached takeover worktree (git status is clean!)
        (wt_path / "app.py").write_text("v3-human-commit\n", encoding="utf-8")
        _git(wt_path, "add", "app.py")
        _git(wt_path, "commit", "-m", "human fix")
        human_sha = _git(wt_path, "rev-parse", "HEAD")

        r2 = self._run_cli("takeover", "--card-id", "t_local_commit", "--repo", str(repo), "--worktree-root", str(wt_root), "--json")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        p2 = json.loads(r2.stdout)
        self.assertTrue(p2.get("preserved_local_commits"))
        self.assertEqual(p2["head_sha"], human_sha)
        self.assertEqual(_git(wt_path, "rev-parse", "HEAD"), human_sha)

        # Explicit --force resets back to worker_sha, and subsequent worker fast-forward advances cleanly
        r3 = self._run_cli("takeover", "--card-id", "t_local_commit", "--repo", str(repo), "--worktree-root", str(wt_root), "--force", "--json")
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(_git(wt_path, "rev-parse", "HEAD"), worker_sha)

        _git(repo, "checkout", "wip/t_local_commit")
        (repo / "app.py").write_text("v4-worker-ff\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        _git(repo, "commit", "-m", "worker wip v4")
        worker_v4_sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "push", "origin", "wip/t_local_commit")
        _git(repo, "checkout", "main")

        r4 = self._run_cli("takeover", "--card-id", "t_local_commit", "--repo", str(repo), "--worktree-root", str(wt_root), "--json")
        self.assertEqual(r4.returncode, 0, r4.stderr)
        p4 = json.loads(r4.stdout)
        self.assertFalse(p4.get("preserved_local_commits", False))
        self.assertEqual(p4["head_sha"], worker_v4_sha)

        # 3. Inner _git timeout in group-leader mode kills grandchild holding stdout/stderr open without hanging
        pid_file = self.tmp / "grandchild.pid"
        real_popen = cli.subprocess.Popen
        child_code = (
            "import pathlib, subprocess, sys, time; "
            f"g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)']); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(g.pid)); "
            "time.sleep(10)"
        )

        def fake_popen(*a: object, **kw: object) -> object:
            cmd = a[0] if a else kw.get("args")
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                return real_popen([sys.executable, "-B", "-c", child_code], **kw)
            return real_popen(*a, **kw)

        with unittest.mock.patch.object(cli.os, "getpgrp", return_value=os.getpid()):
            with unittest.mock.patch.object(cli.subprocess, "Popen", side_effect=fake_popen):
                t0 = time.monotonic()
                res = cli._git(repo, "status", timeout=0.25)
                elapsed = time.monotonic() - t0
        self.assertEqual(res.returncode, 124)
        self.assertLess(elapsed, 2.0)
        if pid_file.exists():
            gpid = int(pid_file.read_text(encoding="utf-8").strip())
            deadline = time.monotonic() + 1.0
            alive = True
            while time.monotonic() < deadline:
                chk = subprocess.run(["ps", "-p", str(gpid)], capture_output=True)
                if chk.returncode != 0:
                    alive = False
                    break
                time.sleep(0.05)
            self.assertFalse(alive, f"Expected grandchild PID {gpid} to be terminated on _git timeout")


        # 4. Remote URL credentials are stripped from generated files/JSON, and inline '- run:' workflow steps are extracted
        cred_repo = self.tmp / "cred-wf-repo"
        cred_repo.mkdir()
        _git(cred_repo, "init", "-b", "main")
        _git(
            cred_repo,
            "remote",
            "add",
            "origin",
            "https://ci-user:PLACEHOLDER_CRED@example.invalid/org/cred-wf-repo.git?auth=PLACEHOLDER_Q#frag",
        )
        wf_dir = cred_repo / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (cred_repo / "package.json").write_text(
            json.dumps({"name": "cred-wf-repo", "scripts": {"test": 'echo "Error: no test specified" && exit 1'}}),
            encoding="utf-8",
        )
        (wf_dir / "ci.yml").write_text(
            "name: ci\non: [push]\njobs:\n  subjob:\n    defaults:\n      run:\n        working-directory: packages/sub\n    steps:\n      - run: npm test\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - name: Subdir step skipped\n        working-directory: frontend\n        run: npm test\n      - run: |\n          npm test\n        working-directory: frontend\n      - name: Cd block skipped\n        run: |\n          cd frontend\n          npm run check\n      - run: 'pytest -k ''not slow'''\n",
            encoding="utf-8",
        )
        (wf_dir / "wf_defaults.yml").write_text(
            "name: wf-sub\non: [push]\ndefaults:\n  run:\n    working-directory: packages/ui\njobs:\n  ui:\n    runs-on: ubuntu-latest\n    steps:\n      - run: npm run lint\n",
            encoding="utf-8",
        )
        r_init_cred = self._run_cli("init", "--repo", str(cred_repo), "--json")
        self.assertEqual(r_init_cred.returncode, 0, r_init_cred.stderr)
        self.assertNotIn("PLACEHOLDER_CRED", r_init_cred.stdout)
        self.assertNotIn("PLACEHOLDER_Q", r_init_cred.stdout)
        manifest_txt = (cred_repo / ".hermes" / "repo-loop.yaml").read_text(encoding="utf-8")
        project_notes_txt = (cred_repo / ".hermes" / "notes" / "project.md").read_text(encoding="utf-8")
        self.assertNotIn("PLACEHOLDER_CRED", manifest_txt)
        self.assertNotIn("PLACEHOLDER_CRED", project_notes_txt)
        self.assertIn("https://example.invalid/org/cred-wf-repo.git", manifest_txt)
        init_cred_json = json.loads(r_init_cred.stdout)
        detected_ci_cmds = init_cred_json["detected"]["ci_commands"]
        self.assertEqual(detected_ci_cmds, ["pytest -k 'not slow'"])
        self.assertEqual(init_cred_json["detected"]["fast_check"], "pytest -k 'not slow'")

        # 5. Takeover fails closed when origin fetch encounters transport/repository errors instead of returning stale local refs
        _git(repo, "remote", "set-url", "origin", str(self.tmp / "nonexistent-origin-bare.git"))
        r_broken_origin = self._run_cli(
            "takeover",
            "--card-id",
            "t_broken_origin",
            "--repo",
            str(repo),
            "--worktree-root",
            str(self.tmp / "_wt_broken"),
            "--json",
        )
        self.assertNotEqual(r_broken_origin.returncode, 0)
        broken_payload = json.loads(r_broken_origin.stdout)
        self.assertFalse(broken_payload["ok"])
        self.assertIn("Failed to fetch", broken_payload["error"])


if __name__ == "__main__":
    unittest.main()
