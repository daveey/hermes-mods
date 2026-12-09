"""Explicit SQLite registry factory for compute-rentals unit fixtures only."""
import sqlite3
from pathlib import Path

class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


def connect(path, timeout=30):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(path, timeout=timeout, factory=ClosingConnection)


def install(module, monkeypatch):
    filename = getattr(module, '__file__', None)
    if not isinstance(filename, str):
        return
    path = Path(filename).resolve()
    if path == Path(__file__).resolve().parents[1] / 'autolink.py':
        monkeypatch.setattr(module, '_ro_connect', lambda source, timeout=10: sqlite3.connect(source, timeout=timeout))
        return
    if path != Path(__file__).resolve().parents[1] / 'ownership.py' or not hasattr(module, 'OwnershipStore'):
        return
    cls = module.OwnershipStore
    if getattr(cls, '_sqlite_fixture_installed', False):
        return
    monkeypatch.setattr(cls, '_sqlite_fixture_installed', True, raising=False)
    original = cls.__init__
    def init(self, *args, **kwargs):
        kwargs.setdefault('connection_factory', connect)
        original(self, *args, **kwargs)
    monkeypatch.setattr(cls, '__init__', init)
