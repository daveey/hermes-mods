"""Bridge governor, repository bootstrap, ideas, and proposal workflows."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import unittest
from unittest import mock

if __package__:
    from .repopt_test_helpers import (
        _make_git_dir,
        _build_fake_repoptimizer,
        RepoptBridgeFixture,
    )
else:
    from repopt_test_helpers import (
        _make_git_dir,
        _build_fake_repoptimizer,
        RepoptBridgeFixture,
    )


class RepoptBridgeTests(RepoptBridgeFixture, unittest.TestCase):
    def test_update_lane_governor_uses_lifecycle_not_legacy_put(self) -> None:
        calls = []
        row = {"name": "alpha", "paused": True, "max_concurrent_runs": None}
        def request(base, token, method, path, **kwargs):
            calls.append((method, path, kwargs))
            if method == "POST":
                return {"lane": row}
            return {"lanes": [row]}
        with (
            mock.patch.object(self.bridge, "_cp_config", return_value=("http://example.test", "tok")),
            mock.patch.object(self.bridge, "_cp_request", side_effect=request),
        ):
            out = self.bridge.update_lane_governor(self.hermes_home, "alpha", {"paused": True, "reason": "canary pause"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["lane"], row)
        self.assertEqual([(m, p) for m, p, _ in calls], [("POST", "/v1/lanes/alpha/pause"), ("GET", "/v1/lanes")])
        self.assertEqual(calls[0][2]["body"], {"actor": "operator:desktop", "reason": "canary pause"})


    def test_update_lane_governor_requires_separate_clear_and_pause(self) -> None:
        calls = []

        row = {"name": "alpha", "max_concurrent_runs": 4, "paused": False, "pause_epoch": 3}
        def request(base, token, method, path, *, body=None, **kwargs):
            calls.append((method, path, body))
            if method == "GET" and path.endswith("/policy"):
                return {"revision": 7}
            if method == "PATCH":
                self.assertEqual(body["changes"], {"throttle.mode": "elastic", "throttle.cap": None})
                self.assertEqual(body["expected_revision"], 7)
                row["max_concurrent_runs"] = None
                return {"policy": {"revision": 8}}
            if method == "POST":
                row["paused"] = path.endswith("/pause")
                if path.endswith("/resume"):
                    self.assertEqual(body["expected_epoch"], 3)
                return {"lane": dict(row)}
            return {"lanes": [dict(row)]}

        fake_cp = SimpleNamespace(config=lambda home: ("http://127.0.0.1:9999", "tok"), request_json=request)
        with mock.patch.object(self.bridge, "_aurora_cp", return_value=fake_cp):
            for paused in (True, False):
                before = len(calls)
                with self.assertRaisesRegex(ValueError, "separate"):
                    self.bridge.update_lane_governor(self.hermes_home, "alpha", {
                        "max_concurrent_runs": None, "clear_max_concurrent_runs": True, "paused": paused,
                    })
                self.assertEqual(len(calls), before)
                self.bridge.update_lane_governor(self.hermes_home, "alpha", {
                    "max_concurrent_runs": None, "clear_max_concurrent_runs": True,
                })
                out = self.bridge.update_lane_governor(self.hermes_home, "alpha", {"paused": paused, **({} if paused else {"expected_epoch": 3})})
                self.assertIsNone(out["lane"]["max_concurrent_runs"])
                self.assertEqual(out["lane"]["paused"], paused)
                self.assertEqual(calls[-1][:2], ("GET", "/v1/lanes"))
                self.assertFalse(any(method == "PUT" for method, _, _ in calls))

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
            self.assertIsNone(cp_calls[-1][2]["max_concurrent_runs"])
            self.assertNotIn("paused", cp_calls[-1][2])
            again = self.bridge.apply_bootstrap(self.hermes_home, {
                "repo_path": str(repos["gamma"]), "lane": "gamma", "max_concurrent_runs": 9, "paused": False,
            })
            self.assertTrue(again["ok"])
            self.assertIsNone(cp_calls[-1][2]["max_concurrent_runs"])
            self.assertNotIn("paused", cp_calls[-1][2])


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


if __name__ == "__main__":
    unittest.main()
