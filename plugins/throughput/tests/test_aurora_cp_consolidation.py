"""Consolidation tests for ``plugins/aurora_cp.py`` across host archetypes, HUD consistency, and AST guards."""
from __future__ import annotations

import ast
import importlib.util
import logging
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from throughput_under_test import cards as cards_mod
from throughput_under_test import sampler as sampler_mod
from throughput_under_test import store as store_mod
from throughput_under_test import value_scorer

PLUGINS_DIR = Path(__file__).resolve().parents[2]
API_PATH = Path(__file__).resolve().parents[1] / "dashboard" / "plugin_api.py"

SCRUB_KEYS = (
    "HERMES_AURORA_PRIMARY",
    "HERMES_AURORA_KANBAN",
    "HERMES_AURORA_THROUGHPUT",
    "HERMES_AURORA_SESSIONS",
    "HERMES_AURORA_STORES",
    "HERMES_AURORA_STORES_FORCE",
    "HERMES_AURORA_STORE_NAMESPACE",
    "HERMES_AURORA_VALUE",
    "HERMES_AURORA_CP_URL",
    "HERMES_CONTROL_PLANE_URL",
    "HERMES_AURORA_CP_TOKEN",
    "HERMES_CP_API_TOKEN",
    "HERMES_CONTROL_PLANE_TOKEN",
    "HERMES_HOME",
    "HERMES_WORKER_WORK_ROOT",
)


def _load_api():
    spec = importlib.util.spec_from_file_location("throughput_api_consolidation_test", API_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _scrub_aurora_env(monkeypatch) -> None:
    for key in SCRUB_KEYS:
        monkeypatch.delenv(key, raising=False)


def _make_local_state_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as con:
        con.execute(
            "CREATE TABLE sessions ("
            "id TEXT PRIMARY KEY, source TEXT, started_at REAL, ended_at REAL, "
            "input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER)"
        )
        con.execute("INSERT INTO sessions VALUES ('local-1', 'desktop', 1000, NULL, 120, 30, 0, 0)")


def test_three_archetype_file_only_matrix(tmp_path: Path, monkeypatch):
    """Verify hub, macbook/mini, and ephemeral_worker behavior with clean os.environ."""
    api = _load_api()
    monkeypatch.setattr(api, "pkg", lambda: SimpleNamespace(__name__="throughput_under_test"))

    # 1. hub archetype: aurora-cp.env has HERMES_AURORA_PRIMARY=1, HERMES_AURORA_KANBAN=1
    _scrub_aurora_env(monkeypatch)
    hub_home = tmp_path / "hub_user"
    hub_root = hub_home / ".hermes"
    hub_root.mkdir(parents=True)
    _make_local_state_db(hub_root / "state.db")
    (hub_root / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=1\n"
        "HERMES_AURORA_KANBAN=1\n"
        "HERMES_AURORA_CP_URL=http://127.0.0.1:18780\n"
        "HERMES_CP_API_TOKEN=tok-hub\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: hub_home))
    monkeypatch.setenv("HERMES_HOME", str(hub_root))
    monkeypatch.setenv("HERMES_AURORA_ALLOW_IN_PYTEST", "1")
    monkeypatch.setenv("HERMES_WORKER_WORK_ROOT", str(tmp_path / "no-worker-pool"))
    monkeypatch.setattr(sampler_mod, "hermes_root", lambda: hub_root)

    hub_series = sampler_mod.series_path(hub_root)
    assert store_mod._aurora_throughput_config(hub_series) == ("http://127.0.0.1:18780", "tok-hub", "default")
    assert cards_mod._aurora_cards_config(hub_root) == ("http://127.0.0.1:18780", "tok-hub")
    assert value_scorer.aurora_config(hub_root) == ("http://127.0.0.1:18780", "tok-hub")
    assert sampler_mod._aurora_primary_enabled_for(hub_root) is True
    assert sampler_mod.state_dbs(hub_root) == []
    hub_store = store_mod.Store(hub_series)
    assert hub_store._aurora == ("http://127.0.0.1:18780", "tok-hub", "default")
    assert api.check_storage_consistency(hub_root, hub_store) is True

    # 2. macbook/mini archetype: PRIMARY=0, SESSIONS=0, KANBAN=1, remote hub CP URL in aurora-cp.env/.env
    _scrub_aurora_env(monkeypatch)
    mac_home = tmp_path / "macbook_user"
    mac_root = mac_home / ".hermes"
    mac_root.mkdir(parents=True)
    _make_local_state_db(mac_root / "state.db")
    (mac_root / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=0\n"
        "HERMES_AURORA_SESSIONS=0\n"
        "HERMES_AURORA_KANBAN=1\n"
        "HERMES_AURORA_CP_URL=http://198.51.100.88:8780\n"
        "HERMES_CP_API_TOKEN=tok-mac\n",
        encoding="utf-8",
    )
    (mac_root / ".env").write_text(
        "HERMES_AURORA_PRIMARY=0\n"
        "HERMES_AURORA_SESSIONS=0\n"
        "HERMES_AURORA_KANBAN=1\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: mac_home))
    monkeypatch.setenv("HERMES_HOME", str(mac_root))
    monkeypatch.setenv("HERMES_AURORA_ALLOW_IN_PYTEST", "1")
    monkeypatch.setenv("HERMES_WORKER_WORK_ROOT", str(tmp_path / "no-mac-worker-pool"))
    monkeypatch.setattr(sampler_mod, "hermes_root", lambda: mac_root)

    mac_series = sampler_mod.series_path(mac_root)
    assert store_mod._aurora_throughput_config(mac_series) == ("http://198.51.100.88:8780", "tok-mac", "default")
    assert cards_mod._aurora_cards_config(mac_root) == ("http://198.51.100.88:8780", "tok-mac")
    assert value_scorer.aurora_config(mac_root) == ("http://198.51.100.88:8780", "tok-mac")
    # Local interactive sessions on MacBook/Mini stay in local SQLite and ARE sampled locally!
    assert sampler_mod._aurora_primary_enabled_for(mac_root) is False
    assert sampler_mod.state_dbs(mac_root) == [mac_root / "state.db"]
    assert sampler_mod.token_state_dbs(mac_root) == [mac_root / "state.db"]
    mac_store = store_mod.Store(mac_series)
    assert mac_store._aurora == ("http://198.51.100.88:8780", "tok-mac", "default")
    assert api.check_storage_consistency(mac_root, mac_store) is True

    # 3. ephemeral_worker archetype: HERMES_HOME under /hermes-work/run-1/hermes_home stays local unless forced
    _scrub_aurora_env(monkeypatch)
    worker_user_home = tmp_path / "worker_host_user"
    (worker_user_home / ".hermes").mkdir(parents=True)
    eph_root = tmp_path / "hermes-work" / "run-1" / "hermes_home"
    eph_root.mkdir(parents=True)
    (eph_root / ".env").write_text("OPENROUTER_API_KEY=dummy\n", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: worker_user_home))
    monkeypatch.setenv("HERMES_HOME", str(eph_root))
    monkeypatch.setenv("HERMES_AURORA_ALLOW_IN_PYTEST", "1")
    # Even if HERMES_AURORA_KANBAN=1 is inherited in os.environ for card CLI calls, ephemeral Store stays local:
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "1")

    eph_series = sampler_mod.series_path(eph_root)
    assert store_mod._is_live_throughput_path(eph_series) == (False, "default")
    assert store_mod._aurora_throughput_config(eph_series) is None
    eph_store = store_mod.Store(eph_series)
    assert eph_store._aurora is None
    isolated_store = store_mod.Store(tmp_path / "scratch_series.sqlite")
    assert isolated_store._aurora is None

    # Explicit force still enables Aurora on isolated/ephemeral paths when requested in tests:
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:18781")
    monkeypatch.setenv("HERMES_AURORA_STORES_FORCE", "1")
    assert store_mod._aurora_throughput_config(eph_series) == ("http://127.0.0.1:18781", "", "default")


def test_env_precedence_os_environ_over_aurora_cp_env_over_dotenv(tmp_path: Path, monkeypatch):
    _scrub_aurora_env(monkeypatch)
    root = tmp_path / "precedence_home"
    root.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(root))

    (root / ".env").write_text(
        "HERMES_AURORA_KANBAN=1\n"
        "HERMES_AURORA_CP_URL=http://127.0.0.1:19001\n"
        "HERMES_CP_API_TOKEN=tok-from-dotenv\n",
        encoding="utf-8",
    )
    series = sampler_mod.series_path(root)
    assert store_mod._aurora_throughput_config(series) == ("http://127.0.0.1:19001", "tok-from-dotenv", "default")
    assert value_scorer.aurora_config(root) == ("http://127.0.0.1:19001", "tok-from-dotenv")

    (root / "aurora-cp.env").write_text(
        "HERMES_AURORA_CP_URL=http://127.0.0.1:19002\n"
        "HERMES_CP_API_TOKEN=tok-from-cp-env\n",
        encoding="utf-8",
    )
    assert store_mod._aurora_throughput_config(series) == ("http://127.0.0.1:19002", "tok-from-cp-env", "default")
    assert value_scorer.aurora_config(root) == ("http://127.0.0.1:19002", "tok-from-cp-env")

    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:19003")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "tok-from-os-env")
    assert store_mod._aurora_throughput_config(series) == ("http://127.0.0.1:19003", "tok-from-os-env", "default")
    assert value_scorer.aurora_config(root) == ("http://127.0.0.1:19003", "tok-from-os-env")


def test_synonym_group_layer_precedence_os_over_cp_env_over_dotenv(tmp_path: Path, monkeypatch):
    """P1 regression: synonym keys resolve layer-by-layer (os.environ > aurora-cp.env > .env), never key-by-key."""
    _scrub_aurora_env(monkeypatch)
    monkeypatch.delenv("HERMES_AURORA_ALLOW_IN_PYTEST", raising=False)
    root = tmp_path / "synonym_home"
    root.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(root))

    # .env sets the FIRST synonym in TOKEN_KEYS and URL_KEYS
    (root / ".env").write_text(
        "HERMES_AURORA_KANBAN=1\n"
        "HERMES_AURORA_CP_URL=http://127.0.0.1:19201\n"
        "HERMES_AURORA_CP_TOKEN=tok-dotenv-first-synonym\n",
        encoding="utf-8",
    )
    # aurora-cp.env sets the SECOND synonym in TOKEN_KEYS and URL_KEYS -> must beat .env!
    (root / "aurora-cp.env").write_text(
        "HERMES_CONTROL_PLANE_URL=http://127.0.0.1:19202\n"
        "HERMES_CP_API_TOKEN=tok-cp-env-second-synonym\n",
        encoding="utf-8",
    )
    series = sampler_mod.series_path(root)
    assert store_mod._aurora_throughput_config(series) == (
        "http://127.0.0.1:19202",
        "tok-cp-env-second-synonym",
        "default",
    )
    assert cards_mod._aurora_cards_config(root) == ("http://127.0.0.1:19202", "tok-cp-env-second-synonym")
    assert value_scorer.aurora_config(root) == ("http://127.0.0.1:19202", "tok-cp-env-second-synonym")

    # os.environ sets the THIRD token synonym and SECOND URL synonym -> must beat aurora-cp.env and .env!
    monkeypatch.setenv("HERMES_CONTROL_PLANE_URL", "http://127.0.0.1:19203")
    monkeypatch.setenv("HERMES_CONTROL_PLANE_TOKEN", "tok-os-third-synonym")
    assert store_mod._aurora_throughput_config(series) == (
        "http://127.0.0.1:19203",
        "tok-os-third-synonym",
        "default",
    )
    assert cards_mod._aurora_cards_config(root) == ("http://127.0.0.1:19203", "tok-os-third-synonym")
    assert value_scorer.aurora_config(root) == ("http://127.0.0.1:19203", "tok-os-third-synonym")


def test_ephemeral_worker_force_never_leaks_host_default_hermes_env(tmp_path: Path, monkeypatch):
    """P1 regression: forced Store under ephemeral HERMES_HOME must never read host ~/.hermes env files."""
    _scrub_aurora_env(monkeypatch)
    host_user = tmp_path / "host_user"
    host_hermes = host_user / ".hermes"
    host_hermes.mkdir(parents=True)
    for fname in ("aurora-cp.env", ".env"):
        (host_hermes / fname).write_text(
            "HERMES_AURORA_PRIMARY=1\n"
            "HERMES_AURORA_CP_URL=http://198.51.100.99:8780\n"
            "HERMES_CP_API_TOKEN=LEAKED-HOST-SECRET\n",
            encoding="utf-8",
        )
    eph_home = tmp_path / "hermes-work" / "run-42" / "hermes_home"
    eph_home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: host_user))
    monkeypatch.setenv("HERMES_HOME", str(eph_home))
    monkeypatch.setenv("HERMES_AURORA_STORES_FORCE", "1")

    # 1) Under standard pytest guard (HERMES_AURORA_ALLOW_IN_PYTEST unset):
    monkeypatch.delenv("HERMES_AURORA_ALLOW_IN_PYTEST", raising=False)
    cfg_pytest = store_mod._aurora_throughput_config(tmp_path / "isolated_series.sqlite")
    assert cfg_pytest == ("http://127.0.0.1:8780", "", "default")
    # Even pointing directly at ~/.hermes/cache/throughput/series.sqlite under pytest blocks ~/.hermes env files!
    cfg_host_pytest = store_mod._aurora_throughput_config(sampler_mod.series_path(host_hermes))
    assert cfg_host_pytest == ("http://127.0.0.1:8780", "", "default")

    # 2) Outside pytest (HERMES_AURORA_ALLOW_IN_PYTEST=1): ephemeral worker home still NEVER reads host ~/.hermes!
    monkeypatch.setenv("HERMES_AURORA_ALLOW_IN_PYTEST", "1")
    cfg_prod = store_mod._aurora_throughput_config(sampler_mod.series_path(eph_home))
    assert cfg_prod == ("http://127.0.0.1:8780", "", "default")


def test_sampler_aurora_primary_blocks_protected_default_home_under_pytest(tmp_path: Path, monkeypatch):
    """P1 regression: sampler._aurora_primary_enabled_for must respect pytest env-file guard on ~/.hermes."""
    _scrub_aurora_env(monkeypatch)
    monkeypatch.delenv("HERMES_AURORA_ALLOW_IN_PYTEST", raising=False)
    host_user = tmp_path / "sampler_host_user"
    host_hermes = host_user / ".hermes"
    host_hermes.mkdir(parents=True)
    _make_local_state_db(host_hermes / "state.db")
    for fname in ("aurora-cp.env", ".env"):
        (host_hermes / fname).write_text(
            "HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_SESSIONS=1\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: host_user))
    monkeypatch.setattr(sampler_mod, "hermes_root", lambda: host_hermes)

    assert sampler_mod._aurora_primary_enabled_for(host_hermes) is False
    monkeypatch.setenv("HERMES_AURORA_STORES_FORCE", "1")
    assert sampler_mod._aurora_primary_enabled_for(host_hermes) is False


def test_storage_consistency_logs_warning_on_divergence(tmp_path: Path, monkeypatch, caplog):
    _scrub_aurora_env(monkeypatch)
    api = _load_api()
    monkeypatch.setattr(api, "pkg", lambda: SimpleNamespace(__name__="throughput_under_test"))

    root = tmp_path / "divergent_home"
    root.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(root))
    # Enable KANBAN without a token: store/cards allow empty token, but value_scorer requires a token -> diverges!
    (root / "aurora-cp.env").write_text(
        "HERMES_AURORA_KANBAN=1\n"
        "HERMES_AURORA_CP_URL=http://127.0.0.1:19100\n",
        encoding="utf-8",
    )
    st = store_mod.Store(sampler_mod.series_path(root))
    assert st._aurora is not None
    with caplog.at_level(logging.WARNING, logger="hermes.plugins.throughput"):
        ok = api.check_storage_consistency(root, st)
    assert ok is False
    assert any("storage backend mismatch" in rec.message for rec in caplog.records)


def _is_test_path(path: Path) -> bool:
    rel = path.relative_to(PLUGINS_DIR)
    return (
        "tests" in rel.parts
        or "test" in rel.parts
        or path.name.startswith(("test_", "tests_"))
        or "__pycache__" in rel.parts
    )


def _docstring_constant_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def test_ast_forbids_bespoke_aurora_cp_env_parsers_outside_aurora_cp():
    """Ensure no non-test plugin module outside ``plugins/aurora_cp.py`` parses aurora-cp.env or hardcodes CP URL/token keys."""
    aurora_cp_file = (PLUGINS_DIR / "aurora_cp.py").resolve()
    forbidden_fn_names = {"_read_env_file", "_read_aurora_cp_env", "_env_file"}
    forbidden_consts = {"_ENV_FILE_CACHE", "_DEFAULT_CP_URL", "_AURORA_TRUTHY", "_AURORA_FALSY"}
    forbidden_literals = {
        "aurora-cp.env",
        "HERMES_AURORA_CP_URL",
        "HERMES_CONTROL_PLANE_URL",
        "HERMES_AURORA_CP_TOKEN",
        "HERMES_CP_API_TOKEN",
        "HERMES_CONTROL_PLANE_TOKEN",
    }
    offenders: list[str] = []

    for path in sorted(PLUGINS_DIR.rglob("*.py")):
        if path.resolve() == aurora_cp_file or _is_test_path(path):
            continue
        src = path.read_text(encoding="utf-8")
        rel = str(path.relative_to(PLUGINS_DIR))
        tree = ast.parse(src, filename=rel)
        docstring_ids = _docstring_constant_ids(tree)

        for node in tree.body:
            if isinstance(node, ast.Assign):
                is_alias = (
                    isinstance(node.value, ast.Subscript)
                    and isinstance(node.value.slice, ast.Constant)
                    and isinstance(node.value.value, (ast.Name, ast.Call))
                )
                if is_alias:
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in forbidden_consts:
                        offenders.append(f"{rel}:{node.lineno} duplicates {target.id}")

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in forbidden_fn_names:
                offenders.append(f"{rel}:{node.lineno} defines bespoke {node.name}()")
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstring_ids
            ):
                for needle in forbidden_literals:
                    if needle in node.value:
                        offenders.append(
                            f"{rel}:{node.lineno} hardcodes {needle!r} outside plugins/aurora_cp.py"
                        )

    assert not offenders, "Bespoke aurora-cp.env / CP env handling detected outside plugins/aurora_cp.py:\n" + "\n".join(offenders)
