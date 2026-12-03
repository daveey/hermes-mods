"""Audit actual shipped account wrapper against the peer's real composition guard.

Core recovery is a disposable source-backed stub; no installed core is patched.
"""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]


def load(path, name, monkeypatch):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def composition(tmp_path, monkeypatch):
    selection = load(ROOT / 'account-usage/selection.py', 'account_usage_selection', monkeypatch)
    peer = load(ROOT / 'fast-rate-limit-fallback/__init__.py', 'shipped_peer_test', monkeypatch)
    core_file = tmp_path / 'core_recovery.py'
    core_file.write_text('def recover_with_credential_pool(agent, **kwargs):\n    return (False, kwargs)\n')
    helpers = load(core_file, 'agent.agent_runtime_helpers', monkeypatch)
    agent_module = ModuleType('agent')
    agent_module.agent_runtime_helpers = helpers
    monkeypatch.setitem(sys.modules, 'agent', agent_module)
    original = helpers.recover_with_credential_pool
    # Build the real shipped wrapper and its ownership ledger without installing
    # unrelated client seams or depending on a particular installed core version.
    owner = object.__new__(selection.ExecutionIntegration)
    owner.active = True
    wrapper = owner.recovery_wrapper(original)
    owner.patches = [(helpers, 'recover_with_credential_pool', original, wrapper)]
    helpers.recover_with_credential_pool = wrapper
    return selection, peer, owner, original, wrapper


@pytest.mark.parametrize('cached', [False, True])
def test_shipped_account_wrapper_is_accepted_and_forgeries_rejected(composition, tmp_path, cached):
    selection, peer, owner, original, wrapper = composition
    cache = peer._Fingerprints(tmp_path) if cached else None
    assert peer._audited_recovery_base(wrapper, cache) is original
    # A warm cache must retain the same live-code/ownership checks.
    assert peer._audited_recovery_base(wrapper, cache) is original
    assert wrapper(SimpleNamespace(), status_code=429, has_retried_429=False)[0] is False
    owner.active = False
    with pytest.raises(ValueError, match='unowned'):
        peer._audited_recovery_base(wrapper, cache)
    owner.active = True
    saved = wrapper.__code__
    def foreign(original):
        def recover(*args, **kwargs):
            return original
        return recover
    wrapper.__code__ = foreign(original).__code__
    try:
        with pytest.raises(ValueError, match='foreign recovery wrapper'):
            peer._audited_recovery_base(wrapper, cache)
    finally:
        wrapper.__code__ = saved


def test_shipped_peer_rejects_modified_adapter_source(composition, tmp_path, monkeypatch):
    selection, peer, _, _, wrapper = composition
    modified = tmp_path / 'selection.py'
    modified.write_bytes(Path(selection.__file__).read_bytes() + b'\n# unaudited change\n')
    monkeypatch.setattr(selection, '__file__', str(modified))
    with pytest.raises(ValueError, match='re-audit composition'):
        peer._audited_recovery_base(wrapper)
