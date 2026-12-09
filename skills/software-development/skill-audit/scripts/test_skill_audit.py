#!/usr/bin/env python3
"""Executable stdlib tests: python3 -B test_skill_audit.py -v.

All homes, databases and HTTP endpoints are disposable fixtures. No installed
Hermes state, credentials, network service or optional package is required.
"""
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).with_name("skill_audit.py")
spec = importlib.util.spec_from_file_location("skill_audit", SCRIPT)
assert spec is not None and spec.loader is not None
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


@contextlib.contextmanager
def cp_server(route):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlsplit(self.path)
            requests.append((self.command, parsed.path, parse_qs(parsed.query), self.headers.get("Authorization")))
            status, result = route(parsed.path, parse_qs(parsed.query))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port), requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class OutcomesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="skill-audit-test-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = {"HERMES_HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, self.env, clear=True).start()
        patch.object(audit, "HOME", str(self.home)).start()
        self.now = time.time()

    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-B", str(SCRIPT), *args],
                              env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=10)

    def run_record(self, rid="r1", outcome="completed", sid: str | None = "s1", **extra):
        return {"id": rid, "task_id": "c1", "session_id": sid, "status": "done",
                "outcome": outcome, "started_at": self.now - 200, "ended_at": self.now - 10, **extra}

    def load(self, name="alpha", **extra):
        return {"id": 1, "session_id": "s1", "timestamp": self.now - 100,
                "role": "tool", "tool_name": "skill_view",
                "content": json.dumps({"success": True, "name": name}), **extra}

    def sqlite_sources(self, runs=None, loads=None):
        runs = [self.run_record()] if runs is None else runs
        loads = [self.load()] if loads is None else loads
        # Shape copied from core kanban_db task_runs: session linkage is metadata,
        # never tasks.session_id (which is the creator, not the run's worker).
        with sqlite3.connect(self.home / "kanban.db") as db:
            db.execute("CREATE TABLE task_runs (id TEXT,task_id TEXT,status TEXT,outcome TEXT,"
                       "started_at REAL,ended_at REAL,metadata TEXT)")
            db.executemany("INSERT INTO task_runs VALUES (?,?,?,?,?,?,?)", [
                (r["id"], r.get("task_id"), r.get("status"), r.get("outcome"), r.get("started_at"),
                 r.get("ended_at"), json.dumps(r.get("metadata", {"session_id": r.get("session_id")})))
                for r in runs])
        with sqlite3.connect(self.home / "state.db") as db:
            db.execute("CREATE TABLE sessions (id TEXT)")
            db.execute("INSERT INTO sessions VALUES ('s1')")
            db.execute("CREATE TABLE messages (session_id TEXT,timestamp REAL,role TEXT,tool_name TEXT,content TEXT)")
            db.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", [
                (r.get("session_id"), r.get("timestamp"), r.get("role"), r.get("tool_name"), r.get("content"))
                for r in loads])

    @contextlib.contextmanager
    def cp_sources(self, runs, loads, missing_session=False):
        def route(path, query):
            if path == '/v1/cards':
                return 200, {'cards': [{'id': 'c1'}], 'has_more': False}
            if path == '/v1/cards/c1':
                return 200, {'runs': runs, 'runs_complete': True}
            if path.startswith('/v1/sessions/'):
                if missing_session:
                    return 200, {'session_found': False}
                # Canonical message IDs are strictly increasing; duplicates in
                # semantic skill loads still count only once per run/skill.
                rows = [{**r, 'id': i} for i, r in enumerate(loads, 1) if r.get('session_id') == 's1']
                return 200, {'session_id': 's1', 'messages': rows, 'has_more': False}
            return 404, {}
        with cp_server(route) as (url, requests):
            yield url, requests

    def reader(self, runs, loads):
        class FixtureReader:
            kanban_aurora = False
            sessions_aurora = False

            def runs(self, since, lane=None):
                return runs

            def loads(self, sid):
                return loads
        return FixtureReader()

    def test_cp_argparse_report_counts_and_legacy_files_untouched(self):
        runs = [self.run_record(), self.run_record("r2", "blocked"),
                self.run_record("r3", "timed_out"), self.run_record("r4", "crashed"),
                self.run_record("r5", "released"), self.run_record("r6", sid=None)]
        loads = [self.load(), self.load(), self.load("beta"),
                 self.load("not-loaded", content='{"success":false,"name":"not-loaded"}'),
                 self.load("outside", timestamp=self.now - 500),
                 self.load("other-session", session_id="s2"),
                 self.load("attempt-only", role="assistant")]
        self.sqlite_sources(runs, loads)
        before = {p.name: p.read_bytes() for p in self.home.iterdir()}
        with self.cp_sources(runs, loads) as (url, requests):
            result = self.cli("--outcomes", "--days", "7", "--cp-url", url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("| alpha | 1 | 1 | 2 |", result.stdout)
        self.assertIn("| beta | 1 | 1 | 2 |", result.stdout)
        self.assertNotIn("not-loaded |", result.stdout)
        self.assertNotIn("outside |", result.stdout)
        self.assertIn("correlation only", result.stdout)
        self.assertIn("not causation", result.stdout)
        self.assertIn("missing explicit run/session identity", result.stdout)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.home.iterdir()})

    def test_missing_session_is_unavailable(self):
        self.sqlite_sources([self.run_record(sid="absent")], [])
        with self.cp_sources([self.run_record(sid="absent")], [], missing_session=True) as (url, requests):
            result = self.cli("--outcomes", "--cp-url", url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Unavailable: Session messages unavailable", result.stdout)

    def test_explicit_worker_session_metadata(self):
        run = self.run_record(sid=None, metadata={"worker_session_id": "s1"})
        result = audit.skill_outcomes(7, reader=self.reader([run], [self.load()]))
        self.assertEqual(result["counts"]["alpha"]["completed"], 1)

    def test_full_report_includes_outcomes_signal_does_not(self):
        # Empty Hermes source home is an honest unavailable outcome report.
        report = self.cli("--report")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("## Skill outcomes", report.stdout)
        self.assertIn("Unavailable:", report.stdout)
        signal = self.cli("--signal")
        self.assertEqual(signal.returncode, 0, signal.stderr)
        self.assertIn("lost-writes-unavailable", signal.stdout)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_no_session_link_does_not_infer_creator_or_skills_metadata(self):
        run = self.run_record(sid=None, metadata={"skills_used": ["invented"], "owning_session_id": "s1"})
        result = audit.skill_outcomes(7, reader=self.reader([run], [self.load()]))
        self.assertTrue(result["available"])
        self.assertEqual(result["counts"], {})
        self.assertEqual(result["omitted"]["missing explicit run/session identity"], 1)

    def test_dedup_per_run_skill_and_same_session_distinct_windows(self):
        first = self.run_record()
        second = self.run_record("r2", "blocked", started_at=self.now - 90)
        loads = [self.load(), self.load(), self.load("beta", timestamp=self.now - 50)]
        result = audit.skill_outcomes(7, reader=self.reader([first, {**first, "task_id": "alias"}, second], loads))
        self.assertEqual(result["counts"], {"alpha": {"completed": 1, "blocked": 0, "failed": 0},
                                           "beta": {"completed": 1, "blocked": 1, "failed": 0}})

    def test_conflicting_duplicate_is_unavailable_not_arbitrary(self):
        result = audit.skill_outcomes(7, reader=self.reader(
            [self.run_record(), self.run_record(outcome="blocked")], [self.load()]))
        self.assertFalse(result["available"])
        self.assertIn("Conflicting", result["reason"])
        self.assertNotIn("counts", result)

    def test_unknown_outcome_does_not_fall_back_to_done_status(self):
        runs = [self.run_record(outcome="unknown"), self.run_record("r2", "running"),
                self.run_record("r3", "reclaimed"), self.run_record("r4", "gave_up"),
                self.run_record("r5", "completed", ended_at=self.now - 10 * 86400),
                self.run_record("r6", "completed", ended_at=self.now + 100)]
        result = audit.skill_outcomes(7, reader=self.reader(runs, [self.load()]))
        self.assertEqual(result["counts"]["alpha"], {"completed": 0, "blocked": 0, "failed": 1})

    def test_malformed_loads_and_timestamps_are_not_evidence(self):
        loads = [self.load(content="broken"), self.load(content='[]'), self.load(content='{"success":1,"name":"a"}'),
                 self.load(timestamp=float("nan")), self.load(timestamp=True), self.load(tool_name="skill_manage")]
        result = audit.skill_outcomes(7, reader=self.reader([self.run_record()], loads))
        self.assertEqual(result["counts"], {})
        self.assertEqual(audit._epoch("2025-01-01T00:00:00Z"), 1735689600)

    def test_missing_db_and_unsupported_schema_are_unavailable_not_created(self):
        result = self.cli("--outcomes")
        self.assertIn("CP URL unavailable", result.stdout)
        self.assertFalse((self.home / "kanban.db").exists())
        with sqlite3.connect(self.home / "kanban.db") as db:
            db.execute("CREATE TABLE wrong (id INTEGER)")
        result = self.cli("--outcomes")
        self.assertIn("CP URL unavailable", result.stdout)

    def test_sqlite_row_limit_fails_closed(self):
        self.sqlite_sources(loads=[self.load(), self.load()])
        with self.cp_sources([self.run_record()], [self.load(), self.load()]) as (url, requests):
            result = self.cli("--outcomes", "--cp-url", url, "--outcomes-max-rows", "1")
        self.assertIn("Unavailable:", result.stdout)
        self.assertIn("safety limit", result.stdout)
        self.assertNotIn("| alpha |", result.stdout)

    def test_aurora_real_argparse_gets_runs_and_session_results(self):
        run = self.run_record()
        iso = lambda stamp: audit.datetime.fromtimestamp(stamp, audit.timezone.utc).isoformat()
        run.update(started_at=iso(run["started_at"]), ended_at=iso(run["ended_at"]))
        row = self.load()
        row["created_at"] = iso(row.pop("timestamp"))

        def route(path, query):
            if path == "/v1/cards":
                self.assertEqual(query["include_terminal"], ["true"])
                self.assertEqual(query["lane"], ["fixture-lane"])
                return 200, {"cards": [{"id": "c1"}], "has_more": False}
            if path == "/v1/cards/c1":
                return 200, {"card": {"id": "c1"}, "runs": [run, run], "runs_complete": True}
            if path == "/v1/sessions/s1/messages":
                self.assertEqual(query["after_id"], ["0"])
                self.assertEqual(query["include_ancestors"], ["false"])
                self.assertEqual(query["include_compacted"], ["true"])
                return 200, {"session_id": "s1", "session_found": True,
                             "messages": [row], "has_more": False, "anchor_found": True}
            return 404, {}

        with cp_server(route) as (url, requests):
            for mode in ("--outcomes", "--report"):
                with self.subTest(mode=mode):
                    result = self.cli(mode, "--cp-url", url, "--outcomes-lane", "fixture-lane",
                                      env={"HERMES_CP_API_TOKEN": "fixture-token"})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("| alpha | 1 | 0 | 0 |", result.stdout)
                    self.assertIn("Aurora runs + Aurora session tool results", result.stdout)
                    self.assertNotIn("fixture-token", result.stdout + result.stderr)
        self.assertEqual(len(requests), 6)
        self.assertTrue(all(r[0] == "GET" and r[3] == "Bearer fixture-token" for r in requests))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_aurora_failure_never_falls_back_to_populated_legacy(self):
        self.sqlite_sources()
        with cp_server(lambda path, query: (503, {"error": "private response fixture-token"})) as (url, requests):
            result = self.cli("--outcomes", env={"HERMES_AURORA_PRIMARY": "1", "HERMES_AURORA_CP_URL": url})
        self.assertIn("Unavailable: CP read failed; legacy SQLite not used", result.stdout)
        self.assertNotIn("| alpha |", result.stdout)
        self.assertNotIn("private response", result.stdout + result.stderr)
        self.assertEqual(len(requests), 1)

    def test_aurora_invalid_end_times_are_explicitly_excluded(self):
        runs = [self.run_record(ended_at=None), self.run_record('r2', ended_at='invalid')]
        def route(path, query):
            if path == '/v1/cards':
                return 200, {'cards': [{'id': 'c1'}], 'has_more': False}
            if path == '/v1/cards/c1':
                return 200, {'runs': runs, 'runs_complete': True}
            self.fail('Invalid runs must not read session messages')
        with cp_server(route) as (url, requests):
            result = self.cli('--outcomes', '--cp-url', url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Excluded: 2 run records: missing/invalid run time window', result.stdout)
        self.assertEqual(len(requests), 2)

    def test_env_file_selects_aurora_and_process_env_wins(self):
        (self.home / "aurora-cp.env").write_text("export HERMES_AURORA_PRIMARY='true'\nHERMES_AURORA_CP_URL=\"http://example.invalid\" # comment\n")
        reader = audit.OutcomeReader()
        self.assertTrue(reader.kanban_aurora)
        self.assertTrue(reader.sessions_aurora)
        with patch.dict(os.environ, {"HERMES_AURORA_PRIMARY": "0", "HERMES_AURORA_KANBAN": "0"}):
            self.assertTrue(audit.OutcomeReader().kanban_aurora)  # opt-out cannot restore SQLite
        self.assertNotIn("HERMES_AURORA_PRIMARY", os.environ)

    def test_aurora_missing_url_is_honest(self):
        self.sqlite_sources()
        result = self.cli("--outcomes", env={"HERMES_AURORA_PRIMARY": "1"})
        self.assertIn("Aurora selected but CP URL unavailable", result.stdout)
        self.assertNotIn("| alpha |", result.stdout)

    def test_persisted_aurora_provider_never_reads_stale_session_sqlite(self):
        self.sqlite_sources()
        (self.home / "config.yaml").write_text("persistence:\n  provider: aurora\nother:\n  value: true\n")
        remote = self.load("remote-skill")
        with self.cp_sources([self.run_record()], [remote]) as (url, requests):
            result = self.cli("--outcomes", env={"HERMES_AURORA_CP_URL": url})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("| remote-skill | 1 | 0 | 0 |", result.stdout)
        self.assertNotIn("| alpha |", result.stdout)
        self.assertIn("Aurora runs + Aurora session tool results", result.stdout)
        self.assertEqual(len(requests), 3)

    def test_persistence_config_supported_forms_and_indirection_refusal(self):
        config = self.home / "config.yaml"
        for content in ["persistence:\n  provider: aurora\n", "'persistence': {provider: 'aurora'}\n"]:
            with self.subTest(content=content):
                config.write_text(content)
                self.assertEqual(audit._session_provider(), "aurora")
        for content in ["persistence: *shared\n", "persistence:\n  provider: unknown\n",
                        "persistence:\n  provider: sqlite\n  provider: aurora\n",
                        "{persistence: {provider: aurora}}\n", "persistence:\n  <<: *shared\n"]:
            with self.subTest(content=content):
                config.write_text(content)
                with self.assertRaises(audit.OutcomesUnavailable):
                    audit._session_provider()

    def test_aurora_pagination_limits_and_incomplete_pages(self):
        def route(path, query):
            if path == "/v1/cards":
                offset = int(query["offset"][0])
                return 200, {"cards": [{"id": "c" + str(offset)}], "has_more": True}
            return 200, {"runs": [], "runs_complete": True}
        with cp_server(route) as (url, requests):
            result = self.cli("--outcomes", "--cp-url", url, "--outcomes-max-requests", "3")
        self.assertIn("request/time safety limit", result.stdout)
        self.assertEqual(len(requests), 3)
        with cp_server(lambda p, q: (200, {"cards": [], "has_more": True})) as (url, requests):
            result = self.cli("--outcomes", "--cp-url", url)
        self.assertIn("Incomplete CP card pagination", result.stdout)

    def test_aurora_message_cursor_progresses_and_repetition_is_unavailable(self):
        reader = audit.OutcomeReader(cp_url="http://example.invalid")
        row = self.load()
        calls = []
        def get(path, **params):
            calls.append(params["after_id"])
            return {"messages": [row], "has_more": params["after_id"] == 0}
        reader.get = get
        with self.assertRaisesRegex(audit.OutcomesUnavailable, "cursor"):
            reader.loads("s1")
        self.assertEqual(calls, [0, 1])

    def test_format_escapes_untrusted_skill_labels(self):
        import io
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            audit.print_skill_outcomes({"available": True, "source": "fixture", "omitted": {},
                                       "counts": {"a|<b>\n\x1b": {"completed": 1, "blocked": 0, "failed": 0}}}, 7)
        self.assertIn("a\\|&lt;b&gt;", output.getvalue())
        self.assertNotIn("\x1b", output.getvalue())

    def test_slow_stream_has_total_deadline_not_inactivity_timeout(self):
        requests = []
        class SlowHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                try:
                    # Always send before the socket inactivity timeout, but
                    # never finish the body within the total deadline.
                    for _ in range(100):
                        self.wfile.write(b' ')
                        self.wfile.flush()
                        time.sleep(.04)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, format, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), SlowHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            reader = audit.OutcomeReader(cp_url=f'http://127.0.0.1:{server.server_port}', timeout=2)
            reader.deadline = time.monotonic() + .4
            started = time.monotonic()
            with self.assertRaisesRegex(audit.OutcomesUnavailable, 'request/time safety limit'):
                reader.get('/slow')
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(requests, ['/slow'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)

    def test_argparse_rejects_invalid_bounds_and_modes(self):
        for args in [("--outcomes", "--days", "0"), ("--outcomes", "--outcomes-max-rows", "0"),
                     ("--outcomes", "--outcomes-max-requests", "1001"),
                     ("--outcomes", "--outcomes-timeout", "nan"), ("--outcomes", "--signal")]:
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("error:", result.stderr)


if __name__ == "__main__":
    unittest.main()
