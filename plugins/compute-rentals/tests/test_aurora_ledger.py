"""All CP targets are a dead local port, never a live Aurora endpoint."""
from pathlib import Path
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).resolve().parents[1] / "storage_errors.py"
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]

import pytest
from test_ownership import load


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'offline-fixture')
    monkeypatch.delenv('HERMES_AURORA_STORES_FORCE', raising=False)
    monkeypatch.delenv('HERMES_AURORA_COMPUTE_RENTALS', raising=False)


def test_primary_refuses_sqlite_on_cp_outage(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    path = tmp_path / 'compute-rentals/registry.db'
    with pytest.raises(storage.OperationalError):
        load('ownership').OwnershipStore(path)
    assert not path.exists()


def test_primary_from_aurora_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    (tmp_path / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\n')
    path = tmp_path / 'compute-rentals/registry.db'
    with pytest.raises(storage.OperationalError):
        load('ownership').OwnershipStore(path)
    assert not path.exists()


def test_unrelated_explicit_path_stays_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    with pytest.raises(storage.OperationalError, match='canonical ledger path'):
        load('ownership').OwnershipStore(tmp_path / 'fixture.db')
    assert not (tmp_path / 'fixture.db').exists()


def test_primary_without_token_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    for key in ('HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(storage.OperationalError):
        load('ownership').OwnershipStore(tmp_path / 'compute-rentals/registry.db')
    assert not (tmp_path / 'compute-rentals/registry.db').exists()


@pytest.mark.parametrize('primary', [None, '0', 'false'])
@pytest.mark.parametrize('schema,relative', [
    ('compute_rentals', 'compute-rentals/registry.db'),
    ('worker_scaler', 'state/worker-scaler.db'),
])
def test_live_path_without_primary_never_recreates_sqlite(tmp_path, monkeypatch, primary, schema, relative):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_AURORA_STORES', raising=False)
    if primary is None:
        monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    else:
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', primary)
    path = tmp_path / relative
    with pytest.raises(storage.OperationalError, match='SQLite fallback refused'):
        load('pg_bridge').open_ledger_pg(path, schema)
    assert not path.exists()


@pytest.mark.parametrize('schema,relative', [
    ('compute_rentals', 'compute-rentals/registry.db'),
    ('worker_scaler', 'state/worker-scaler.db'),
])
def test_shared_config_precedence_and_stores_alternative(tmp_path, monkeypatch, schema, relative):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN',
                'HERMES_CONTROL_PLANE_TOKEN', 'HERMES_CONTROL_PLANE_URL'):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / '.env').write_text('HERMES_AURORA_PRIMARY=0\nHERMES_AURORA_CP_TOKEN=dot-token\n')
    (tmp_path / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_TOKEN=cp-token\n')
    bridge = load('pg_bridge')
    path = tmp_path / relative
    assert bridge.ledger_config(path, schema) == ('http://127.0.0.1:1', 'cp-token')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    with pytest.raises(storage.OperationalError, match='SQLite fallback refused'):
        bridge.ledger_config(path, schema)
    monkeypatch.setenv('HERMES_AURORA_STORES', '1')
    assert bridge.ledger_config(path, schema) == ('http://127.0.0.1:1', 'cp-token')
    assert not path.exists()


def test_cp_transport_checks_shared_pytest_guard_before_io(monkeypatch):
    bridge = load('pg_bridge')
    monkeypatch.setitem(bridge._SHARED, 'is_real_urlopen', lambda fn: True)
    monkeypatch.setenv('HERMES_TEST_ISOLATION', '1')
    monkeypatch.delenv('HERMES_AURORA_ALLOW_IN_PYTEST', raising=False)
    calls = []
    def forbidden_io(*args, **kwargs):
        calls.append(args)
        raise AssertionError('guard must refuse before I/O')
    monkeypatch.setattr(bridge.urllib.request, 'urlopen', forbidden_io)
    client = bridge.CPPostgresConnection('http://example.invalid:8780', 'offline-fixture')
    with pytest.raises(storage.OperationalError, match='Refusing live Aurora'):
        client.execute('SELECT 1')
    assert not calls


@pytest.mark.parametrize('schema,relative', [
    ('compute_rentals', 'compute-rentals/registry.db'),
    ('worker_scaler', 'state/worker-scaler.db'),
])
def test_shared_url_alias_for_both_ledger_schemas(tmp_path, monkeypatch, schema, relative):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.delenv('HERMES_AURORA_CP_URL')
    monkeypatch.setenv('HERMES_CONTROL_PLANE_URL', 'http://127.0.0.1:1/')
    assert load('pg_bridge').ledger_config(tmp_path / relative, schema) == (
        'http://127.0.0.1:1', 'offline-fixture')


def test_shared_config_never_reads_protected_default_home_files_under_pytest(tmp_path, monkeypatch):
    home = tmp_path / '.hermes'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_TEST_ISOLATION', '1')
    monkeypatch.delenv('HERMES_AURORA_ALLOW_IN_PYTEST', raising=False)
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    monkeypatch.delenv('HERMES_AURORA_STORES', raising=False)
    (home / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\n')
    with pytest.raises(storage.OperationalError, match='SQLite fallback refused'):
        load('pg_bridge').ledger_config(home / 'compute-rentals/registry.db', 'compute_rentals')


@pytest.mark.parametrize('schema,relative', [
    ('compute_rentals', 'compute-rentals/registry.db'),
    ('worker_scaler', 'state/worker-scaler.db'),
])
@pytest.mark.parametrize('active_profile', [False, True])
def test_named_profile_uses_root_config_without_sqlite(tmp_path, monkeypatch, schema, relative, active_profile):
    root = tmp_path / 'isolated-root'
    root.mkdir()
    profile = root / 'profiles/example'
    monkeypatch.setenv('HERMES_HOME', str(profile if active_profile else root))
    for key in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES', 'HERMES_AURORA_CP_TOKEN',
                'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    (root / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_TOKEN=root-token\n')
    path = profile / relative
    bridge = load('pg_bridge')
    assert bridge.ledger_config(path, schema) == ('http://127.0.0.1:1', 'root-token')
    def forbidden_sqlite(*args, **kwargs):
        pytest.fail('named live profile must never open SQLite')
    monkeypatch.setattr(sqlite3, 'connect', forbidden_sqlite)
    connection = bridge.open_ledger_pg(path, schema)
    assert connection is not None
    with pytest.raises(storage.OperationalError):
        connection.execute('SELECT 1')
    assert not path.exists()
    assert not profile.exists()


@pytest.mark.parametrize('primary', [None, '0'])
def test_named_profile_missing_primary_refuses_instead_of_sqlite(tmp_path, monkeypatch, primary):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_AURORA_STORES', raising=False)
    if primary is None:
        monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    else:
        monkeypatch.setenv('HERMES_AURORA_PRIMARY', primary)
    path = tmp_path / 'profiles/example/compute-rentals/registry.db'
    with pytest.raises(storage.OperationalError, match='SQLite fallback refused'):
        load('ownership').OwnershipStore(path)
    assert not path.exists()
