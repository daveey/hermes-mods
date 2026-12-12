"""Keep core's launch bootstrap from replacing the pytest process.

Core imports hermes_bootstrap lazily (SessionDB.append_message -> agent.conversation_loop ->
agent.process_bootstrap -> hermes_bootstrap). Its import runs venv_sync.prepare_launch, which on a
self-managed data root rebuilds a runtime and os.execv()s into the store interpreter. Under pytest that
swaps the process for an interpreter without pytest: the run dies mid-test with no summary line (rc 0/1
depending on -v/-q). Our fixtures also point HERMES_HOME at a tmp_path, which is always such a root.
HERMES_DISABLE_LAZY_INSTALLS=1 makes prepare_launch return None, so the import is side-effect free.
"""
import importlib.util
import os
import threading

os.environ["HERMES_DISABLE_LAZY_INSTALLS"] = "1"

import pytest

# Core modules the store and its callers import (SessionDB, the Kanban board, the delegation context).
CORE_MODULES = ("hermes_state", "hermes_state_ids", "hermes_constants", "hermes_cli", "agent")


def _missing_core() -> list[str]:
    missing = []
    for name in CORE_MODULES:
        try:
            if importlib.util.find_spec(name) is None:
                missing.append(name)
        except (ImportError, ValueError):
            missing.append(name)
    return missing


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "needs_core: test runs the real Hermes core (hermes_state SessionDB, Kanban board); "
        "skipped only when core is not importable and no core checkout was selected",
    )


def pytest_collection_modifyitems(config, items):
    """Skip core-backed tests when core is absent (public plugin-suites CI has no core checkout).

    A run that selected a core (scripts/test-all sets HERMES_CORE_SOURCE) never skips: there a missing
    core module is a broken environment and must fail loudly, so the same tests keep running with core.
    """
    if os.environ.get("HERMES_CORE_SOURCE"):
        return
    missing = _missing_core()
    if not missing:
        return
    skip = pytest.mark.skip(reason=f"needs Hermes core (not importable: {', '.join(missing)}); "
                                   "run via scripts/test-all with a core checkout")
    for item in items:
        if item.get_closest_marker("needs_core"):
            item.add_marker(skip)


@pytest.fixture
def no_inbox_watcher_leaks():
    """Run after dependent fixtures tear down, so missing stop/join stays RED."""
    import threading
    before = set(threading.enumerate())
    yield
    leaked = [thread for thread in threading.enumerate()
              if thread not in before and thread.name == "inbox-watch"]
    assert not leaked, f"Inbox watcher threads survived fixture teardown: {leaked}"


@pytest.fixture(autouse=True)
def joined_inbox_watchers(monkeypatch):
    """Retire each test's real watchers before its store/env patches are undone.

    API modules are loaded under several names, sometimes outside sys.modules.
    Track their actual thread starts instead of relying on one module's WATCH.
    A leaked watcher can otherwise enter a later test's process-global CP mock.
    """
    started = []
    start = threading.Thread.start

    def tracked_start(thread, *args, **kwargs):
        target = getattr(thread, '_target', None)
        watcher = getattr(target, '__self__', None)
        stop = getattr(watcher, 'stop', None)
        result = start(thread, *args, **kwargs)
        if thread.name == 'inbox-watch' and isinstance(stop, threading.Event):
            started.append((thread, stop))
        return result

    monkeypatch.setattr(threading.Thread, 'start', tracked_start)
    try:
        yield
    finally:
        for thread, stop in started:
            stop.set()
        for thread, _ in started:
            thread.join(timeout=5)
            assert not thread.is_alive(), 'test-owned Inbox watcher did not stop'


@pytest.fixture(autouse=True)
def isolated_stores(tmp_path, monkeypatch, joined_inbox_watchers):
    """Every test, including parser/error paths, gets private stores before executing."""
    for key in list(os.environ):
        if key.startswith(("HERMES_AURORA", "HERMES_CP_", "HERMES_CONTROL_PLANE", "HERMES_LLM_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(tmp_path / "kanban.db"))
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    # A worker/gateway shell carries HERMES_AURORA_KANBAN=1 and the live control-plane URL: the legacy SQLite
    # tests must stay on their temp board, and nothing here may reach the live control plane.
    monkeypatch.setenv("HERMES_AURORA_KANBAN", "0")
    monkeypatch.delenv("HERMES_AURORA_PRIMARY", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_WORKER_TASK", raising=False)
    monkeypatch.delenv("HERMES_CRON_SESSION", raising=False)
    # A Kanban worker's shell carries the core write fence (value = the real Hermes root). pytest's
    # tmp_path sits under TMPDIR=<root>/cache/scratch, i.e. inside that root, so a temp board would
    # be opened read-only and a missing kanban.db fails with "unable to open database file".
    monkeypatch.delenv("HERMES_DELEGATED_CHILD_CONTEXT", raising=False)
    monkeypatch.delenv("HERMES_DELEGATED_CHILD_OWNER", raising=False)

@pytest.fixture(autouse=True)
def sqlite_unit_fixtures(request, monkeypatch):
    """Inject the retired SQLite implementation ONLY into legacy unit fixtures.

    Aurora-only selection/transport tests deliberately bypass this injection.
    """
    import importlib.machinery
    import sys
    import types
    from sqlite_fixture import install, install_core_backend
    if request.module.__name__.rsplit('.', 1)[-1] in {
        'test_pg_sidecar', 'test_pg_routing', 'test_observation_routes',
        'test_runtime_store', 'test_aurora_only',
    }:
        return
    install_core_backend(monkeypatch)
    # Some test loaders don't register their store modules in sys.modules.
    modules = list(sys.modules.values()) + list(vars(request.module).values())
    # Collection helpers may keep an unregistered store in another test module.
    for owner in list(sys.modules.values()):
        filename = getattr(owner, '__file__', None)
        if isinstance(filename, str) and '/inbox/tests/' in filename.replace('\\', '/'):
            modules.extend(vars(owner).values())
    for module in modules:
        if isinstance(module, types.ModuleType):
            install(module, monkeypatch)
    exec_module = importlib.machinery.SourceFileLoader.exec_module
    def load(loader, module):
        exec_module(loader, module)
        install(module, monkeypatch)
    monkeypatch.setattr(importlib.machinery.SourceFileLoader, 'exec_module', load)
