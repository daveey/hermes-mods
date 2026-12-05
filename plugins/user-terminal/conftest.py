"""Direct-handler unit fixtures are not runtime dispatch invocations.

Only collaborators are injected here; real control/env custody lives in
 test_plugin_runtime. No production fallback or core module replacement exists.
Without core, transport unit tests receive identity argv/environment collaborators;
they prove opener behavior, NOT scrubbing. Scrub tests require the real public API.
"""
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
import pytest

from cp_test_lane import (pytest_addoption, pytest_collection_modifyitems,
                          pytest_runtest_makereport, pytest_terminal_summary)
from cp_test_lane import pytest_configure as configure_cp_lane


@pytest.fixture(autouse=True)
def unit_tool_control(request, monkeypatch):
    if request.node.get_closest_marker('runtime_dispatch'):
        return
    source = Path(__file__).with_name('__init__.py').resolve()
    modules = list(sys.modules.values()) + list(vars(request.node.module).values())
    if 'ut' in request.fixturenames:
        modules.append(request.getfixturevalue('ut'))
    try:
        has_core = importlib.util.find_spec('hermes_cli.plugin_runtime') is not None
    except (ImportError, ValueError):
        has_core = False
    for module in modules:
        if not isinstance(module, ModuleType):
            continue
        path = getattr(module, '__file__', None)
        if path and Path(path).resolve() == source:
            if getattr(module._tool_control, '__name__', '') == '_tool_control':
                monkeypatch.setattr(module, '_tool_control', lambda **_: 'continue')
            if not has_core:
                monkeypatch.setattr(module, 'launch_env', lambda: dict(os.environ))
                monkeypatch.setattr(module, 'launch_argv', lambda argv: list(argv))


def pytest_configure(config):
    configure_cp_lane(config)
    config.addinivalue_line('markers', 'runtime_dispatch: exercises real bound public runtime control')
