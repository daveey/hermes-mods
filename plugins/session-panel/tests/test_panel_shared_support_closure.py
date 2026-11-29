"""Shared inventory belongs to the immutable callback AND provider execution closure."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

import pytest

pytest.importorskip('hermes_cli.serve_producer_callbacks')
from test_panel_provider_manifest import _scratch_home, load_api

PLUGINS = Path(__file__).resolve().parents[2]


def copied_tree(tmp_path):
    plugins = tmp_path / 'plugins'
    for name in ('session-panel', 'chat-closeout', 'kanban-honest-done'):
        shutil.copytree(PLUGINS / name, plugins / name, ignore=shutil.ignore_patterns('__pycache__', 'tests'))
    shutil.copyfile(PLUGINS / 'kanban_inventory.py', plugins / 'kanban_inventory.py')
    return plugins


def run_probe(tmp_path, plugins, *, changed, late, consumer):
    probe = tmp_path / 'probe.py'
    probe.write_text(textwrap.dedent('''
        import importlib.util, runpy, sys
        from pathlib import Path
        from hermes_cli import kanban_session_activity as activity
        from hermes_cli import kanban_annotation_host as host
        from hermes_cli.serve_producer_callbacks import capture
        from hermes_cli.serve_producer_protocol import ProtocolError
        plugins = Path(sys.argv[1])
        changed, late = sys.argv[2] == 'True', sys.argv[3] == 'True'
        consumer = sys.argv[4]
        original_run_path = runpy.run_path
        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            return module
        if consumer != 'provider-empty':
            for name, file, entry in (('kanban-honest-done', 'core.py', 'register_with'),
                                     ('chat-closeout', '__init__.py', 'register_waiting_with')):
                mod = load('_parent_' + name.replace('-', '_'), plugins / name / file)
                getattr(mod, entry)(activity)
        dashboard = plugins / 'session-panel/dashboard'
        boot = load('_support_bootstrap', dashboard / 'callback_bootstrap.py')
        registry = capture()
        manifest = {'callback_registry': registry, 'callback_bootstrap': boot.capture_support(registry)}
        inventory = plugins / 'kanban_inventory.py'
        marker = plugins / 'unverified-executed'
        replacement = inventory.read_bytes() + ('\\nfrom pathlib import Path\\nPath(' + repr(str(marker)) + ').write_text("BAD")\\n').encode()
        if changed and not late:
            inventory.write_bytes(replacement)
        if late:
            original = boot._read
            replaced = []
            def replace_after_read(path):
                source = original(path)
                if path == inventory:
                    inventory.write_bytes(replacement)
                    replaced.append(path)
                return source
            boot._read = replace_after_read
        try:
            if consumer.startswith('provider'):
                api = boot.load_provider_api(dashboard / 'plugin_api.py', manifest)
                assert callable(api._board_db_files)
                assert api._board_db_files.__code__.co_filename == str(inventory)
            else:
                boot.bootstrap(manifest)
                assert set(activity._done_checks) == {'kanban-honest-done'}
                assert set(activity._waiting_sources) == {'chat-closeout'}
                for name in ('_panel_safe_kanban_honest_done.core', '_panel_safe_chat_closeout'):
                    assert sys.modules[name]._board_db_files.__code__.co_filename == str(inventory)
        except ProtocolError:
            assert changed and not late
        else:
            assert not changed or late, 'changed shared support was accepted'
            # The captured view remains frozen even if a module defers another call.
            inventory.write_bytes(replacement)
            consumers = [api] if consumer.startswith('provider') else [
                sys.modules['_panel_safe_kanban_honest_done.core'], sys.modules['_panel_safe_chat_closeout']]
            for module in consumers:
                assert callable(module._inventory_run_path(str(inventory))['board_db_files'])
        if late:
            assert replaced, 'post-authentication mutation was not exercised'
        assert runpy.run_path is original_run_path, 'bootstrap changed process-wide runpy'
        assert not marker.exists(), 'unauthenticated replacement executed'
        print('shared support closure OK')
    '''))
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p), HERMES_HOME=str(tmp_path))
    return subprocess.run([sys.executable, str(probe), str(plugins), str(changed), str(late), consumer],
                          env=env, capture_output=True, text=True, timeout=45)


@pytest.mark.parametrize('consumer', ['callbacks', 'provider', 'provider-empty'])
@pytest.mark.parametrize('changed,late', [(False, False), (True, False), (True, True)],
                         ids=['unchanged', 'changed-before-bootstrap', 'changed-after-authentication'])
def test_shared_inventory_frozen_closure(tmp_path, consumer, changed, late):
    result = run_probe(tmp_path, copied_tree(tmp_path), changed=changed, late=late, consumer=consumer)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'shared support closure OK' in result.stdout


def test_provider_manifest_captures_shared_inventory_with_no_callbacks(tmp_path, monkeypatch):
    _scratch_home(tmp_path, monkeypatch)
    from hermes_cli import kanban_session_activity as activity
    from hermes_cli import kanban_annotation_host as host
    for registry in (activity._done_checks, activity._waiting_sources, host._declared,
                     host._event_sources, host._done_event_sources):
        registry.clear()
    manifest = load_api()._panel_provider_spec()['manifest']
    shared = manifest['callback_bootstrap']['__shared__']
    inventory = PLUGINS / 'kanban_inventory.py'
    assert shared == {'path': str(inventory), 'sha256': hashlib.sha256(inventory.read_bytes()).hexdigest()}
