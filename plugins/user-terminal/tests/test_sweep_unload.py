"""The reconciler still unloads cleanly, but local SQL observers never start."""
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace

import pytest


def load(index, monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location(f'sweep_unload_{index}', Path(__file__).parents[1] / '__init__.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, '_home', lambda: tmp_path)
    for key in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_WORKER_TASK', 'HERMES_MANAGED_WORKER'):
        monkeypatch.delenv(key, raising=False)
    return mod


def test_multiple_scopes_refuse_retired_observers_before_and_after_unload(monkeypatch, tmp_path):
    db = tmp_path / 'fixture.db'
    with sqlite3.connect(db) as con:
        con.execute('create table fixture(value)')
    before = db.read_bytes()
    def forbidden(*args, **kwargs):
        pytest.fail('retired observer attempted to register or open SQLite')
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    modules = [load(index, monkeypatch, tmp_path) for index in range(3)]
    callbacks = []
    for mod in modules:
        monkeypatch.setattr(mod, '_sweep_register_hook', forbidden)
        monkeypatch.setattr(mod, '_ro_connect', forbidden)
        monkeypatch.setattr(mod, 'WATCH_INTERVAL_S', 3600)
        mod.start_reconciler(SimpleNamespace(on_unload=callbacks.append))

    def observe(mod, path):
        with pytest.raises(RuntimeError, match='observers retired'):
            mod._sweep_db_stamp(str(path))

    with ThreadPoolExecutor(max_workers=3) as readers:
        in_flight = [readers.submit(observe, mod, db) for mod in modules]
        for callback in callbacks:
            callback()
            callback()  # unload is idempotent
        for pending in in_flight:
            pending.result(timeout=5)
    for mod in modules:
        observe(mod, db)
        observe(mod, tmp_path / 'missing.db')
        assert not mod._SWEEP_DBS and not mod._SWEEP_GENERATION_HOOK
    assert db.read_bytes() == before and list(tmp_path.iterdir()) == [db]


def test_unload_stops_reconciler_after_inflight_sweep(monkeypatch, tmp_path):
    mod = load(0, monkeypatch, tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls, callbacks, threads = [], [], []
    thread = threading.Thread

    def capture_thread(*args, **kwargs):
        worker = thread(*args, **kwargs)
        threads.append(worker)
        return worker

    def sweep():
        calls.append('sweep')
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(threading, 'Thread', capture_thread)
    monkeypatch.setattr(mod, 'WATCH_INTERVAL_S', 0.01)
    monkeypatch.setattr(mod, 'sweep_jobs', sweep)
    mod.start_reconciler(SimpleNamespace(on_unload=callbacks.append))
    try:
        assert entered.wait(5)
    finally:
        callbacks[0]()
        release.set()
        threads[0].join(5)
    assert not threads[0].is_alive()
    assert calls == ['sweep'] and not mod._SWEEP_DBS
