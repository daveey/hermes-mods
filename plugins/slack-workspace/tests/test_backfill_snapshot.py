"""Historical backfill must not open either store, even with data present."""
from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(filename):
    spec = importlib.util.spec_from_file_location(filename, ROOT / f'{filename}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unexpected_io(*args, **kwargs):
    pytest.fail('retired backfill attempted I/O')


@pytest.fixture
def populated_source(tmp_path, monkeypatch):
    home = tmp_path / '.hermes'
    source = home / 'slack-workspace' / 'observed.sqlite'
    source.parent.mkdir(parents=True)
    with closing(sqlite3.connect(source)) as db, db:
        db.execute('CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)')
        db.execute("INSERT INTO kv VALUES ('fixture', 'payload')")
    before = source.read_bytes()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    monkeypatch.setattr(sqlite3, 'connect', unexpected_io)
    monkeypatch.setattr(urllib.request, 'urlopen', unexpected_io)
    yield home
    assert source.read_bytes() == before
    assert list(source.parent.iterdir()) == [source]


@pytest.mark.parametrize('apply', [False, True])
def test_snapshot_backfill_refuses_populated_source(populated_source, apply):
    with pytest.raises(RuntimeError, match='SQLite backfill is retired'):
        load('migrate_to_pg').backfill(populated_source, apply=apply)


@pytest.mark.parametrize('flags', [[], ['--apply'], ['--online'], ['--online', '--apply']])
def test_backfill_cli_refuses_populated_source(populated_source, flags, monkeypatch, capsys):
    monkeypatch.setattr('sys.argv', ['migrate_to_pg.py', '--home', str(populated_source), *flags])
    with pytest.raises(SystemExit) as exc:
        load('migrate_to_pg').main()
    assert exc.value.code == 1
    assert 'SQLite backfill is retired' in capsys.readouterr().err
