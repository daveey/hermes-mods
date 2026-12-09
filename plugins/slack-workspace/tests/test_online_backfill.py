"""Online migration is retired independently of live Slack store routing."""
import pytest

from test_backfill_snapshot import load, populated_source


@pytest.mark.parametrize('apply', [False, True])
def test_online_backfill_refuses_populated_source(populated_source, apply):
    migration = load('migrate_to_pg')
    with pytest.raises(RuntimeError, match='SQLite backfill is retired'):
        migration.online_backfill(populated_source, apply=apply, quiet_seconds=0)
    with pytest.raises(RuntimeError, match='SQLite backfill is retired'):
        migration.backfill(populated_source, apply=apply, online=True, quiet_seconds=0)


def test_missing_primary_is_not_live_sqlite_fallback(tmp_path, monkeypatch):
    home = tmp_path / '.hermes'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.delenv('HERMES_AURORA_PRIMARY', raising=False)
    bridge = load('pg_bridge')
    with pytest.raises(bridge.storage.OperationalError, match='Aurora primary is required'):
        bridge.open_connection(home)
    assert not (home / 'slack-workspace/observed.sqlite').exists()
