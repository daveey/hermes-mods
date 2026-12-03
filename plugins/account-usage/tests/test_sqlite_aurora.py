import importlib.util
import sqlite3
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location('b5_' + name, ROOT / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    return tmp_path


def test_selection_cp_failure_never_creates_sqlite(live):
    selection = load('selection')
    path = live / 'account_usage_selection.sqlite3'
    with pytest.raises(sqlite3.OperationalError):
        selection.PendingStore(path)
    assert not path.exists()


def test_forecast_uses_cp_even_without_sqlite_file(live):
    forecast = load('forecast')
    with pytest.raises(sqlite3.OperationalError):
        forecast.read_samples(live, 'example', 0)
    assert not (live / forecast.PACING_DB).exists()


def test_selection_nonlive_fixture_stays_local(live):
    selection = load('selection')
    store = selection.PendingStore(live / 'fixture.sqlite')
    key = ('profile', 'session', 'example')
    store.replace(key, expected_revision=0, model='example', account_id='example')
    assert store.consume(key, model='example')['revision'] == 1
    assert store.consume(key, model='example') is None
