from contextlib import closing
import sqlite3
import urllib.request

import pytest
from merge_queues_under_test import migrate_history
from merge_queues_under_test.store import SCHEMA


def unexpected_io(*args, **kwargs):
    pytest.fail('retired migration attempted I/O')


@pytest.fixture
def populated_source(tmp_path, monkeypatch):
    home = tmp_path / '.hermes'
    path = home / 'merge-queues' / 'history.sqlite'
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO meta VALUES ('fixture', 'payload')")
    before = path.read_bytes()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_MERGE_QUEUES_AURORA_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture-token')
    monkeypatch.setattr(sqlite3, 'connect', unexpected_io)
    monkeypatch.setattr(urllib.request, 'urlopen', unexpected_io)
    yield path
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize('flags', [[], ['--commit'], ['--verify']])
def test_history_cli_refuses_populated_source(populated_source, flags, monkeypatch, capsys):
    monkeypatch.setattr('sys.argv', ['migrate_history.py', '--sqlite', str(populated_source), *flags])
    with pytest.raises(SystemExit) as exc:
        migrate_history.main()
    assert exc.value.code == 1
    assert 'SQLite backfill is retired' in capsys.readouterr().err


@pytest.mark.parametrize('mode', [{}, {'commit': True}, {'verify': True}])
def test_transfer_refuses_without_touching_connections(populated_source, mode):
    class UnusableConnection:
        __getattr__ = unexpected_io
        __enter__ = unexpected_io

    with pytest.raises(RuntimeError, match='SQLite backfill is retired'):
        migrate_history.transfer(UnusableConnection(), UnusableConnection(), **mode)
