"""Inject SQLite only into isolated unit fixtures; runtime tests bypass it."""
import importlib.machinery
import sys
import types
from pathlib import Path
import pytest

@pytest.fixture(autouse=True)
def sqlite_unit_fixtures(request, monkeypatch):
    if request.module.__name__.rsplit('.', 1)[-1] in {'tests_pg', 'tests_pg_wire', 'test_aurora_only'} or request.node.name.startswith('test_registration_defers_store_access'):
        return
    from tests_sqlite_fixture import install
    for module in list(sys.modules.values()) + list(vars(request.module).values()):
        if isinstance(module, types.ModuleType):
            install(module, monkeypatch)
    exec_module = importlib.machinery.SourceFileLoader.exec_module
    def load(loader, module):
        exec_module(loader, module)
        install(module, monkeypatch)
    monkeypatch.setattr(importlib.machinery.SourceFileLoader, 'exec_module', load)
