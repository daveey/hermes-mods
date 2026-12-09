"""Shared-helper loaders must never touch the process-global ``sys.argv``.

``runpy.run_path`` rewrites ``sys.argv[0]`` for the duration of the helper's execution. In the
gateway that transiently corrupted any thread reading ``sys.argv[0]`` (publication of the gateway
identity). Every plugin now loads sibling helpers (``aurora_cp.py``, ``kanban_inventory.py``,
``push-guard/guard.py``) through an identical ``_load_helper_vars`` importlib loader.
"""
from __future__ import annotations

import ast
import runpy
import sys
import threading
from pathlib import Path

import pytest

PLUGINS = Path(__file__).resolve().parents[2]
CANON_NAME = "_load_helper_vars"

HELPER_SRC = '''\
from __future__ import annotations
import sys
import time
from dataclasses import dataclass

seen_argv = list(sys.argv)
time.sleep(0.03)  # widen the window in which a concurrent reader could see a rewritten argv


@dataclass
class Row:
    name: str = "row"


ROW = Row()
'''


def _is_test_file(path: Path) -> bool:
    rel = path.relative_to(PLUGINS)
    return "tests" in rel.parts or rel.name.startswith(("test_", "tests_")) or "__pycache__" in rel.parts


def _plugin_sources():
    for path in sorted(PLUGINS.rglob("*.py")):
        if not _is_test_file(path):
            yield path, path.read_text(encoding="utf-8")


def _loader():
    from throughput_under_test import store

    return store._load_helper_vars


@pytest.fixture
def helper(tmp_path):
    path = tmp_path / "helper_mod.py"
    path.write_text(HELPER_SRC, encoding="utf-8")
    return path


def test_loader_leaves_argv_untouched_while_helper_executes(helper, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["/usr/bin/gateway-real-argv0", "--flag"])
    ns = _loader()(helper)
    assert ns["seen_argv"] == ["/usr/bin/gateway-real-argv0", "--flag"]
    assert sys.argv == ["/usr/bin/gateway-real-argv0", "--flag"]


def test_run_path_control_rewrites_argv0(helper, monkeypatch):
    """The failure this guards against: proves the argv assertion above can fail."""
    monkeypatch.setattr(sys, "argv", ["/usr/bin/gateway-real-argv0"])
    ns = runpy.run_path(str(helper))
    assert ns["seen_argv"][0] == str(helper)


def test_concurrent_loads_never_expose_a_rewritten_argv0(helper, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["/usr/bin/gateway-real-argv0"])
    load = _loader()
    observed: set[str] = set()
    stop = threading.Event()
    errors: list[BaseException] = []

    def sample():
        while not stop.is_set():
            observed.add(sys.argv[0])

    def work():
        try:
            for _ in range(5):
                assert load(helper)["seen_argv"] == ["/usr/bin/gateway-real-argv0"]
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    sampler = threading.Thread(target=sample)
    sampler.start()
    workers = [threading.Thread(target=work) for _ in range(6)]
    for t in workers:
        t.start()
    for t in workers:
        t.join()
    stop.set()
    sampler.join()
    assert not errors
    assert observed == {"/usr/bin/gateway-real-argv0"}


def test_loader_supports_dataclasses_and_leaves_no_sys_modules_residue(helper):
    before = set(sys.modules)
    ns = _loader()(helper)
    assert ns["ROW"].name == "row"
    assert type(ns["ROW"]).__name__ == "Row"
    assert not [n for n in set(sys.modules) - before if n.startswith("_hermes_helper_")]


def test_failed_load_propagates_and_leaves_no_sys_modules_residue(tmp_path):
    bad = tmp_path / "bad_helper.py"
    bad.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    before = set(sys.modules)
    with pytest.raises(RuntimeError, match="boom"):
        _loader()(bad)
    assert not [n for n in set(sys.modules) - before if n.startswith("_hermes_helper_")]


def test_each_load_is_an_isolated_copy(helper):
    load = _loader()
    assert load(helper) is not load(helper)
    assert load(helper)["ROW"] is not load(helper)["ROW"]


def test_every_plugin_helper_loader_is_the_canonical_loader():
    """One behaviour test covers all copies only if every copy stays byte-identical and defined at most once per file."""
    canon = None
    copies: list[tuple[Path, str]] = []
    duplicates: list[str] = []
    for path, src in _plugin_sources():
        if CANON_NAME not in src:
            continue
        tree = ast.parse(src)
        file_defs = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == CANON_NAME
        ]
        if len(file_defs) > 1:
            duplicates.append(f"{path.relative_to(PLUGINS)} defines {CANON_NAME} {len(file_defs)} times")
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == CANON_NAME:
                copies.append((path, ast.get_source_segment(src, node)))
    assert not duplicates, duplicates
    # Retirement removed a SQLite-only consumer. The invariant is that every
    # remaining discovered copy is canonical, not that dead consumers survive.
    assert copies, "no canonical helper loader found"
    canon = copies[0][1]
    drifted = [str(p.relative_to(PLUGINS)) for p, seg in copies if seg != canon]
    assert not drifted, f"{CANON_NAME} drifted from the canonical copy in: {drifted}"


def test_no_plugin_runs_helpers_in_process_with_run_path():
    """Subprocess launcher code lives in string constants; only real calls count here."""
    offenders = []
    for path, src in _plugin_sources():
        if "run_path" not in src:
            continue
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if name in {"run_path", "_inventory_run_path"}:
                    offenders.append(f"{path.relative_to(PLUGINS)}:{node.lineno}")
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.ImportFrom) and node.module == "runpy":
                offenders.append(f"{path.relative_to(PLUGINS)}:{node.lineno} from runpy import")
    assert not offenders, offenders