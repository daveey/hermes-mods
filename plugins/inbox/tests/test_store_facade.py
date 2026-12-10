"""Compatibility contract for the path-loaded Inbox store facade."""
import importlib.util
import inspect
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / "store.py")
    module = importlib.util.module_from_spec(spec)
    # Real consumers also execute unregistered modules under arbitrary names.
    spec.loader.exec_module(module)
    return module


def test_unregistered_loads_keep_independent_state_and_facade_paths():
    argv = list(sys.argv)
    first = load("_inbox_facade_first")
    second = load("_inbox_facade_second")
    assert "_inbox_facade_first" not in sys.modules
    assert "_inbox_facade_second" not in sys.modules
    assert sys.argv == argv
    assert first.__file__ == str(HERE / "store.py")
    assert first.__doc__.startswith("Hermes Inbox store.")
    assert first.Inbox is not second.Inbox
    assert first._lock is not second._lock
    assert first._UNSET is not second._UNSET
    assert first.storage is second.storage  # shared exception identity, as before
    first._AURORA_CP_CACHE = {"patched": True}
    assert second._AURORA_CP_CACHE is None


def test_extracted_functions_keep_live_facade_globals(monkeypatch):
    store = load("_inbox_facade_globals")
    # Re-exports with foreign globals would silently break callers' monkeypatches.
    for name, function in vars(store).items():
        if inspect.isfunction(function) and function.__module__ == store.__name__:
            assert inspect.unwrap(function).__globals__ is vars(store), name
    for name in dir(store.Inbox):
        function = getattr(store.Inbox, name)
        if inspect.ismethod(function):
            function = function.__func__
        if inspect.isfunction(function) and function.__module__ == store.__name__:
            assert inspect.unwrap(function).__globals__ is vars(store), name
    monkeypatch.setattr(store, "_aurora_client", lambda: None)
    try:
        store.kanban_task_creator(title="Decision", body="", assignee="default")
    except store.TaskError as exc:
        assert "must be selected" in str(exc)
    else:
        raise AssertionError("patched facade helper was ignored")
    monkeypatch.setattr(store, "_load_helper_vars", lambda path: {"path": path})
    assert store._aurora_cp()["path"] == str(HERE.parent / "aurora_cp.py")


def test_store_components_remain_bounded_and_tracebacks_name_the_owner():
    store = load("_inbox_facade_sources")
    components = sorted(HERE.glob("store_*.py"))
    assert len(components) == 7
    for path in [HERE / "store.py", *components]:
        assert len(path.read_text().splitlines()) <= 800, path.name
    assert Path(store.Inbox.post.__code__.co_filename).name == "store_posting.py"
    assert Path(store.Inbox.act.__code__.co_filename).name == "store_actions.py"
    assert Path(store.public_item.__code__.co_filename).name == "store_projection.py"
    assert Path(store.build_discussion_seed.__code__.co_filename).name == "store_discussions.py"
