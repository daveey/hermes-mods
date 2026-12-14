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


@pytest.mark.parametrize("mode", ["missing-primary", "disabled-primary", "missing-token"])
def test_stale_files_never_authorize_sessions_boards_or_migration(tmp_path, mode):
    home = tmp_path / "home"
    home.mkdir()
    code = PROBE[:PROBE.index("bridge = load('pg_bridge')")] + STALE_FILES_PROBE
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT), str(home), mode],
                            env=dict(os.environ, HOME=str(tmp_path)), text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


STALE_FILES_PROBE = r"""
profile = home / 'profiles' / 'review'
files = [home / 'state.db', home / 'kanban.db', profile / 'state.db', home / 'inbox' / 'inbox.db']
for path in files:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'stale file must not be opened')
before = {path: path.stat() for path in files}
module_import = builtins.__import__
forbidden = []
def watch_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name.split('.')[0] in {'hermes_state', 'persistence', 'persistence_assembly'} or (
        name.startswith('hermes_cli') and ('kanban_db' in name or any('kanban_db' in x for x in fromlist or ()))
    ):
        forbidden.append(name)
        raise AssertionError('core opener imported: ' + name)
    return module_import(name, globals, locals, fromlist, level)
builtins.__import__ = watch_import
store = load('store')
plugin = load('__init__')
for inbox in (store.Inbox(), store.Inbox.for_home(profile)):
    assert not inbox._can_read_sessions()
    for attempt in (inbox._reader, inbox._sessions):
        try:
            attempt()
        except store.storage.OperationalError:
            pass
        else:
            raise AssertionError('inbox did not refuse unconfigured session storage')
assert plugin._poster_for('stale-session') == (None, None)
os.environ['HERMES_AURORA_KANBAN'] = '1' if mode == 'missing-token' else '0'
# In the disabled case the explicit Kanban override wins even when primary is enabled.
os.environ['HERMES_AURORA_PRIMARY'] = '1'
try:
    store.kanban_task_creator(title='test', body='test', assignee='default', board='ops')
except store.TaskError:
    pass
else:
    raise AssertionError('inbox did not refuse unconfigured Kanban')
migrate = load('migrate_to_pg')
for online in (False, True):
    try:
        migrate.backfill(home, apply=True, online=online)
    except RuntimeError as exc:
        assert 'migration is retired' in str(exc)
    else:
        raise AssertionError('retired migration accepted a stale file')
assert not forbidden and not calls, (forbidden, calls)
assert set(home.rglob('*.db*')) == set(files)
for path, original in before.items():
    observed = path.stat()
    assert (observed.st_ino, observed.st_mtime_ns, observed.st_atime_ns, observed.st_size) == (
        original.st_ino, original.st_mtime_ns, original.st_atime_ns, original.st_size)
"""


def test_configured_profile_uses_explicit_aurora_backend(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    code = PROBE[:PROBE.index("bridge = load('pg_bridge')")] + CONFIGURED_SESSIONS_PROBE
    result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT), str(home), "configured"],
                            env=dict(os.environ, HOME=str(tmp_path)), text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


CONFIGURED_SESSIONS_PROBE = r"""
from types import ModuleType, SimpleNamespace
profile = home / 'profiles' / 'review'
profile.mkdir(parents=True)
for here in (home, profile):
    (here / 'state.db').write_bytes(b'stale')
events = []
def module(name, **attrs):
    mod = ModuleType(name)
    vars(mod).update(attrs)
    sys.modules[name] = mod

class Backend:
    def __init__(self, *, read_only, transport):
        self.read_only = read_only
        assert transport.base_url == 'http://127.0.0.1:1' and transport.token == 'fixture-token'
    def open(self, scope):
        events.append(('open', scope, self.read_only))
        self.scope = scope
        def get(sid):
            assert sid == 'session'
            return SimpleNamespace(as_session_row=lambda: {
                'source': 'cron', 'title': self.scope.name, 'cwd': str(self.scope.profile_dir),
            })
        return SimpleNamespace(ready=lambda: events.append(('ready', scope)), sessions=SimpleNamespace(get=get))
    def close(self):
        events.append(('close', self.scope))

def scope_for(*, home):
    return SimpleNamespace(profile_dir=home, name=home.name if home == profile else 'default')

module('persistence.aurora', AuroraBackend=Backend, AuroraTransport=lambda client: client)
module('persistence_assembly', profile_scope=scope_for)
module('hermes_cli.control_plane', ControlPlaneClient=lambda url, token: SimpleNamespace(base_url=url, token=token))
# Any generic/default opener is forbidden, even if it would happen to choose Aurora on this host.
sys.modules['hermes_state'] = None
store = load('store')
inbox = store.Inbox.for_home(profile)
for read_only, open_sessions in ((True, inbox._reader), (False, inbox._sessions)):
    with_session = open_sessions()
    assert with_session.get_session('session')['title'] == 'review'
    with_session.close()
    assert events[-3:] == [('open', scope_for(home=profile), read_only),
                           ('ready', scope_for(home=profile)), ('close', scope_for(home=profile))]
# Display-only snapshots may skip the readiness preflight; every other reader keeps it.
quick = inbox._reader(preflight=False)
quick.close()
assert events[-2:] == [('open', scope_for(home=profile), True), ('close', scope_for(home=profile))]
plugin = load('__init__')
assert plugin._poster_for('session') == ('cron · default', str(home))
assert events[-3:] == [('open', scope_for(home=home), True),
                       ('ready', scope_for(home=home)), ('close', scope_for(home=home))]
assert not calls and len(list(home.rglob('*.db*'))) == 2
"""
