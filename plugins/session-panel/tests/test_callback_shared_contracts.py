"""Independent shared-support admission and private runpy compatibility contracts."""
import builtins
import importlib.util
from pathlib import Path
import sys

import pytest

pytest.importorskip('hermes_cli.serve_producer_callbacks')
from hermes_cli.serve_producer_protocol import ProtocolError


@pytest.fixture
def boot():
    path = Path(__file__).resolve().parents[1] / 'dashboard' / 'callback_bootstrap.py'
    spec = importlib.util.spec_from_file_location('_shared_contract_boot', path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def support(boot, tmp_path, monkeypatch):
    path = tmp_path / 'kanban_inventory.py'
    path.write_text('value = 1\n')
    monkeypatch.setattr(boot, '_shared_path', lambda: path)
    manifest = {'callback_registry': {'done': {}, 'waiting': {}},
                'callback_bootstrap': boot.capture_support({'done': {}, 'waiting': {}})}
    return path, manifest


@pytest.mark.parametrize('case', ['subclass', 'extra', 'foreign-path'])
def test_shared_descriptor_requires_exact_shape_and_identity(boot, support, case):
    path, manifest = support
    shared = manifest['callback_bootstrap']['__shared__']
    if case == 'subclass':
        shared = type('Map', (dict,), {})(shared)
        manifest['callback_bootstrap']['__shared__'] = shared
    elif case == 'extra':
        shared['extra'] = True
    else:
        shared['path'] = str(path.with_name('foreign.py'))
    with pytest.raises(ProtocolError, match='shared support closure'):
        boot._authenticated(manifest)


def test_shared_symlink_escape_rejected_even_with_matching_bytes(boot, support, tmp_path):
    path, manifest = support
    other = tmp_path / 'foreign'
    other.mkdir()
    target = other / path.name
    target.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(target)
    with pytest.raises(ProtocolError, match='escapes root'):
        boot._authenticated(manifest)


def test_provider_api_loader_rejects_other_authenticated_entry(boot, tmp_path, monkeypatch):
    monkeypatch.setattr(boot, '_authenticated', lambda manifest: ({}, None))
    monkeypatch.setattr(boot, '_read', lambda path: b'')
    before = sys.modules.get('_session_panel_producer_api_v1')
    with pytest.raises(ProtocolError, match='provider API path'):
        boot.load_provider_api(tmp_path / 'foreign.py', {})
    assert sys.modules.get('_session_panel_producer_api_v1') is before


@pytest.mark.parametrize('case', ['undeclared', 'foreign-path'])
def test_private_runpy_refuses_undeclared_execution(boot, tmp_path, case):
    path = tmp_path / 'shared.py'
    shared = None if case == 'undeclared' else (path, b'value = 1\n')
    proxy = boot._support_builtins(shared)['__import__']('runpy')
    argument = path if case == 'undeclared' else path.with_name('foreign.py')
    with pytest.raises(ProtocolError, match='undeclared shared support execution'):
        proxy.run_path(argument)


@pytest.mark.parametrize('name', [None, '', 'explicit.name'])
def test_private_runpy_preserves_initial_globals_and_run_name(boot, tmp_path, name):
    path = tmp_path / 'shared.py'
    initial = {'seed': 7, '__name__': 'must-be-replaced'}
    proxy = boot._support_builtins((path, b'value = seed + 1\n'))['__import__']('runpy')
    result = proxy.run_path(path, init_globals=initial, run_name=name)
    assert result['value'] == 8
    assert result['__name__'] == (name or '<run_path>')
    assert initial == {'seed': 7, '__name__': 'must-be-replaced'}


def test_relative_runpy_import_is_not_redirected(boot, tmp_path, monkeypatch):
    original = builtins.__import__
    sentinel = object()
    calls = []
    def ordinary(name, globals=None, locals=None, fromlist=(), level=0):
        if name == 'runpy' and level == 1:
            calls.append((name, level))
            return sentinel
        return original(name, globals, locals, fromlist, level)
    with monkeypatch.context() as scoped:
        scoped.setattr(builtins, '__import__', ordinary)
        private = boot._support_builtins((tmp_path / 'shared.py', b''))
    assert private['__import__']('runpy', {'__package__': 'pkg'}, None, (), 1) is sentinel
    assert calls == [('runpy', 1)]
