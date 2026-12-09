"""Fresh-process negative controls: importing runtime readers never imports an engine."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class RetirementTests(unittest.TestCase):
    def test_fresh_runtime_imports_and_legacy_openers_refuse_without_sqlite(self):
        script = r'''
import builtins
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

root = Path(sys.argv[1])
modules = [
    'plugins/account-usage/forecast.py',
    'plugins/account-usage/selection.py',
    'plugins/chrome-recycle-guard/chrome_recycle.py',
    'plugins/session-mentions/relay_files.py',
    'plugins/session-mentions/relay_human.py',
    'plugins/kanban_inventory.py',
    'plugins/sqlite_ro.py',
]
real_import = builtins.__import__
def engine_veto(name, *args, **kwargs):
    if name.split('.')[0] in {'sqlite3', '_sqlite3', 'aiosqlite', 'apsw', 'pysqlite3'}:
        raise AssertionError('runtime imported a retired engine: ' + name)
    return real_import(name, *args, **kwargs)
builtins.__import__ = engine_veto
with tempfile.TemporaryDirectory() as home:
    os.environ['HERMES_HOME'] = home
    for key in list(os.environ):
        if key.startswith('HERMES_AURORA_') or key in {'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN'}:
            os.environ.pop(key, None)
    loaded = {}
    for index, path in enumerate(modules):
        name = 'retirement_probe_' + str(index)
        spec = importlib.util.spec_from_file_location(name, root / path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        loaded[path] = module
    operations = [
        lambda: loaded['plugins/sqlite_ro.py'].ro_connect(Path(home) / 'state.db'),
        lambda: loaded['plugins/kanban_inventory.py'].board_db_files(Path(home) / 'boards'),
        lambda: loaded['plugins/account-usage/selection.py'].PendingStore(Path(home) / 'other.sqlite'),
    ]
    for operation in operations:
        try:
            operation()
        except RuntimeError:
            pass
        else:
            raise AssertionError('retired local access did not refuse')
    assert not any(name in sys.modules for name in ('sqlite3', '_sqlite3'))
    assert not list(Path(home).rglob('*.db'))
    assert not list(Path(home).rglob('*.sqlite'))
print(json.dumps({'imports': len(modules), 'refusals': len(operations)}))
'''
        result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(ROOT)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), {'imports': 7, 'refusals': 3})


    def test_optional_core_readers_admit_cp_before_open(self):
        script = r'''
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
root = Path(sys.argv[1])
with tempfile.TemporaryDirectory() as home:
    assembly = ModuleType('persistence_assembly')
    assembly.profile_scope = lambda **kw: SimpleNamespace(profile_dir=Path(home), name='default')
    assembly.store_location = lambda scope: Path(home) / 'state.db'
    def forbidden(*args, **kwargs):
        raise AssertionError('local persistence opener reached')
    assembly.open_persistence_reader = forbidden
    sys.modules['persistence_assembly'] = assembly
    loaded = []
    for index, path in enumerate(('plugins/user-terminal/__init__.py', 'plugins/user-terminal/completion.py')):
        name = 'optional_reader_probe_' + str(index)
        spec = importlib.util.spec_from_file_location(name, root / path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        loaded.append(module)
    try:
        loaded[0]._cp_persistence_reader(home)
    except RuntimeError:
        pass
    else:
        raise AssertionError('local reader was admitted')
    try:
        loaded[1].admit_producer({'identity': json.dumps(['user-terminal', 'job1', 'final']),
            'session_id': 'session1', 'text': 'done'}, home)
    except loaded[1].Blocked:
        pass
    else:
        raise AssertionError('local completion was admitted')
    assert not list(Path(home).iterdir())
'''
        result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(ROOT)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


    def test_terminal_file_targets_refuse_before_core_reader_opens(self):
        script = r'''
import builtins
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
root = Path(sys.argv[1])
real_import = builtins.__import__
board_imports = []
def veto(name, *args, **kwargs):
    if name.startswith('hermes_cli.kanban_db'):
        board_imports.append(name)
        raise AssertionError('retired board imported: ' + name)
    if name.split('.')[0] in {'sqlite3', '_sqlite3', 'aiosqlite', 'apsw'}:
        raise AssertionError('engine import: ' + name)
    return real_import(name, *args, **kwargs)
builtins.__import__ = veto
spec = importlib.util.spec_from_file_location('terminal_file_probe', root / 'plugins/user-terminal/__init__.py')
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)
siblings = {}
for filename in ('card_lifecycle.py', 'structural_enrollment.py'):
    sibling_spec = importlib.util.spec_from_file_location('probe_' + filename[:-3], root / 'plugins/user-terminal' / filename)
    sibling = importlib.util.module_from_spec(sibling_spec)
    sys.modules[sibling_spec.name] = sibling
    sibling_spec.loader.exec_module(sibling)
    siblings[filename] = sibling
assembly = ModuleType('persistence_assembly')
assembly.profile_scope = lambda **kw: SimpleNamespace(profile_dir=kw['home'], name='default')
assembly.store_location = lambda scope: None  # Aurora configured, but file target still selects SQLite in core
opens = []
def forbidden(*args, **kwargs):
    opens.append(args)
    raise AssertionError('core reader opened')
assembly.open_persistence_reader = forbidden
sys.modules[assembly.__name__] = assembly
with tempfile.TemporaryDirectory() as home:
    existing = Path(home) / 'sessions.bin'
    existing.write_bytes(b'unchanged')
    for target in (existing, Path(home) / 'state.db'):
        ut._home = lambda: target
        ut._session_env = lambda _: ''
        try:
            ut._cp_persistence_reader(target)
        except RuntimeError:
            pass
        else:
            raise AssertionError('file target admitted')
        assert 'canonical_source_unavailable' in ut.caller_surfaces('s1')
        assert ut._sender('s1')['title'] == ''
        owner = dict(profile_home=str(target), profile_name='default', store_id='store',
                     session_id='s1', task_id='t_one', run_id='run')
        for operation in (
                lambda: siblings['card_lifecycle.py'].capture(owner, target),
                lambda: siblings['card_lifecycle.py'].prepare(owner, target),
                lambda: siblings['structural_enrollment.py'].preflight(owner, target)):
            try:
                operation()
            except PermissionError:
                pass
            else:
                raise AssertionError('sibling reader admitted a file target')
        assert not opens
    assert existing.read_bytes() == b'unchanged'
    assert not (Path(home) / 'state.db').exists()
    os.environ.pop('HERMES_KANBAN_BOARD', None)
    os.environ.pop('HERMES_KANBAN_DB', None)
    for key in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_WORKER_TASK'):
        os.environ.pop(key, None)
    os.environ['HERMES_CONTROL_PLANE_CARD_ID'] = 't_cp_card'
    os.environ['HERMES_CONTROL_PLANE_RUN_ID'] = '00000000-0000-4000-8000-000000000001'
    assert ut.job_owner('s1')['task_id'] == 't_cp_card'
    ut.board_db_path('default')  # compatibility label, not an engine lookup
    assert not board_imports
'''
        result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(ROOT)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
