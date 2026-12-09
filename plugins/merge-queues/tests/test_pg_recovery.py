"""Regression boundaries: singleton CP owner and autonomous collector recovery."""
import sqlite3
import importlib.util as _storage_importlib
import sys as _storage_sys
from pathlib import Path as _StoragePath
_storage_path = _StoragePath(__file__).resolve().parents[1] / "storage_errors.py"
_storage_name = "_hermes_storage_errors_" + str(_storage_path.resolve())
if _storage_name not in _storage_sys.modules:
    _storage_spec = _storage_importlib.spec_from_file_location(_storage_name, _storage_path)
    assert _storage_spec is not None and _storage_spec.loader is not None
    storage = _storage_importlib.module_from_spec(_storage_spec)
    _storage_spec.loader.exec_module(storage)
    storage = _storage_sys.modules.setdefault(_storage_name, storage)
else:
    storage = _storage_sys.modules[_storage_name]

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from merge_queues_under_test.pg_bridge import aurora_config
from merge_queues_under_test.service import Service
from merge_queues_under_test.store import Store


@pytest.fixture(autouse=True)
def primary(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    monkeypatch.setenv('HERMES_MERGE_QUEUES_AURORA_HOME', str(tmp_path / 'home'))


def test_two_active_homes_only_explicit_owner_uses_shared_cp(tmp_path, monkeypatch):
    owner = tmp_path / 'home'
    other = tmp_path / 'other'
    other.mkdir()
    assert aurora_config(owner / 'merge-queues/history.sqlite') is not None
    # Both active homes have Aurora-primary credentials for the same CP endpoint.
    # An inherited owner setting must not grant a second home the singleton schema.
    monkeypatch.setenv('HERMES_HOME', str(other))
    assert aurora_config(other / 'merge-queues/history.sqlite') is None
    with patch('urllib.request.urlopen', side_effect=AssertionError('foreign home reached CP')):
        with pytest.raises(storage.OperationalError, match='configuration required'):
            Store(other / 'merge-queues/history.sqlite')
        assert not (other / 'merge-queues/history.sqlite').exists()
    monkeypatch.setenv('HERMES_HOME', str(owner))
    assert aurora_config(owner / 'merge-queues/history.sqlite') is not None
    with pytest.raises(storage.OperationalError):
        Store(owner / 'merge-queues/history.sqlite')
    assert not (owner / 'merge-queues/history.sqlite').exists()


def test_shared_schema_requires_explicit_owner(tmp_path, monkeypatch):
    monkeypatch.delenv('HERMES_MERGE_QUEUES_AURORA_HOME')
    assert aurora_config(tmp_path / 'home/merge-queues/history.sqlite') is None


def test_collector_retries_when_poll_and_error_record_cp_are_down(tmp_path, monkeypatch):
    from merge_queues_under_test import pg_bridge
    home = tmp_path / 'home'
    (home / 'merge-queues.yaml').write_text('repos: [example/widgets]\n')
    gh = SimpleNamespace(rate=SimpleNamespace(lowest=lambda: None))
    svc = Service(home, github_factory=lambda: gh)
    attempts, sleeps, calls = [], [], []
    outage = [True]

    def post(self, suffix, body):
        calls.append(suffix)
        if outage[0]:
            raise storage.OperationalError('offline')
        if suffix == 'tx/begin':
            return {'tx_id': 'fixture'}
        if suffix == 'exec':
            return {'results': [{'rows': [], 'rowcount': 1} for _ in body.get('statements', [])]}
        return {'rows': [], 'rowcount': 1}

    def poll(cfg):
        attempts.append(1)
        svc.store().set_meta('last_poll_at', 123)
        svc.stop()
        return False

    def sleep(interval):
        if svc._stop.is_set():
            return
        sleeps.append(interval)
        assert svc.collecting and svc._lockfile is not None
        assert not (home / 'merge-queues/history.sqlite').exists()
        outage[0] = False

    monkeypatch.setattr(pg_bridge.CPConnection, '_post', post)
    monkeypatch.setattr(svc, 'poll_once', poll)
    monkeypatch.setattr(svc, '_sleep', sleep)
    svc._run()
    assert len(attempts) == 2 and len(sleeps) == 1
    assert 'tx/fixture/commit' in calls
    assert not svc.collecting and svc._lockfile is None
    assert not (home / 'merge-queues/history.sqlite').exists()


@pytest.mark.parametrize('fail_at', [1, 2])
def test_idle_meta_failure_preserves_local_interruptible_backoff(tmp_path, monkeypatch, fail_at):
    svc = Service(tmp_path / 'home')
    reads, waits = [], []

    class Meta:
        def get_meta(self, *args):
            reads.append(1)
            if len(reads) == fail_at:
                raise storage.OperationalError('offline')
            return 0

    class Wake:
        def wait(self, seconds):
            waits.append(seconds)
            if len(reads) >= fail_at:
                svc.stop()
                return True
            return False
        def set(self): pass
        def clear(self): pass

    monkeypatch.setattr(svc, 'store', lambda: Meta())
    monkeypatch.setattr(svc, '_wake', Wake())
    svc._sleep(90)
    assert len(reads) == fail_at
    assert waits[-1] > 80  # outage must not turn a 90s backoff into a tight loop
    assert svc._stop.is_set()
