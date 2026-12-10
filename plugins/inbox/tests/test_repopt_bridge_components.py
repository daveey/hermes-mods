"""Compatibility contracts for the bridge's component boundary."""
import ast
import importlib.util
import os
from pathlib import Path
import shutil
import sys
from types import FunctionType
from unittest import mock

HERE = Path(__file__).resolve().parents[1]


def load(path, name="bridge_boundary_probe"):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    # Deliberately not registered and not imported as a package.
    spec.loader.exec_module(module)
    return module


def test_component_functions_keep_facade_globals_and_metadata():
    bridge = load(HERE / "repopt_bridge.py")
    names = []
    for path in HERE.glob("repopt_bridge_*.py"):
        assert len(path.read_text().splitlines()) <= 800
        names.extend(node.name for node in ast.parse(path.read_text()).body
                     if isinstance(node, ast.FunctionDef))
    assert names
    for name in names:
        function = getattr(bridge, name)
        assert isinstance(function, FunctionType)
        assert function.__globals__ is vars(bridge)
        assert function.__module__ == bridge.__name__
        assert function.__qualname__ == name
    assert bridge._AURORA_CP_PATH == HERE.parent / "aurora_cp.py"
    assert bridge.__annotations__["_REPOPT_STAMP"] == "Optional[tuple[str, int]]"
    assert "_LIST_CACHE" in bridge.__annotations__
    assert "_VIEW_CACHE" in bridge.__annotations__
    # A real cross-component path must observe a reassigned facade dependency.
    fake = object()
    with mock.patch.object(bridge, "_aurora_cp", return_value=fake):
        assert bridge._aurora_cp() is fake
    with mock.patch.object(bridge, "_cp_config", return_value="patched"):
        assert bridge._controls_bridge()._cp_config(None) == "patched"


def test_components_registered_only_during_execution(tmp_path):
    for path in [HERE / "repopt_bridge.py", *HERE.glob("repopt_bridge_*.py")]:
        shutil.copy2(path, tmp_path / path.name)
    component = tmp_path / "repopt_bridge_proposals.py"
    original = component.read_text()
    component.write_text(original + '\nimport sys\nassert __name__ in sys.modules\n')
    before = {name for name in sys.modules if name.startswith("bridge_boundary_probe_")}
    load(tmp_path / "repopt_bridge.py")
    assert {name for name in sys.modules if name.startswith("bridge_boundary_probe_")} == before
    component.write_text(original + '\nraise RuntimeError("component failure")\n')
    try:
        load(tmp_path / "repopt_bridge.py")
    except RuntimeError as exc:
        assert str(exc) == "component failure"
    else:
        raise AssertionError("component exception was swallowed")
    assert {name for name in sys.modules if name.startswith("bridge_boundary_probe_")} == before


def test_loads_have_independent_reassignable_state():
    first = load(HERE / "repopt_bridge.py", "bridge_first")
    second = load(HERE / "repopt_bridge.py", "bridge_second")
    for name in ("_CACHE_LOCK", "_LIST_CACHE", "_VIEW_CACHE", "_HELPER_CACHE",
                 "_LANE_CONTROL_LOCKS", "_REPOPT_LOCK"):
        assert getattr(first, name) is not getattr(second, name)
    first._CACHE_GEN = 40
    first._LIST_CACHE = {"probe": (0, {})}
    first.invalidate_cache()
    assert first._CACHE_GEN == 41
    assert first._LIST_CACHE == {}
    assert second._CACHE_GEN == 0


def test_dashboard_reloads_when_only_component_changes(tmp_path):
    for path in [HERE / "repopt_bridge.py", *HERE.glob("repopt_bridge_*.py")]:
        shutil.copy2(path, tmp_path / path.name)
    api = load(HERE / "dashboard/plugin_api.py", "bridge_api_boundary_probe")
    api._REPOPT = tmp_path / "repopt_bridge.py"
    first = api._repopt()
    assert api._repopt() is first
    component = tmp_path / "repopt_bridge_runtime.py"
    stamp = component.stat().st_mtime_ns
    # Same-size edits within a second must not reuse timestamp-based bytecode.
    component.write_text(component.read_text().replace("_TTL_S = 35.0", "_TTL_S = 36.0"))
    os.utime(component, ns=(stamp + 1, stamp + 1))
    edited = api._repopt()
    assert edited is not first
    assert edited._TTL_S == 36.0
    component.write_text(component.read_text() + '\n_BOUNDARY_RELOAD = True\n')
    os.utime(component, ns=(stamp + 1_000_000_000, stamp + 1_000_000_000))
    second = api._repopt()
    assert second is not first
    assert second._BOUNDARY_RELOAD is True
    assert api._repopt() is second
