"""Fleet cap resolution must not import a retired core board engine."""
import os
from pathlib import Path
import subprocess
import sys


def test_fresh_process_configured_cap_never_imports_board_or_sqlite(tmp_path):
    script = r'''
import builtins
import importlib.util
import os
from pathlib import Path
import sys
root, home = map(Path, sys.argv[1:])
os.environ['HERMES_KANBAN_HOME'] = str(home)
(home / 'config.yaml').write_text('kanban:\n  max_in_progress: 10\n')
real = builtins.__import__
def veto(name, *args, **kwargs):
    if name.split('.')[0] in {'sqlite3', '_sqlite3', 'aiosqlite', 'apsw'} or name.startswith('hermes_cli.kanban_db'):
        raise AssertionError('retired engine import: ' + name)
    return real(name, *args, **kwargs)
builtins.__import__ = veto
spec = importlib.util.spec_from_file_location('fleet_cap_probe', root / 'dashboard/plugin_api.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
assert module._local_cap() == 10
(home / 'config.yaml').write_text('kanban:\n  max_in_progress: 3\n')
assert module._local_cap() == 3
for operation in (lambda: module._waiting_cards(None, home),
                  lambda: module._classify_queue(None, home),
                  module._queue_context, module._synced_boards):
    try:
        operation()
    except RuntimeError as exc:
        assert 'retired' in str(exc)
    else:
        raise AssertionError('local board helper admitted')
# No feature flag / missing CP config must fail before importing core replicas.
module._aurora_cp_gateway_section = lambda *args: None
try:
    module._gateway_section()
except RuntimeError as exc:
    assert 'retired' in str(exc)
else:
    raise AssertionError('CP-less fleet admitted')
assert not any(n in sys.modules for n in ('sqlite3', '_sqlite3', 'hermes_cli.kanban_db'))
'''
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, '-B', '-c', script,
                             str(Path(__file__).resolve().parents[1]), str(tmp_path)],
                            env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
