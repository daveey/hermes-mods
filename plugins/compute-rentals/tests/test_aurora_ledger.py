"""All CP targets are a dead local port, never a live Aurora endpoint."""
from pathlib import Path
import sqlite3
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
    with pytest.raises(sqlite3.OperationalError):
        load('ownership').OwnershipStore(path)
    assert not path.exists()


def test_primary_from_aurora_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    (tmp_path / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\n')
    path = tmp_path / 'compute-rentals/registry.db'
    with pytest.raises(sqlite3.OperationalError):
        load('ownership').OwnershipStore(path)
    assert not path.exists()


def test_unrelated_explicit_path_stays_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    store = load('ownership').OwnershipStore(tmp_path / 'fixture.db')
    assert store.path.exists()


def test_primary_without_token_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    for key in ('HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(sqlite3.OperationalError):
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
    with pytest.raises(sqlite3.OperationalError, match='SQLite fallback refused'):
        load('pg_bridge').open_ledger_pg(path, schema)
    assert not path.exists()
