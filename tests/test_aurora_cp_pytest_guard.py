"""Regression tests for the shared in-process pytest live-Aurora Control Plane guard across hermes-mods."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "plugins"


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, PLUGINS / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_aurora_cp_pytest_guard_helpers_and_http_block(monkeypatch, tmp_path):
    acp = _load("_test_aurora_cp_guard", "aurora_cp.py")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_aurora_cp_pytest_guard.py::test_helpers")
    monkeypatch.delenv("HERMES_AURORA_ALLOW_IN_PYTEST", raising=False)

    assert acp.pytest_live_aurora_blocked({"PYTEST_CURRENT_TEST": "x"}) is True
    assert acp.pytest_live_aurora_blocked({"PYTEST_VERSION": "8.0"}) is True
    assert acp.pytest_live_aurora_blocked({"HERMES_TEST_ISOLATION": "1"}) is True
    assert acp.pytest_live_aurora_blocked({}) is False
    assert acp.pytest_live_aurora_blocked({"PYTEST_CURRENT_TEST": "x", "HERMES_AURORA_ALLOW_IN_PYTEST": "1"}) is False

    for bad_url in (
        "http://127.0.0.1:8780",
        "http://localhost",
        "http://[::1]:8780",
        "http://198.51.100.10:8780",
        "http://127.0.0.1:notaport",
        "http://127.0.0.1:99999",
    ):
        assert acp.is_live_control_plane_url(bad_url) is True
        with pytest.raises(RuntimeError, match="Refusing live Aurora Control Plane call"):
            acp.get(bad_url, "tok", "/v1/cards")

    assert acp.is_live_control_plane_url("http://127.0.0.1:18780") is False
    assert acp.is_live_control_plane_url("http://[::1]:18780") is False

    # Env-file root guard blocks empty, "~/.hermes", Path.home()/.hermes, and symlinks aliasing them
    default_home = Path.home() / ".hermes"
    assert acp.env_files_allowed_under_pytest("") is False
    assert acp.env_files_allowed_under_pytest("~/.hermes", default_home) is False
    assert acp.env_files_allowed_under_pytest(str(default_home), default_home) is False
    assert acp.env_files_allowed_under_pytest(str(tmp_path), default_home) is True

    fake_home = tmp_path / "fake_home"
    fake_default = fake_home / ".hermes"
    fake_default.mkdir(parents=True)
    (fake_default / "aurora-cp.env").write_text("HERMES_CP_API_TOKEN=prod-secret\n", encoding="utf-8")
    alias_home = tmp_path / "alias_home"
    alias_home.mkdir()
    (alias_home / "aurora-cp.env").symlink_to(fake_default / "aurora-cp.env")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert acp.env_files_allowed_under_pytest(str(alias_home)) is False

    # Postgres DSN guard blocks live hermes_local/non-loopback while permitting hermes_test
    assert acp.is_live_postgres_dsn("postgresql://127.0.0.1:5432/hermes_local") is True
    assert acp.is_live_postgres_dsn("postgresql://aurora.example.internal:5432/hermes") is True
    assert acp.is_live_postgres_dsn("postgresql://127.0.0.1:5432/hermes_test") is False


def test_session_panel_aurora_asks_blocks_live_cp_and_prod_env(monkeypatch, tmp_path):
    aa = _load("_test_sp_aurora_asks_guard", "session-panel/aurora_asks.py")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_aurora_cp_pytest_guard.py::test_asks")
    monkeypatch.delenv("HERMES_AURORA_ALLOW_IN_PYTEST", raising=False)
    monkeypatch.delenv("HERMES_AURORA_CP_TOKEN", raising=False)
    monkeypatch.delenv("HERMES_CP_API_TOKEN", raising=False)
    monkeypatch.delenv("HERMES_CONTROL_PLANE_TOKEN", raising=False)

    fake_home = tmp_path / "home"
    fake_default = fake_home / ".hermes"
    fake_default.mkdir(parents=True)
    (fake_default / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=1\nHERMES_CP_API_TOKEN=prod-tok\n", encoding="utf-8"
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    aa._ENV_FILE_CACHE.clear()
    monkeypatch.setenv("HERMES_HOME", "~/.hermes")
    assert aa._load_aurora_env_file() == {}
    monkeypatch.setenv("HERMES_HOME", str(fake_default))
    assert aa._load_aurora_env_file() == {}

    client = aa.AuroraAsksClient(base_url="http://127.0.0.1:8780", api_token="tok")
    with pytest.raises(aa.AuroraAsksError, match="Refusing live Aurora Control Plane call"):
        client.get_session_state("s_should_never_hit")


def test_runners_throughput_and_latency_block_live_aurora_in_pytest(monkeypatch, tmp_path):
    pg_client = _load("_test_runners_pg_client_guard", "runners/pg_client.py")
    # Load throughput package modules via a synthetic package so relative imports resolve without colliding with core's plugins/
    import types
    tp_pkg = types.ModuleType("_test_tp_pkg")
    tp_pkg.__path__ = [str(PLUGINS / "throughput")]
    sys.modules["_test_tp_pkg"] = tp_pkg
    tp_store = _load("_test_tp_pkg.store", "throughput/store.py")
    _load("_test_tp_pkg.overhead", "throughput/overhead.py")
    _load("_test_tp_pkg.sampler", "throughput/sampler.py")
    tp_cards = _load("_test_tp_pkg.cards", "throughput/cards.py")
    lat_store = _load("_test_lat_store_guard", "latency/store.py")

    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_aurora_cp_pytest_guard.py::test_all_clients")
    monkeypatch.delenv("HERMES_AURORA_ALLOW_IN_PYTEST", raising=False)

    # runners.pg_client refuses live :8780
    rcp = pg_client.RunnersCPClient("http://127.0.0.1:8780", "tok", "default")
    with pytest.raises(pg_client.CPHTTPError, match="Refusing live Aurora Control Plane call"):
        rcp.request("GET", "/v1/stores/runners/cache")

    # throughput.store refuses live :8780
    with pytest.raises(RuntimeError, match="Refusing live Aurora Control Plane call"):
        tp_store._cp_request("http://127.0.0.1:8780", "tok", "GET", "/v1/cards/throughput")

    # throughput.cards ignores ~/.hermes/aurora-cp.env inside pytest
    fake_home = tmp_path / "tp_home"
    fake_default = fake_home / ".hermes"
    fake_default.mkdir(parents=True)
    (fake_default / "aurora-cp.env").write_text("HERMES_CP_API_TOKEN=prod-tok\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.delenv("HERMES_AURORA_CP_TOKEN", raising=False)
    monkeypatch.delenv("HERMES_CP_API_TOKEN", raising=False)
    monkeypatch.delenv("HERMES_CONTROL_PLANE_TOKEN", raising=False)
    tp_store._ENV_FILE_CACHE.clear()
    cfg = tp_cards._aurora_cards_config(fake_default)
    assert cfg is None or cfg[1] == ""

    # latency.store refuses hermes_local fallback and live DB URL inside pytest
    monkeypatch.delenv("HERMES_LATENCY_DATABASE_URL", raising=False)
    monkeypatch.delenv("HERMES_AURORA_DATABASE_URL", raising=False)
    assert lat_store.resolve_pg_dsn(fake_default) is None
    monkeypatch.setenv("HERMES_AURORA_DATABASE_URL", "postgresql://127.0.0.1:5432/hermes_local")
    assert lat_store.resolve_pg_dsn(tmp_path) is None
    monkeypatch.setenv("HERMES_LATENCY_DATABASE_URL", "postgresql://127.0.0.1:5432/hermes_test")
    assert lat_store.resolve_pg_dsn(tmp_path) == "postgresql://127.0.0.1:5432/hermes_test"
