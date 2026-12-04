"""Live B5 paths cannot reopen SQLite after the Aurora cutover."""
import sqlite3

import pytest

from throughput_under_test import sqlite_cp
from throughput_under_test.store import _aurora_throughput_config


@pytest.mark.parametrize('relative,feature', [
    ('cache/throughput/value.sqlite', 'HERMES_AURORA_VALUE'),
    ('account_usage_selection.sqlite3', 'HERMES_AURORA_ACCOUNT_USAGE'),
    ('llm_pacing_history.sqlite', 'HERMES_AURORA_ACCOUNT_USAGE'),
])
@pytest.mark.parametrize('enabled', ['0', 'unset'])
def test_live_auxiliary_never_selects_sqlite(tmp_path, monkeypatch, relative, feature, enabled):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in (feature, 'HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES'):
        monkeypatch.delenv(key, raising=False)
    if enabled == '0':
        monkeypatch.setenv(feature, enabled)
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    # Either a CP configuration or a fail-closed exception is acceptable;
    # None would tell the caller to use its legacy SQLite implementation.
    try:
        cfg = sqlite_cp.config(tmp_path / relative, relative, feature)
    except sqlite3.OperationalError:
        return
    assert cfg is not None


def test_live_value_cannot_open_sqlite_with_legacy_flags_disabled(tmp_path, monkeypatch):
    from throughput_under_test.value_store import ValueStore
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_VALUE', '0')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    def forbidden(*args, **kwargs):
        pytest.fail('live path reached sqlite3.connect')
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    path = tmp_path / 'cache/throughput/value.sqlite'
    with pytest.raises(sqlite3.OperationalError):
        ValueStore(path)
    assert not path.exists()


def test_series_profile_namespace_when_profile_home_is_selected(tmp_path, monkeypatch):
    home = tmp_path / 'profiles' / 'example'
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    monkeypatch.delenv('HERMES_AURORA_STORE_NAMESPACE', raising=False)
    assert _aurora_throughput_config(home / 'cache/throughput/series.sqlite') == (
        'http://127.0.0.1:1', 'fixture', 'profile:example')


@pytest.mark.parametrize('enabled', ['0', 'unset'])
def test_live_series_never_selects_sqlite(tmp_path, monkeypatch, enabled):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in ('HERMES_AURORA_THROUGHPUT', 'HERMES_AURORA_PRIMARY',
                'HERMES_AURORA_STORES', 'HERMES_AURORA_KANBAN', 'HERMES_AURORA_STORES_FORCE'):
        monkeypatch.delenv(key, raising=False)
    if enabled == '0':
        monkeypatch.setenv('HERMES_AURORA_THROUGHPUT', enabled)
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    try:
        cfg = _aurora_throughput_config(tmp_path / 'cache/throughput/series.sqlite')
    except sqlite3.OperationalError:
        return
    assert cfg is not None
