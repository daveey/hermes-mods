"""Explicit SQLite connection factory for Slack unit tests, never runtime-loaded."""
import sqlite3
from pathlib import Path


def connect(path):
    c = sqlite3.connect(path, timeout=10)
    c.execute('PRAGMA journal_mode=WAL').fetchone()
    c.row_factory = sqlite3.Row
    return c


def install(module, monkeypatch):
    filename = getattr(module, '__file__', None)
    if not isinstance(filename, str):
        return
    path = Path(filename).resolve()
    if path == Path(__file__).with_name('migrate_to_pg.py').resolve():
        monkeypatch.setattr(module, 'source_connection', lambda source: sqlite3.connect(source))
        return
    if path != Path(__file__).with_name('core.py').resolve() or not hasattr(module, 'Store'):
        return
    cls = module.Store
    if getattr(cls, '_sqlite_fixture_installed', False):
        return
    monkeypatch.setattr(cls, '_sqlite_fixture_installed', True, raising=False)
    original = cls.__init__
    def init(self, *args, **kwargs):
        kwargs.setdefault('connection_factory', connect)
        original(self, *args, **kwargs)
    monkeypatch.setattr(cls, '__init__', init)
