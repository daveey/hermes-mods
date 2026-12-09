"""Runtime packaging tests: no live config, credentials, or service changes."""
import builtins
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.usefixtures("runners_cp")
from plugins.runners.scripts import install_service as installer
from plugins.runners.scripts import run_collector as collector


def test_runtime_interpreter_discovery():
    runner = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps([sys.executable, '-I', '-c', 'trusted launcher']), ''))
    assert installer.runtime_python('/example/hermes', runner=runner) == sys.executable
    assert runner.call_args.args[0] == ['/example/hermes', '--print-runtime-command']
    assert runner.call_args.kwargs['timeout'] == 30


@pytest.mark.parametrize('output', ['{}', '[]', '["relative"]', '[1]', 'not json'])
def test_runtime_discovery_fails_closed(output):
    runner = Mock(return_value=subprocess.CompletedProcess([], 0, output, ''))
    with pytest.raises(ValueError, match='invalid_hermes_runtime'):
        installer.runtime_python('/example/hermes', runner=runner)


def test_core_dependency_error_is_safe(tmp_path, monkeypatch):
    for name in ('hermes_state.py', 'tui_gateway/session_start_requests.py', 'hermes_cli/profiles.py'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    original = builtins.__import__
    def missing(name, *args, **kwargs):
        if name == 'tui_gateway':
            raise ModuleNotFoundError('SECRET arbitrary error', name='ruamel')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', missing)
    with pytest.raises(RuntimeError) as caught:
        collector.configure_core(tmp_path)
    assert str(caught.value) == 'repair_core_unavailable:ModuleNotFoundError:ruamel'


def test_runtime_installer_uses_isolation_and_bootstrap(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(installer, 'install', lambda platform, command: calls.append(command))
    monkeypatch.setattr(installer, 'runtime_python', lambda launcher: sys.executable)
    installer.main(['--install', '--hermes-launcher', '/example/hermes', '--core-root', str(tmp_path),
        '--config', str(tmp_path / 'config'), '--runtime', str(tmp_path / 'runtime'),
        '--state-dir', str(tmp_path / 'state'), '--owner-gateway-id', 'example',
        '--owner-profile', 'default', '--owner-epoch', '1'])
    assert calls[0][:2] == [sys.executable, '-I']
    assert Path(calls[0][2]).name == 'runtime_collector.py'
    assert calls[0][-2:] == ['--core-root', str(tmp_path)]


def test_runtime_bootstrap_without_core_fails_before_collection(tmp_path):
    script = Path(collector.__file__).with_name('runtime_collector.py')
    result = subprocess.run([sys.executable, '-I', str(script), '--core-root', str(tmp_path), '--check-core'], capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stderr.strip() == 'repair_core_unavailable'
    assert not list(tmp_path.iterdir())


def test_production_launcher_collects_without_optional_repair_module(tmp_path, runners_cp):
    runners_cp.http(tmp_path / "state/state.sqlite")
    from plugins.runners.tests.test_supervisor import files, GATEWAY
    from plugins.runners.service import Service
    cfg, config, private = files(tmp_path)
    cfg['features']['repair_sessions'] = True
    config.write_text(json.dumps(cfg))
    root = tmp_path / 'core'
    sources = {
        'pm/__init__.py': '',
        'pm/environments.py': 'def activate_dependencies(root): pass\n',
        'hermes_state.py': 'class SessionDB:\n def __init__(self, **kw): raise AssertionError("no session store needed")\n',
        'hermes_cli/__init__.py': '',
        'hermes_cli/profiles.py': 'def get_profile_dir(profile): raise AssertionError("no profile lookup needed")\n',
        'gateway/__init__.py': '',
        'gateway/hosted_rooms.py': 'def local_authority_gateway_id(): return "example-authority"\n',
    }
    for name, source in sources.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    script = Path(collector.__file__).with_name('runtime_collector.py')
    # The real isolated launcher, supervisor and repair domain; no provider scopes.
    # Startup delay is the production restart-pacing guard, not bypassed by this test.
    result = subprocess.run([sys.executable, '-I', str(script), '--core-root', str(root),
        '--config', str(config), '--runtime', str(private), '--state-dir', str(tmp_path / 'state'),
        '--owner-gateway-id', GATEWAY, '--owner-profile', 'example', '--owner-epoch', '1', '--once'],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert Service(tmp_path / 'state/state.sqlite', cfg).inventory()['meta']['observed_at'] is not None
    check = subprocess.run([sys.executable, '-I', str(script), '--core-root', str(root), '--check-core'],
                           capture_output=True, text=True)
    assert check.returncode == 1
    assert check.stderr.strip() == 'repair_core_unavailable'


@pytest.mark.parametrize('exception', ['RuntimeError', 'SystemExit'])
def test_activation_failure_never_leaks_output_or_runs_full_bootstrap(tmp_path, exception):
    (tmp_path / 'pm').mkdir()
    (tmp_path / 'pm/__init__.py').touch()
    (tmp_path / 'pm/environments.py').write_text(
        "import sys\ndef activate_dependencies(root):\n"
        "    print('SECRET', file=sys.stderr)\n    print('SECRET')\n"
        f"    raise {exception}('SECRET')\n")
    (tmp_path / 'hermes_bootstrap.py').write_text("raise AssertionError('full bootstrap must not run')")
    script = Path(collector.__file__).with_name('runtime_collector.py')
    result = subprocess.run([sys.executable, '-I', str(script), '--core-root', str(tmp_path), '--check-core'], capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stderr.strip() == 'repair_core_unavailable'
    assert result.stdout == ''


def test_main_logs_unexpected_crash_with_type_sanitized_message_and_traceback(tmp_path, monkeypatch, capsys, caplog):
    def boom(*args, **kwargs):
        raise ValueError('boom Bearer topsecret123 token=secret456 https://user:pw@example.com/api')

    monkeypatch.setattr(collector, 'run', boom)
    rc = collector.main([
        '--config', str(tmp_path / 'cfg.yaml'),
        '--runtime', str(tmp_path / 'rt.json'),
        '--state-dir', str(tmp_path / 'state'),
        '--owner-gateway-id', 'gw',
        '--owner-profile', 'default',
        '--owner-epoch', '1',
    ])
    assert rc == 1
    err = capsys.readouterr().err
    assert 'collector_failed:ValueError:' in err
    assert 'Traceback (most recent call last):' in err
    assert 'in boom' in err
    assert 'topsecret123' not in err
    assert 'secret456' not in err
    assert 'user:pw' not in err
    assert '[REDACTED]' in err
    assert 'collector_failed (ValueError):' in caplog.text
