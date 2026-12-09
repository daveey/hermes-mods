"""Aurora-only contracts run without the legacy pytest SQLite adapters."""
import ast
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_production_has_no_sqlite_driver_or_reader():
    for path in ROOT.rglob('*.py'):
        if 'tests' in path.relative_to(ROOT).parts or path.name.startswith(('test_', 'tests_')) or path.name == 'conftest.py':
            continue
        source = path.read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(a.name.split('.')[0] in {'sqlite3', '_sqlite3'} for a in node.names), path
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or '').split('.')[0] not in {'sqlite3', '_sqlite3'}, path
        assert 'sqlite_ro.py' not in source, path
        assert 'storage.connect(' not in source, path


@pytest.mark.parametrize('mode', ['missing-primary', 'disabled-primary', 'missing-token', 'noncanonical', 'outage', 'profile'])
def test_no_driver_import_and_fail_closed_in_fresh_process(tmp_path, mode):
    home = tmp_path / 'home'
    home.mkdir()
    env = dict(os.environ, HOME=str(tmp_path), PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-I', '-B', '-c', PROBE, str(ROOT), str(home), mode],
                            env=env, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"sqlite_imported": false' in result.stdout


PROBE = r"""import builtins, importlib.util, json, os, sys, urllib.request, urllib.error
from pathlib import Path
root, home, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
real_import = builtins.__import__
def no_sqlite(name, *args, **kwargs):
    if name.split('.')[0] in {'sqlite3', '_sqlite3'}:
        raise AssertionError('production imported SQLite: ' + name)
    return real_import(name, *args, **kwargs)
builtins.__import__ = no_sqlite
sys.path.insert(0, str(root))
for key in list(os.environ):
    if key.startswith(('HERMES_AURORA', 'HERMES_CP_', 'HERMES_CONTROL_PLANE')):
        os.environ.pop(key)
os.environ.update(HERMES_HOME=str(home), HERMES_TEST_ISOLATION='1',
                  HERMES_AURORA_CP_URL='http://127.0.0.1:1',
                  HERMES_AURORA_CP_TOKEN='fixture-token', HERMES_AURORA_PRIMARY='1',
                  HERMES_MERGE_QUEUES_AURORA_HOME=str(home))
if mode == 'missing-primary':
    os.environ.pop('HERMES_AURORA_PRIMARY')
elif mode == 'disabled-primary':
    os.environ['HERMES_AURORA_PRIMARY'] = '0'
elif mode == 'missing-token':
    os.environ.pop('HERMES_AURORA_CP_TOKEN')
target = home.parent / 'unrelated' if mode == 'noncanonical' else home
if mode == 'profile':
    target = home / 'profiles' / 'example'
    os.environ['HERMES_HOME'] = str(target)
    # The merge-queues singleton requires explicit admission by its active home.
    os.environ['HERMES_MERGE_QUEUES_AURORA_HOME'] = str(target)
calls = []
def offline(req, **kwargs):
    calls.append(req.full_url)
    raise urllib.error.URLError('fixture offline')
urllib.request.urlopen = offline
def load(name):
    spec = importlib.util.spec_from_file_location('_probe_' + name, root / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module
bridge = load('pg_bridge')
plugin = root.name
if plugin == 'compute-rentals':
    store = load('ownership')
    load('autolink')
    operation = lambda: store.OwnershipStore(target / 'compute-rentals/registry.db')
elif plugin == 'slack-workspace':
    store = load('core')
    load('migrate_to_pg')
    def operation():
        instance = store.Store(target / 'slack-workspace')
        instance._conn().execute('SELECT 1')
elif plugin == 'inbox':
    store = load('store')
    load('routing')
    load('migrate_to_pg')
    operation = lambda: store.Inbox(home=target)._side().execute('SELECT 1')
else:
    store = load('store')
    load('migrate_history')
    operation = lambda: store.Store(target / 'merge-queues/history.sqlite')
try:
    operation()
except bridge.storage.OperationalError:
    pass
else:
    raise AssertionError('operation did not fail closed')
assert len(calls) == (1 if mode in {'outage', 'profile'} else 0), calls
assert not any(name in sys.modules for name in ('sqlite3', '_sqlite3'))
assert not list(home.rglob('*.db')) and not list(home.rglob('*.sqlite'))
assert not list(home.parent.joinpath('unrelated').rglob('*.db'))
print(json.dumps({'mode': mode, 'network_attempts': len(calls), 'sqlite_imported': False}))
"""

def test_transport_rows_and_errors_without_sqlite(tmp_path):
    home = tmp_path / 'transport-home'
    home.mkdir()
    result = subprocess.run([sys.executable, '-I', '-B', '-c', TRANSPORT_PROBE, str(ROOT), str(home), 'outage'],
                            env=dict(os.environ, HOME=str(tmp_path)), text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


TRANSPORT_PROBE = PROBE[:PROBE.index('try:\n    operation()')] + r"""import io
from unittest.mock import patch
if plugin == 'merge-queues':
    conn = bridge.CPConnection('http://127.0.0.1:1', 'fixture-token')
else:
    cls = bridge.CPPostgresConnection if plugin == 'compute-rentals' else bridge._base.CPPostgresConnection
    conn = cls('http://127.0.0.1:1', 'fixture-token')
    conn.row_factory = bridge.storage.Row
payload = {'results': [{'columns': ['id', 'value'], 'rows': [['row-1', 7]], 'rowcount': 1}]}
class Response(io.BytesIO):
    pass
with patch.object(urllib.request, 'urlopen', lambda *a, **kw: Response(json.dumps(payload).encode())):
    row = conn.execute('SELECT id, value FROM fixture').fetchone()
    assert tuple(row) == ('row-1', 7)
    if plugin != 'merge-queues':
        assert dict(row) == {'id': 'row-1', 'value': 7}
for status, error in [(409, bridge.storage.IntegrityError), (503, bridge.storage.OperationalError)]:
    def http_error(req, **kwargs):
        raise urllib.error.HTTPError(req.full_url, status, 'fixture', {}, io.BytesIO(b'{"detail":"fixture error"}'))
    with patch.object(urllib.request, 'urlopen', http_error):
        try:
            conn.execute('SELECT 1')
        except error:
            pass
        else:
            raise AssertionError('wrong transport error class')
assert not any(name in sys.modules for name in ('sqlite3', '_sqlite3'))
"""


@pytest.mark.parametrize("factory", ["_sessions", "_reader"])
def test_named_profile_inbox_refuses_local_session_store(tmp_path, monkeypatch, factory):
    import importlib.util

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0")
    monkeypatch.setenv("HERMES_AURORA_SESSIONS", "0")
    home = tmp_path / "profiles" / "work"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text("persistence:\n  provider: sqlite\n")
    spec = importlib.util.spec_from_file_location("slack_inbox_optout", ROOT / "__init__.py")
    plugin = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, plugin)
    spec.loader.exec_module(plugin)
    with pytest.raises(RuntimeError, match="Aurora primary is required"):
        getattr(plugin._inbox_for(home), factory)()
    assert not list(home.glob("state.db*"))
