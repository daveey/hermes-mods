"""Reader ownership across profile scopes and reload generations (no live databases)."""
import contextlib
import importlib.util
from pathlib import Path
import sqlite3
import sys
import threading
import time
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def readers(tmp_path, monkeypatch):
    opened = []
    real_connect = sqlite3.connect

    class Connection(sqlite3.Connection):
        closed = False

        def close(self):
            self.closed = True
            super().close()

    def connect(*args, **kwargs):
        kwargs.setdefault('factory', Connection)
        conn = real_connect(*args, **kwargs)
        opened.append((str(args[0]), conn))
        return conn

    monkeypatch.setattr(sqlite3, 'connect', connect)
    monkeypatch.delenv('CHAT_CLOSEOUT_OFF', raising=False)
    boards = []
    for i in range(5):
        path = tmp_path / "boards" / f"board{i}" / "kanban.db"
        path.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.execute('CREATE TABLE tasks (id TEXT, title TEXT, status TEXT)')
            conn.execute('INSERT INTO tasks VALUES (?, ?, ?)', (f't_{i}', 'card', 'done'))
        boards.append(path)
    watched = boards
    loaded = []

    def load(scope, generation):
        name = f'bound_scope_{scope}_generation_{generation}'
        spec = importlib.util.spec_from_file_location(name, ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
        mod = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, mod)
        spec.loader.exec_module(mod)
        loaded.append(mod)
        led = mod.core.Ledger(tmp_path / f'ledger-{scope}-{generation}.db')
        for i in range(5):
            led.write(f'chat{i}', batch=[f'board{i}/t_{i}'], open=[])
        monkeypatch.setattr(mod, 'ledger', lambda: led)
        monkeypatch.setattr(mod, 'board_paths', lambda: boards)
        monkeypatch.setattr(mod, '_kanban_root', lambda: tmp_path)
        monkeypatch.setattr(mod, 'remote_cards', lambda: [])
        monkeypatch.setattr(mod, 'session_proof', lambda *a: False)
        return mod

    def is_open(conn):
        try:
            conn.execute('SELECT 1').fetchall()
            return True
        except sqlite3.ProgrammingError:
            return False

    def live():
        return [conn for name, conn in opened if is_open(conn)
                and Path(name.removeprefix('file:').split('?')[0]).resolve() in watched]

    expected = {f'chat{i}': [f'board{i}/t_{i}'] for i in range(5)}
    yield types.SimpleNamespace(load=load, live=live, expected=expected, boards=boards, loaded=loaded)
    for mod in loaded:
        mod.core._structural_reads.clear()
        for name in list(sys.modules):
            if name == mod.__name__ or name.startswith(mod.__name__ + '.'):
                sys.modules.pop(name, None)
    for _, conn in opened:
        conn.close()


def test_private_idle_readers_expire_without_another_read(readers, monkeypatch):
    mod = readers.load(0, 0)
    now, timers = [0.0], []

    class Timer:
        def __init__(self, delay, callback):
            self.delay, self.callback, self.cancelled = delay, callback, False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(mod.core.threading, 'Timer', Timer)
    monkeypatch.setattr(mod.core.time, 'monotonic', lambda: now[0])
    assert mod.waiting_source() == readers.expected
    assert timers and timers[0].delay == 300
    now[0] = 300
    entry = mod.core._structural_reads.entries[str(readers.boards[0])]
    with entry[3]:
        timers[0].callback()
        assert len(readers.live()) == 1
        assert timers[-1].delay == 300  # no 100 ms retry loop while borrowed
    now[0] = 600
    timers[-1].callback()
    assert readers.live() == []
    mod._state.pop('waiting_cache', None)
    assert mod.waiting_source() == readers.expected
    assert len(readers.live()) == 5
    mod._unload()
    assert timers[-1].cancelled


def test_unload_during_private_open_cannot_publish_new_observer(readers, monkeypatch):
    mod = readers.load(0, 0)
    original = mod.core.ro_connect
    def connect(*args, **kwargs):
        conn = original(*args, **kwargs)
        mod._unload()
        return conn
    monkeypatch.setattr(mod.core, 'ro_connect', connect)
    assert mod.waiting_source() == {}
    assert not readers.live()
    assert not mod.core._structural_reads.entries


# ---- lifecycle fences and bounds, each driven at the interleaving it guards -------------------------------------
def _counted():
    calls = []

    def query(conn):
        calls.append(1)
        return [tuple(row) for row in conn.execute('SELECT id, status FROM tasks')]
    return calls, query


def _fake_timers(mod, monkeypatch):
    now, timers = [0.0], []

    class Timer:
        def __init__(self, delay, callback):
            self.delay, self.callback, self.cancelled = delay, callback, False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(mod.core.threading, 'Timer', Timer)
    monkeypatch.setattr(mod.core.time, 'monotonic', lambda: now[0])
    return now, timers


def test_private_use_extends_the_idle_deadline(readers, monkeypatch):
    mod = readers.load(0, 0)
    now, timers = _fake_timers(mod, monkeypatch)
    cache, path = mod.core._structural_reads, str(readers.boards[0])
    calls, query = _counted()
    cache.read(path, 'k', query)
    now[0] = 299
    cache.read(path, 'k', query)  # used one second before the deadline of the open
    now[0] = 300
    timers[0].callback()
    assert path in cache.entries and len(readers.live()) == 1  # idle counts from the last use, not the open
    assert timers[-1].delay == 299
    now[0] = 599
    timers[-1].callback()
    assert not cache.entries and readers.live() == []
    assert len(calls) == 1


def test_cancelled_idle_timer_cannot_displace_its_successor(readers, monkeypatch):
    mod = readers.load(0, 0)
    now, timers = _fake_timers(mod, monkeypatch)
    cache, path = mod.core._structural_reads, str(readers.boards[0])
    _, query = _counted()
    cache.read(path, 'k', query)
    cache.clear()  # cancels the first timer, which may already be waiting on the pool lock
    assert timers[0].cancelled and readers.live() == []
    now[0] = 1
    cache.read(path, 'k', query)
    assert len(timers) == 2 and cache._timer is timers[1]
    now[0] = 2
    timers[0].callback()  # the cancelled timer finally runs: it owns nothing
    assert cache._timer is timers[1] and len(timers) == 2  # one deadline timer, still the tracked one
    cache.clear()
    assert timers[1].cancelled and readers.live() == []


def test_unload_between_closed_checks_cannot_reregister_the_hook(readers, monkeypatch):
    mod = readers.load(0, 0)
    cache, path = mod.core._structural_reads, str(readers.boards[0])
    real_close, fired = cache._close, []

    def close(*entries):
        if not fired:
            fired.append(1)
            mod._unload()  # lands after _current's first closed check, before it registers the hook
        return real_close(*entries)
    monkeypatch.setattr(cache, '_close', close)
    calls, query = _counted()
    with pytest.raises((sqlite3.Error, OSError)):
        cache.read(path, 'k', query, board=True)
    assert fired and not calls
    assert mod.core._GENERATION_HOOK is None  # nothing pins the retired generation
    assert not cache.entries and readers.live() == []


def test_unload_during_private_open_is_refused_by_the_publication_fence_itself(readers, monkeypatch):
    """``read`` also drops the path when ``_current`` raises; the fence must not depend on that cleanup."""
    mod = readers.load(0, 0)
    cache, path = mod.core._structural_reads, str(readers.boards[0])
    original = mod.core.ro_connect

    def connect(*args, **kwargs):
        conn = original(*args, **kwargs)
        mod._unload()
        return conn
    monkeypatch.setattr(mod.core, 'ro_connect', connect)
    with pytest.raises(sqlite3.OperationalError):
        cache._current(path, False)
    assert not cache.entries and readers.live() == []


def test_unloaded_generation_opens_nothing(readers):
    mod = readers.load(0, 0)
    cache, path = mod.core._structural_reads, str(readers.boards[0])
    mod._unload()
    calls, query = _counted()
    with pytest.raises(OSError, match="unloaded"):
        cache.read(path, "key", query)
    assert not calls and not readers.live()
