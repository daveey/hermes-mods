"""Tests for job_state.py (stdlib unittest; run: python3 -m unittest discover -s <skill>/tests)."""
import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import job_state as js  # noqa: E402


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = js.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["JOB_STATE_DIR"] = self.tmp.name
        self.path = os.path.join(self.tmp.name, "demo.md")

    def tearDown(self):
        os.environ.pop("JOB_STATE_DIR", None)
        self.tmp.cleanup()

    def text(self):
        with open(self.path) as f:
            return f.read()


class ShowRecord(Base):
    def test_show_creates_all_sections(self):
        rc, out, _ = run("show", "demo")
        self.assertEqual(rc, 0)
        for s in js.SECTIONS:
            self.assertIn(f"## {s}", out)
        self.assertTrue(os.path.exists(self.path))

    def test_record_roundtrip_keeps_sections_and_order(self):
        run("record", "demo", "--last-run", "first", "--tried", "a", "--stamp", "2026-11-01T00:00Z")
        run("record", "demo", "--last-run", "second", "--tried", "b", "--watch", "flaky thing",
            "--lesson", "[use-ro-db] open kanban.db read-only", "--stamp", "2026-11-02T00:00Z")
        st = js.load(self.path)
        self.assertEqual(st.sections["Last run"], ["2026-11-02T00:00Z second"])
        self.assertEqual(st.sections["Tried"], ["- 2026-11-01T00:00Z a", "- 2026-11-02T00:00Z b"])
        self.assertEqual(st.sections["Watch list"], ["- flaky thing"])
        self.assertEqual(st.sections["Lessons"], ["- [use-ro-db] (x1, last 2026-11-02) open kanban.db read-only"])
        # a re-parse renders byte-identically
        self.assertEqual(js.State.parse(self.text(), "demo").render(), self.text())

    def test_unwatch_and_duplicate_watch(self):
        run("record", "demo", "--watch", "pr 12 rebase", "--watch", "pr 12 rebase", "--watch", "disk on hub")
        self.assertEqual(js.load(self.path).sections["Watch list"], ["- pr 12 rebase", "- disk on hub"])
        run("record", "demo", "--unwatch", "pr 12")
        self.assertEqual(js.load(self.path).sections["Watch list"], ["- disk on hub"])

    def test_lesson_without_slug_is_refused(self):
        rc, _, err = run("record", "demo", "--lesson", "no slug here")
        self.assertEqual(rc, 2)
        self.assertIn("[slug]", err)

    def test_hand_edits_and_unknown_sections_survive(self):
        with open(self.path, "w") as f:
            f.write("# demo state\nnote by hand\n\n## Last run\nold\n\n## Tried\n- x\n  continued\n\n"
                    "## Notes\nkeep me\n")
        run("record", "demo", "--tried", "y", "--stamp", "2026-11-03T00:00Z")
        t = self.text()
        self.assertIn("note by hand", t)
        self.assertIn("- x\n  continued\n- 2026-11-03T00:00Z y", t)
        self.assertIn("## Notes\nkeep me", t)


class Promotion(Base):
    def test_promote_at_three_then_mark(self):
        for i in range(2):
            _, out, _ = run("record", "demo", "--lesson", "[gh-rate] wait for the gh rate limit reset")
            self.assertNotIn("PROMOTE", out)
        _, out, _ = run("record", "demo", "--lesson", "[gh-rate] check gh api rate_limit first")
        self.assertIn("PROMOTE [gh-rate] x3: check gh api rate_limit first", out)
        rc, out, _ = run("lessons", "demo")
        self.assertIn("[gh-rate] x3", out)
        _, out, _ = run("record", "demo", "--promoted", "gh-rate")
        self.assertNotIn("PROMOTE", out)
        self.assertIn(", promoted)", self.text())
        # a promoted lesson that recurs again is not re-promoted
        _, out, _ = run("record", "demo", "--lesson", "[gh-rate] again")
        self.assertNotIn("PROMOTE", out)
        self.assertIn("(x4, last", self.text())


class Prune(Base):
    def test_record_caps_at_150_dropping_oldest_tried_first(self):
        run("record", "demo", "--lesson", "[keep-me] lessons survive", "--watch", "watch survives")
        for i in range(200):
            run("record", "demo", "--tried", f"attempt {i:03d}", "--stamp", "2026-11-03T00:00Z")
        st = js.load(self.path)
        self.assertLessEqual(st.line_count(), 150)
        self.assertEqual(len(self.text().splitlines()), st.line_count())
        tried = st.sections["Tried"]
        self.assertTrue(tried[-1].endswith("attempt 199"))
        self.assertFalse(any(t.endswith("attempt 000") for t in tried))
        # contiguous newest block kept
        nums = [int(t.rsplit(" ", 1)[1]) for t in tried]
        self.assertEqual(nums, list(range(200 - len(nums), 200)))
        self.assertIn("[keep-me]", self.text())
        self.assertIn("watch survives", self.text())

    def test_prune_command_on_oversize_file_and_promoted_lessons_go_next(self):
        st = js.State.new("demo")
        for i in range(100):
            st.add_tried(f"t{i}", "2026-11-01T00:00Z")
        for i in range(160):
            st.add_lesson(f"[l{i}] lesson {i}", f"2026-10-{(i % 28) + 1:02d}")
            if i < 60:
                st.mark_promoted(f"l{i}")
        js.save(self.path, st)
        rc, out, _ = run("prune", "demo")
        self.assertEqual(rc, 0, out)
        st = js.load(self.path)
        self.assertEqual(st.sections["Tried"], [])
        self.assertLessEqual(st.line_count(), 150)
        # some promoted lessons went; unpromoted lessons are never pruned
        self.assertLess(sum(1 for e in st.sections["Lessons"] if "promoted" in e), 60)
        self.assertEqual(sum(1 for e in st.sections["Lessons"] if "promoted" not in e), 100)

    def test_prune_exit_3_when_unprunable(self):
        st = js.State.new("demo")
        for i in range(160):
            st.add_watch(f"w{i}")
        js.save(self.path, st)
        rc, _, err = run("prune", "demo")
        self.assertEqual(rc, 3)
        self.assertIn("over the 150-line cap", err)

    def test_max_lines_option(self):
        for i in range(30):
            run("record", "demo", "--tried", f"t{i}", "--max-lines", "20")
        self.assertLessEqual(js.load(self.path).line_count(), 20)


class Slice(Base):
    def test_slice_has_newest_tried_only(self):
        for i in range(15):
            run("record", "demo", "--tried", f"t{i:02d}")
        run("record", "demo", "--lesson", "[a] b")
        _, out, _ = run("show", "demo", "--slice", "--tried", "3")
        self.assertIn("## Tried (newest 3 of 15)", out)
        self.assertIn("t14", out)
        self.assertNotIn("t11", out)
        self.assertIn("[a] (x1", out)
        self.assertIn("## Watch list\n(none)", out)


class HarvestRetirement(Base):
    """Old cursor/backfill behavior is intentionally retired (no historical backfill).

    Current record/prune/promotion algorithms above remain exercised unchanged.
    A legacy file or cursor can never reopen the harvest authority.
    """
    def test_existing_missing_and_corrupt_sources_refuse_without_mutation(self):
        from pathlib import Path
        run('record', 'demo', '--tried', 'current CP outcome')
        before = self.text()
        root = Path(self.tmp.name)
        existing = root / 'legacy.db'
        with sqlite3.connect(existing) as db:
            db.execute('CREATE TABLE task_runs(id INTEGER)')
        corrupt = root / 'corrupt.db'
        corrupt.write_bytes(b'not a database')
        for path in (existing, corrupt, root / 'missing.db'):
            with self.subTest(path=path):
                snapshot = path.read_bytes() if path.exists() else None
                for _ in range(2):
                    with self.assertRaisesRegex(RuntimeError, 'SQLite harvest retired'):
                        run('harvest', 'demo', '--db', str(path), '--key-prefix', 'deflake:')
                self.assertEqual(self.text(), before)
                self.assertEqual(path.read_bytes() if path.exists() else None, snapshot)
        self.assertFalse((root / '.demo.harvest.json').exists())

    def test_concurrent_retired_harvests_never_write_state(self):
        import subprocess
        from pathlib import Path
        root = Path(self.tmp.name)
        cmd = [sys.executable, js.__file__, 'harvest', 'demo', '--db', str(root / 'missing.db'),
               '--key-prefix', 'deflake:']
        procs = [subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(4)]
        for proc in procs:
            out, err = proc.communicate(timeout=10)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b'SQLite harvest retired', err)
        self.assertFalse(Path(self.path).exists())
        self.assertFalse((root / 'missing.db').exists())


if __name__ == "__main__":
    unittest.main()
