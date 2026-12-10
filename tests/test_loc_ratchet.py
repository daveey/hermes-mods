"""Offline unit and real-Git CLI tests for the production LOC ratchet."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check_loc.py"
spec = importlib.util.spec_from_file_location("check_loc", SCRIPT)
assert spec is not None and spec.loader is not None
loc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loc)


class SourcePolicyTests(unittest.TestCase):
    def test_sources_across_repository_and_languages(self):
        for path in ("plugins/new/worker.py", "desktop-plugins/new/plugin.js",
                     "skills/topic/helper/scripts/tool.py", "tools/client.swift",
                     "src/ui.tsx", "src/style.css", "src/main.rs", "src/main.go",
                     "src/Page.vue", "src/bridge.h", "scripts/check_loc.py",
                     "src/build/worker.py", "plugins/generated/worker.py", "src/main.C"):
            with self.subTest(path=path):
                self.assertTrue(loc.is_source(path))
        self.assertTrue(loc.is_source("scripts/test-all", b"#!/usr/bin/env python3\n"))
        self.assertTrue(loc.is_source(".githooks/pre-push", b"#!/bin/sh\n"))
        self.assertFalse(loc.is_source("LICENSE", b"license\n"))

    def test_nonproduction_generated_vendor_lock_and_snapshot_exclusions(self):
        for path in ("tests/large.py", "plugins/p/tests/f.py", "plugins/p/tests_tailnet.py",
                     "plugins/p/test_big.py", "desktop-plugins/p/test/ui.test.mjs",
                     "src/ui.spec.ts", "src/foo_test.py", "fixtures/example.js",
                     "src/__snapshots__/page.js", "generated/api.py", "vendor/lib.js",
                     "vendored/lib.py", "third_party/lib.c", "node_modules/pkg/a.js",
                     "dist/bundle.js", "build/code.py", "src/api.generated.ts",
                     "src/foo_pb2.py", "src/app.min.js", "package-lock.json", "uv.lock",
                     "Cargo.lock", "src/code.snapshot.js", "src/code.lock.js",
                     "README.md", "docs/guide.md"):
            with self.subTest(path=path):
                self.assertFalse(loc.is_source(path, b"#!/bin/sh\n"))
        self.assertTrue(loc.is_source("src/code.py", b"# generated: do not edit\n"))

    def test_physical_lines_include_comments_blanks_and_final_line(self):
        for data, count in ((b"", 0), (b"x", 1), (b"x\n", 1), (b"\n", 1),
                            (b"# comment\n\nx", 3), (b"a\r\nb\r\n", 2),
                            (b"a\rb\r", 2), (b"a\rb", 2), (b"\r", 1)):
            self.assertEqual(loc.line_count(data), count)

    def test_baseline_validation(self):
        self.assertEqual(loc.parse_baseline(b'{"a.py": 1001, "z.js": 2000}'),
                         {"a.py": 1001, "z.js": 2000})
        for data in (b'[]', b'{"a":true}', b'{"a":1000}', b'{"a":1001.0}',
                     b'{"z":1001,"a":1001}', b'{"a":1001,"a":1002}',
                     b'{"../a.py":1001}', b'{"/a.py":1001}', b'{"a//b.py":1001}',
                     b'not json'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                loc.parse_baseline(data)


class GitRatchetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        self.write("README.md", b"fixture\n")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True,
                                       stderr=subprocess.PIPE)

    def write(self, path, data):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def source(self, path="src/large.py", count=1001):
        self.write(path, b"# line\n" * count)
        self.git("add", "--", path)

    def baseline(self, entries):
        self.write(loc.BASELINE, (json.dumps(entries, indent=2, sort_keys=True) + "\n").encode())
        self.git("add", loc.BASELINE)

    def commit(self):
        self.git("add", ".")
        self.git("-c", "user.name=ci", "-c", "user.email=ci@example.com",
                 "-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture")

    def run_check(self, *args, ok=True):
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root),
                                 "--base", self.base, *args], capture_output=True, text=True,
                                cwd=ROOT.parent)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def adopt(self, count=1200):
        self.source(count=count)
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.run_check("--update-baseline")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def test_boundary_new_files(self):
        self.baseline({})
        self.source(count=1000)
        self.run_check()
        self.source(count=1001)
        self.assertIn("exceeds ceiling 1000", self.run_check(ok=False))

    def test_cannot_self_allowlist_new_monolith_or_use_update_to_bypass(self):
        self.source()
        self.baseline({"src/large.py": 1001})
        self.assertIn("cannot add", self.run_check(ok=False))
        self.run_check("--update-baseline", ok=False)

    def test_first_adoption_uses_base_tree_not_candidate_tree(self):
        self.source(count=1200)
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.run_check("--update-baseline")
        self.run_check()
        self.source(count=1201)
        self.run_check("--update-baseline", ok=False)

    def test_growth_fails_even_if_ceiling_is_edited(self):
        self.adopt()
        self.source(count=1201)
        self.run_check(ok=False)
        self.baseline({"src/large.py": 1201})
        self.assertIn("baseline ceiling grew", self.run_check(ok=False))

    def test_shrink_requires_lowered_baseline_and_then_cannot_regrow(self):
        self.adopt()
        self.source(count=1100)
        self.assertIn("lower/remove", self.run_check(ok=False))
        self.run_check("--update-baseline")
        self.run_check()
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.source(count=1101)
        self.run_check(ok=False)
        self.run_check("--update-baseline", ok=False)

    def test_shrink_below_limit_removes_exemption_permanently(self):
        self.adopt()
        self.source(count=999)
        self.run_check(ok=False)
        self.run_check("--update-baseline")
        self.assertEqual(json.loads((self.root / loc.BASELINE).read_text()), {})
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.source(count=1001)
        self.run_check("--update-baseline", ok=False)

    def test_removed_file_and_renamed_monolith(self):
        self.adopt()
        self.git("mv", "src/large.py", "src/renamed.py")
        self.run_check("--update-baseline", ok=False)
        self.git("rm", "-f", "src/renamed.py")
        self.run_check(ok=False)
        self.run_check("--update-baseline")
        self.run_check()

    def test_exclusions_and_untracked_production(self):
        self.baseline({})
        self.source("vendor/a.py", 2000)
        self.source("tests/test_a.py", 2000)
        self.run_check()
        self.write("untracked.py", b"x\n" * 2000)
        self.run_check(ok=False)

    def test_extensionless_script_is_enforced(self):
        self.baseline({})
        self.write("tools/command", b"#!/bin/sh\n" + b"# x\n" * 1000)
        self.git("add", ".")
        self.run_check(ok=False)

    def test_symlink_not_double_counted(self):
        self.adopt()
        (self.root / "src/link.py").symlink_to("large.py")
        self.git("add", ".")
        self.run_check()
        self.assertNotIn("src/link.py", loc.source_counts(self.root, self.base))

    def test_missing_base_fails_closed(self):
        self.baseline({})
        self.base = "missing-ref"
        self.assertIn("LOC ratchet error", self.run_check(ok=False))

    def test_unrelated_base_fails_closed(self):
        self.baseline({})
        self.git("checkout", "--orphan", "unrelated")
        self.write("README.md", b"distinct orphan tree\n")
        self.commit()
        self.run_check(ok=False)

    def test_ignored_untracked_but_not_ignored_tracked_source(self):
        self.baseline({})
        self.write(".gitignore", b"ignored.py\n")
        self.write("ignored.py", b"x\n" * 1001)
        self.run_check()
        self.git("add", "-f", "ignored.py")
        self.run_check(ok=False)

    def test_cr_only_monolith_is_enforced(self):
        self.baseline({})
        self.write("src/cr.py", b"# line\r" * 1001)
        self.run_check(ok=False)

    def test_missing_or_malformed_baseline_fails_closed(self):
        self.run_check(ok=False)
        self.write(loc.BASELINE, b"[]")
        self.run_check(ok=False)

    def test_missing_tracked_source_fails_closed(self):
        self.baseline({})
        self.source(count=1)
        (self.root / "src/large.py").unlink()
        self.run_check(ok=False)

    def test_empty_git_tree(self):
        self.git("rm", "README.md")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.run_check("--update-baseline")


class WorkflowTests(unittest.TestCase):
    def test_ci_uses_event_base_and_full_history_without_path_filter(self):
        text = (ROOT / ".github/workflows/repo-guards.yml").read_text()
        self.assertIn("fetch-depth: 0", text)
        self.assertIn("github.event.pull_request.base.sha || github.event.before", text)
        self.assertIn('scripts/check_loc.py --base "$LOC_BASE"', text)
        self.assertNotIn("paths:", text.split("on:", 1)[1].split("permissions:", 1)[0])
        self.assertIn("-m unittest discover -v -s tests", text)


if __name__ == "__main__":
    unittest.main()
