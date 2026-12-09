"""Regression tests for the shared in-process pytest live-Aurora Control Plane guard across hermes-mods.

Written with stdlib ``unittest`` only so it runs under both ``python -m unittest discover -s tests``
(repo-guards CI) and ``pytest``.
"""
from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, PLUGINS / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestAuroraCpPytestGuard(unittest.TestCase):
    def setUp(self):
        self._added_modules: list[str] = []

    def tearDown(self):
        for name in reversed(self._added_modules):
            sys.modules.pop(name, None)

    def _load_tracked(self, name: str, rel: str):
        self._added_modules.append(name)
        return _load(name, rel)

    def test_aurora_cp_pytest_guard_helpers_and_http_block(self):
        acp = self._load_tracked("_test_aurora_cp_guard", "aurora_cp.py")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {"PYTEST_CURRENT_TEST": "tests/test_aurora_cp_pytest_guard.py::test_helpers"},
            clear=False,
        ):
            for k in (
                "HERMES_AURORA_ALLOW_IN_PYTEST",
                "HERMES_AURORA_CP_TOKEN",
                "HERMES_CP_API_TOKEN",
                "HERMES_CONTROL_PLANE_TOKEN",
                "HERMES_AURORA_KANBAN",
                "HERMES_AURORA_THROUGHPUT",
                "HERMES_AURORA_SESSIONS",
            ):
                os.environ.pop(k, None)
            tmp_path = Path(td)

            self.assertTrue(acp.pytest_live_aurora_blocked({"PYTEST_CURRENT_TEST": "x"}))
            self.assertTrue(acp.pytest_live_aurora_blocked({"PYTEST_VERSION": "8.0"}))
            self.assertTrue(acp.pytest_live_aurora_blocked({"HERMES_TEST_ISOLATION": "1"}))
            self.assertFalse(acp.pytest_live_aurora_blocked({}))
            self.assertFalse(
                acp.pytest_live_aurora_blocked({"PYTEST_CURRENT_TEST": "x", "HERMES_AURORA_ALLOW_IN_PYTEST": "1"})
            )

            for bad_url in (
                "http://127.0.0.1:8780",
                "http://localhost",
                "http://[::1]:8780",
                "http://198.51.100.10:8780",
                "http://127.0.0.1:notaport",
                "http://127.0.0.1:99999",
            ):
                self.assertTrue(acp.is_live_control_plane_url(bad_url))
                with self.assertRaisesRegex(RuntimeError, "Refusing live Aurora Control Plane call"):
                    acp.get(bad_url, "tok", "/v1/cards")

            self.assertFalse(acp.is_live_control_plane_url("http://127.0.0.1:18780"))
            self.assertFalse(acp.is_live_control_plane_url("http://[::1]:18780"))

            # Env-file root guard blocks empty, "~/.hermes", Path.home()/.hermes, named profiles under it, and symlinks
            default_home = Path.home() / ".hermes"
            self.assertFalse(acp.env_files_allowed_under_pytest(""))
            self.assertFalse(acp.env_files_allowed_under_pytest("~/.hermes", default_home))
            self.assertFalse(acp.env_files_allowed_under_pytest("~/.hermes/profiles/worker", default_home))
            self.assertFalse(acp.env_files_allowed_under_pytest(str(default_home), default_home))
            self.assertFalse(acp.env_files_allowed_under_pytest(str(default_home / "profiles" / "worker"), default_home))
            self.assertTrue(acp.env_files_allowed_under_pytest(str(tmp_path), default_home))

            fake_home = tmp_path / "fake_home"
            fake_default = fake_home / ".hermes"
            fake_profile = fake_default / "profiles" / "worker"
            fake_profile.mkdir(parents=True)
            (fake_default / "aurora-cp.env").write_text(
                "HERMES_AURORA_KANBAN=1\nHERMES_CP_API_TOKEN=prod-secret\n", encoding="utf-8"
            )
            (fake_profile / "aurora-cp.env").write_text(
                "HERMES_AURORA_KANBAN=1\nHERMES_CP_API_TOKEN=profile-secret\n", encoding="utf-8"
            )
            alias_home = tmp_path / "alias_home"
            alias_home.mkdir()
            (alias_home / "aurora-cp.env").symlink_to(fake_default / "aurora-cp.env")
            profile_alias = tmp_path / "profile_alias"
            profile_alias.mkdir()
            (profile_alias / "aurora-cp.env").symlink_to(fake_profile / "aurora-cp.env")
            with mock.patch.object(Path, "home", classmethod(lambda cls: fake_home)):
                self.assertFalse(acp.env_files_allowed_under_pytest(str(fake_default)))
                self.assertFalse(acp.env_files_allowed_under_pytest(str(fake_profile)))
                self.assertFalse(acp.env_files_allowed_under_pytest(str(alias_home)))
                self.assertFalse(acp.env_files_allowed_under_pytest(str(profile_alias)))
                # aurora_cp.config() refuses to read protected ~/.hermes/aurora-cp.env
                self.assertIsNone(acp.config(fake_default))
                self.assertIsNone(acp.config(fake_profile))

            # Postgres DSN guard blocks live hermes_local/non-loopback while permitting hermes_test
            self.assertTrue(acp.is_live_postgres_dsn("postgresql://127.0.0.1:5432/hermes_local"))
            self.assertTrue(acp.is_live_postgres_dsn("postgresql://aurora.example.internal:5432/hermes"))
            self.assertFalse(acp.is_live_postgres_dsn("postgresql://127.0.0.1:5432/hermes_test"))

    def test_mocked_urlopen_before_load_passes_and_rearms_after_restore(self):
        # Monkeypatch urlopen BEFORE loading pg_client, verify mocked call passes, then restore and verify refusal
        def fake_open(req, timeout=None):
            return io.BytesIO(b'{"ok": true}')

        with mock.patch.dict(
            os.environ,
            {"PYTEST_CURRENT_TEST": "tests/test_aurora_cp_pytest_guard.py::test_mock_before_load"},
            clear=False,
        ):
            os.environ.pop("HERMES_AURORA_ALLOW_IN_PYTEST", None)
            with mock.patch.object(urllib.request, "urlopen", fake_open):
                pg_client = self._load_tracked("_test_runners_pg_mock_first", "runners/pg_client.py")
                rcp = pg_client.RunnersCPClient("http://127.0.0.1:8780", "tok", "default")
                self.assertEqual(rcp.request("GET", "/v1/stores/runners/cache"), {"ok": True})
            # After patch exits and real stdlib urlopen is restored, the guard MUST refuse live :8780
            with self.assertRaisesRegex(pg_client.CPHTTPError, "Refusing live Aurora Control Plane call"):
                rcp.request("GET", "/v1/stores/runners/cache")

    def test_session_panel_aurora_asks_blocks_live_cp_and_prod_env(self):
        aa = self._load_tracked("_test_sp_aurora_asks_guard", "session-panel/aurora_asks.py")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {"PYTEST_CURRENT_TEST": "tests/test_aurora_cp_pytest_guard.py::test_asks"},
            clear=False,
        ):
            for k in (
                "HERMES_AURORA_ALLOW_IN_PYTEST",
                "HERMES_AURORA_CP_TOKEN",
                "HERMES_CP_API_TOKEN",
                "HERMES_CONTROL_PLANE_TOKEN",
            ):
                os.environ.pop(k, None)
            tmp_path = Path(td)
            fake_home = tmp_path / "home"
            fake_default = fake_home / ".hermes"
            fake_profile = fake_default / "profiles" / "worker"
            fake_profile.mkdir(parents=True)
            (fake_default / "aurora-cp.env").write_text(
                "HERMES_AURORA_PRIMARY=1\nHERMES_CP_API_TOKEN=prod-tok\n", encoding="utf-8"
            )
            (fake_profile / "aurora-cp.env").write_text(
                "HERMES_AURORA_PRIMARY=1\nHERMES_CP_API_TOKEN=profile-tok\n", encoding="utf-8"
            )
            try:
                with mock.patch.object(Path, "home", classmethod(lambda cls: fake_home)):
                    aa._ENV_FILE_CACHE.clear()
                    os.environ["HERMES_HOME"] = "~/.hermes"
                    self.assertEqual(aa._load_aurora_env_file(), {})
                    os.environ["HERMES_HOME"] = str(fake_default)
                    self.assertEqual(aa._load_aurora_env_file(), {})
                    os.environ["HERMES_HOME"] = str(fake_profile)
                    self.assertEqual(aa._load_aurora_env_file(), {})

                client = aa.AuroraAsksClient(base_url="http://127.0.0.1:8780", api_token="tok")
                with self.assertRaisesRegex(aa.AuroraAsksError, "Refusing live Aurora Control Plane call"):
                    client.get_session_state("s_should_never_hit")

                # HERMES_AURORA_ALLOW_IN_PYTEST=1 opts out of the guard
                os.environ["HERMES_AURORA_ALLOW_IN_PYTEST"] = "1"
                self.assertIsNone(aa._aurora_guard()["live_cp_refusal_message"]("http://127.0.0.1:8780"))
            finally:
                aa._ENV_FILE_CACHE.clear()

    def test_runners_and_throughput_block_live_aurora_in_pytest(self):
        pg_client = self._load_tracked("_test_runners_pg_client_guard", "runners/pg_client.py")
        tp_pkg = types.ModuleType("_test_tp_pkg")
        tp_pkg.__path__ = [str(PLUGINS / "throughput")]
        self._added_modules.append("_test_tp_pkg")
        sys.modules["_test_tp_pkg"] = tp_pkg
        tp_store = self._load_tracked("_test_tp_pkg.store", "throughput/store.py")
        self._load_tracked("_test_tp_pkg.overhead", "throughput/overhead.py")
        tp_cards = self._load_tracked("_test_tp_pkg.cards", "throughput/cards.py")

        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {
                "PYTEST_CURRENT_TEST": "tests/test_aurora_cp_pytest_guard.py::test_all_clients",
                "HERMES_AURORA_PRIMARY": "1",
            },
            clear=False,
        ):
            for k in (
                "HERMES_AURORA_ALLOW_IN_PYTEST",
                "HERMES_AURORA_CP_TOKEN",
                "HERMES_CP_API_TOKEN",
                "HERMES_CONTROL_PLANE_TOKEN",
                "HERMES_AURORA_CP_URL",
                "HERMES_AURORA_THROUGHPUT",
                "HERMES_AURORA_KANBAN",
                "HERMES_AURORA_STORES_FORCE",
                "HERMES_AURORA_RUNNERS",
                "HERMES_AURORA_DATABASE_URL",
                "HERMES_HOME",
            ):
                os.environ.pop(k, None)
            tmp_path = Path(td)

            # runners.pg_client refuses live :8780 and ignores ~/.hermes/aurora-cp.env
            rcp = pg_client.RunnersCPClient("http://127.0.0.1:8780", "tok", "default")
            with self.assertRaisesRegex(pg_client.CPHTTPError, "Refusing live Aurora Control Plane call"):
                rcp.request("GET", "/v1/stores/runners/cache")

            # throughput.store refuses live :8780
            with self.assertRaisesRegex(RuntimeError, "Refusing live Aurora Control Plane call"):
                tp_store._cp_request("http://127.0.0.1:8780", "tok", "GET", "/v1/cards/throughput")

            fake_home = tmp_path / "tp_home"
            fake_default = fake_home / ".hermes"
            fake_default.mkdir(parents=True)
            (fake_default / "aurora-cp.env").write_text(
                "HERMES_CP_API_TOKEN=prod-tok\nHERMES_AURORA_DATABASE_URL=postgresql://127.0.0.1:5432/hermes_test\n",
                encoding="utf-8",
            )
            alias_home = tmp_path / "alias_home"
            alias_home.mkdir()
            (alias_home / "aurora-cp.env").symlink_to(fake_default / "aurora-cp.env")
            try:
                with mock.patch.object(Path, "home", classmethod(lambda cls: fake_home)):
                    tp_store._aurora_guard()["_ENV_FILE_CACHE"].clear()
                    # pg_client.aurora_runners_config ignores protected ~/.hermes/aurora-cp.env
                    os.environ["HERMES_HOME"] = str(fake_default)
                    # PRIMARY is explicit but the protected token file is ignored:
                    # fail closed, never silently route this live path to SQLite.
                    with self.assertRaisesRegex(pg_client.CPHTTPError, "CP token; SQLite fallback refused"):
                        pg_client.aurora_runners_config(fake_default / "runners" / "state.sqlite")

                    # An alias outside an admitted home cannot configure the store or cards.
                    os.environ.pop("HERMES_HOME", None)
                    os.environ["HERMES_AURORA_KANBAN"] = "1"
                    with self.assertRaisesRegex(RuntimeError, "requires an exact default/profile path"):
                        tp_store._aurora_throughput_config(alias_home / "cache" / "throughput" / "series.sqlite")
                    with self.assertRaisesRegex(RuntimeError, "requires an exact default/profile path"):
                        tp_cards._aurora_cards_config(alias_home)

                    # The same alias is admitted when explicitly selected, but the symlinked
                    # production token is still refused by the pytest guard.
                    os.environ["HERMES_HOME"] = str(alias_home)
                    with self.assertRaisesRegex(RuntimeError, "CP token is missing"):
                        tp_cards._aurora_cards_config(alias_home)

                    # Force does not enroll arbitrary paths or read the protected default token.
                    eph_home = tmp_path / "hermes-work" / "run-1" / "hermes_home"
                    eph_home.mkdir(parents=True)
                    os.environ["HERMES_HOME"] = str(eph_home)
                    os.environ["HERMES_AURORA_STORES_FORCE"] = "1"
                    with self.assertRaisesRegex(RuntimeError, "requires an exact default/profile path"):
                        tp_store._aurora_throughput_config(tmp_path / "isolated.sqlite")
                    with self.assertRaisesRegex(RuntimeError, "CP token is missing"):
                        tp_store._aurora_throughput_config(eph_home / "cache" / "throughput" / "series.sqlite")

                    # The canonical default is permanently Aurora-backed, but its
                    # protected production token is unavailable under pytest.
                    with self.assertRaisesRegex(RuntimeError, "CP token is missing"):
                        tp_store._aurora_throughput_config(fake_default / "cache" / "throughput" / "series.sqlite")
            finally:
                tp_store._aurora_guard()["_ENV_FILE_CACHE"].clear()


if __name__ == "__main__":
    unittest.main()
