"""Bare cron processes must discover PRIMARY/URL in aurora-cp.env too."""
import importlib.util
from pathlib import Path
import sqlite3
import pytest

spec = importlib.util.spec_from_file_location('bare_env_bridge', Path(__file__).parents[1] / 'pg_bridge.py')
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


@pytest.mark.parametrize('export', ['', 'export '])
def test_primary_and_url_from_cp_file(tmp_path, monkeypatch, export):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES', 'HERMES_AURORA_USER_STEPS',
                'HERMES_AURORA_STORES_FORCE', 'HERMES_AURORA_CP_URL', 'HERMES_AURORA_CP_TOKEN',
                'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / 'aurora-cp.env').write_text(
        f'{export}HERMES_AURORA_PRIMARY=1\n{export}HERMES_AURORA_CP_URL=http://127.0.0.1:1\n'
        f'{export}HERMES_AURORA_CP_TOKEN=fixture-token\n')
    path = tmp_path / 'user-steps/actions.sqlite3'
    assert bridge.aurora_user_steps_config(path) == ('http://127.0.0.1:1', 'fixture-token')
    conn = bridge.open_user_steps_pg(path, timeout=0.1)
    assert conn is not None
    with pytest.raises(sqlite3.OperationalError):
        conn.execute('SELECT * FROM requests')
    assert not path.exists()


def test_disposable_path_does_not_read_root_file(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in ('HERMES_AURORA_USER_STEPS', 'HERMES_AURORA_STORES_FORCE'):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\n')
    assert bridge.aurora_user_steps_config(tmp_path / 'disposable.sqlite') is None
