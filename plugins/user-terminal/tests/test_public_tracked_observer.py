"""Actual public opener and cross-thread retained-reader custody controls."""
import importlib.util
from pathlib import Path
import sqlite3
import threading

import pytest

pytestmark = pytest.mark.requires_core


def _observer_class():
    spec = importlib.util.spec_from_file_location('tracked_observer_probe',
        Path(__file__).resolve().parents[1] / 'tracked_observer.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.TrackedObserver


def test_public_opener_retains_thread_affinity_and_tracking(tmp_path, monkeypatch):
    from hermes_cli import plugin_session
    from hermes_cli.sqlite_safe_read import has_live_connection
    path = tmp_path / 'observer ?#%.db'
    with sqlite3.connect(path) as con:
        con.execute('CREATE TABLE witness (value)')
        con.execute('INSERT INTO witness VALUES (41)')
    original = plugin_session.connect_tracked_readonly
    opens = []

    def opened(path, *, timeout):
        opens.append(threading.get_ident())
        con = original(path, timeout=timeout)
        # The public contract really is thread-affine; do not weaken it in tests.
        return con

    monkeypatch.setattr(plugin_session, 'connect_tracked_readonly', opened)
    observer = _observer_class()(path, 0.1)
    owner_thread = observer._thread
    try:
        assert opens == [owner_thread.ident]
        assert opens[0] != threading.get_ident()
        assert has_live_connection(path)
        assert observer.execute('PRAGMA query_only').fetchone() == (1,)
        assert not observer.in_transaction
        with pytest.raises(sqlite3.OperationalError, match='readonly'):
            observer.execute('INSERT INTO witness VALUES (99)')
        values, failures = [], []

        def read():
            try:
                values.append(observer.execute('SELECT value FROM witness').fetchone())
            except BaseException as exc:
                failures.append(exc)

        reader = threading.Thread(target=read)
        reader.start()
        reader.join(timeout=5)
        assert not reader.is_alive() and not failures
        assert values == [(41,)]
        closer = threading.Thread(target=observer.close)
        closer.start()
        closer.join(timeout=5)
        assert not closer.is_alive()
        assert not owner_thread.is_alive()
        assert not has_live_connection(path)
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            observer.execute('SELECT 1')
    finally:
        observer.close()


def test_missing_public_reader_does_not_create_store_or_leak_thread(tmp_path):
    path = tmp_path / 'missing.db'
    before = set(threading.enumerate())
    with pytest.raises(sqlite3.OperationalError):
        _observer_class()(path, 0.1)
    assert not path.exists()
    assert set(threading.enumerate()) == before


def test_retained_path_consumes_only_published_opener(tmp_path, monkeypatch):
    import importlib.util
    source = Path(__file__).resolve().parents[1] / '__init__.py'
    spec = importlib.util.spec_from_file_location('public_retained_ut', source)
    ut = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ut)
    path = tmp_path / 'retained.db'
    with sqlite3.connect(path) as con:
        con.execute('CREATE TABLE witness (value)')
    from hermes_cli import plugin_session
    opened = []
    original = plugin_session.connect_tracked_readonly

    def recording(path, *, timeout):
        opened.append((path, timeout))
        return original(path, timeout=timeout)

    monkeypatch.setattr(plugin_session, 'connect_tracked_readonly', recording)
    con = ut._ro_connect(path, timeout=0.2, check_same_thread=False, retained=True)
    try:
        assert opened == [(path, 0.2)]
        assert con.execute('PRAGMA query_only').fetchone() == (1,)
        assert not con.in_transaction
    finally:
        con.close()
