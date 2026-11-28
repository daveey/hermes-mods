"""The off-package SessionState request adapter loads dashboard/plugin_api.py once per process."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
KEY = 'user_steps_session_state_api'
CONTEXT = {'home': '/h', 'tip': 'chat', 'lineage': 'chat'}


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_off_package_reads_reuse_one_loaded_api(monkeypatch):
    adapter = load_module('state_request_adapter_loading', ROOT / 'session_state.py')
    calls = []
    api = SimpleNamespace(panel_requests=lambda home, tip, lineage, reconcile: calls.append(
        (home, tip, lineage, reconcile)) or [])
    monkeypatch.setitem(sys.modules, KEY, api)

    def no_reload(*args, **kwargs):
        raise AssertionError('plugin_api.py re-executed on a collector read')

    monkeypatch.setattr(importlib.util, 'spec_from_file_location', no_reload)
    assert adapter.read_requests(CONTEXT) == []
    assert adapter.read_requests(CONTEXT) == []
    assert calls == [('/h', 'chat', 'chat', False)] * 2


def test_first_off_package_read_loads_then_caches(monkeypatch, tmp_path):
    adapter = load_module('state_request_adapter_first_load', ROOT / 'session_state.py')
    monkeypatch.delitem(sys.modules, KEY, raising=False)
    stand_in = tmp_path / 'plugin_api.py'
    stand_in.write_text('LOADS = []\nLOADS.append(1)\n'
                        'def panel_requests(home, tip, lineage, reconcile):\n    return [tip]\n')
    loads = []
    real = importlib.util.spec_from_file_location

    def counted(name, path, *args, **kwargs):
        loads.append((name, path))
        return real(name, stand_in)  # the stand-in keeps this contract test independent of core

    monkeypatch.setattr(importlib.util, 'spec_from_file_location', counted)
    try:
        assert adapter.read_requests(CONTEXT) == ['chat']
        assert adapter.read_requests(CONTEXT) == ['chat']
        assert len(loads) == 1
        assert loads[0][0] == KEY and loads[0][1] == ROOT / 'dashboard' / 'plugin_api.py'
        assert sys.modules[KEY].LOADS == [1]
    finally:
        monkeypatch.delitem(sys.modules, KEY, raising=False)
