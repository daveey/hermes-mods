"""Collector yields collector.lock cleanly when watched plugin modules change on disk."""
import os
import threading
from types import SimpleNamespace

from merge_queues_under_test import service as service_mod
from merge_queues_under_test.service import Service, WATCHED_MODULES


def _make_plugin_dir(tmp_path):
    d = tmp_path / 'plugin'
    d.mkdir()
    for name in WATCHED_MODULES:
        (d / name).write_text(f'# {name} v1\n')
    return d


def _configure_home(home):
    home.mkdir(parents=True, exist_ok=True)
    (home / 'merge-queues.yaml').write_text('repos: [acme/widgets]\npoll_interval_active_s: 60\npoll_interval_idle_s: 60\n')


def _deploy_file(plugin_dir, name, content):
    target = plugin_dir / name
    staged = plugin_dir / f'{name}.new'
    staged.write_text(content)
    os.replace(staged, target)


def test_collector_keeps_collecting_when_plugin_files_unchanged(tmp_path, monkeypatch):
    plugin_dir = _make_plugin_dir(tmp_path)
    monkeypatch.setattr(service_mod, 'PLUGIN_DIR', plugin_dir)
    monkeypatch.setattr(service_mod, 'WAKE_SLICE_S', 0.02)

    home = tmp_path / 'home'
    _configure_home(home)
    gh = SimpleNamespace(rate=SimpleNamespace(lowest=lambda: None))
    svc = Service(home, github_factory=lambda: gh)

    polls = []
    two_polls = threading.Event()

    def fake_poll(cfg):
        polls.append(1)
        assert svc.collecting is True
        assert svc._lockfile is not None
        if len(polls) >= 2:
            two_polls.set()
            svc.stop()
        return False

    monkeypatch.setattr(svc, 'poll_once', fake_poll)
    # Use a tiny interval so the loop runs multiple iterations without yielding.
    monkeypatch.setattr(service_mod, 'next_interval', lambda cfg, active, remaining: 0.02)

    assert svc.ensure() is True
    assert two_polls.wait(timeout=3.0), f'expected >=2 polls, got {len(polls)}'
    svc._thread.join(timeout=3.0)
    assert not svc._thread.is_alive()
    assert len(polls) >= 2
    assert svc._stale_code is False
    assert svc.collecting is False
    assert svc._lockfile is None


def test_collector_releases_lock_and_exits_when_watched_plugin_file_changes(tmp_path, monkeypatch):
    plugin_dir = _make_plugin_dir(tmp_path)
    monkeypatch.setattr(service_mod, 'PLUGIN_DIR', plugin_dir)
    monkeypatch.setattr(service_mod, 'WAKE_SLICE_S', 0.02)

    home = tmp_path / 'home'
    _configure_home(home)
    gh = SimpleNamespace(rate=SimpleNamespace(lowest=lambda: None))
    svc1 = Service(home, github_factory=lambda: gh)

    first_poll = threading.Event()

    def fake_poll_1(cfg):
        first_poll.set()
        return False

    monkeypatch.setattr(svc1, 'poll_once', fake_poll_1)

    assert svc1.ensure() is True
    assert first_poll.wait(timeout=3.0), 'svc1 did not complete initial poll'
    assert svc1.collecting is True
    # While svc1 holds collector.lock, another Service cannot acquire it.
    probe = Service(home, github_factory=lambda: gh)
    assert probe._acquire() is False

    # Simulate an on-disk plugin deploy (atomic replace changes inode + size + mtime).
    _deploy_file(plugin_dir, 'store.py', '# store.py v2 (deployed)\n')

    # svc1 must detect the change during _sleep wake check, release collector.lock, and exit cleanly.
    svc1._thread.join(timeout=3.0)
    assert not svc1._thread.is_alive(), 'stale collector thread did not exit after plugin change'
    assert svc1.collecting is False
    assert svc1._lockfile is None
    assert svc1._stale_code is True
    # Calling ensure() again on the stale process must not restart the stale collector.
    assert svc1.ensure() is False
    # A stale process instantiated before the deploy must also refuse ensure() after deploy.
    assert probe.ensure() is False
    assert probe._stale_code is True

    # A freshly restarted Service instantiated AFTER the deploy acquires collector.lock and polls immediately.
    svc2 = Service(home, github_factory=lambda: gh)
    second_poll = threading.Event()

    def fake_poll_2(cfg):
        second_poll.set()
        svc2.stop()
        return False

    monkeypatch.setattr(svc2, 'poll_once', fake_poll_2)
    assert svc2.ensure() is True
    assert second_poll.wait(timeout=3.0), 'svc2 did not acquire collector.lock and poll'
    svc2._thread.join(timeout=3.0)
    assert not svc2._thread.is_alive()
    assert svc2._lockfile is None


def test_stale_standby_refuses_to_steal_lock_after_plugin_deploy(tmp_path, monkeypatch):
    plugin_dir = _make_plugin_dir(tmp_path)
    monkeypatch.setattr(service_mod, 'PLUGIN_DIR', plugin_dir)
    monkeypatch.setattr(service_mod, 'WAKE_SLICE_S', 0.02)
    monkeypatch.setattr(service_mod, 'LOCK_RETRY_S', 0.02)

    home = tmp_path / 'home'
    _configure_home(home)
    gh = SimpleNamespace(rate=SimpleNamespace(lowest=lambda: None))

    # Both svc1 (active collector) and svc_standby (waiting in lock-retry loop) start on v1.
    svc1 = Service(home, github_factory=lambda: gh)
    svc_standby = Service(home, github_factory=lambda: gh)

    first_poll = threading.Event()
    standby_polled = threading.Event()

    def fake_poll_1(cfg):
        first_poll.set()
        return False

    def fake_poll_standby(cfg):
        standby_polled.set()
        svc_standby.stop()
        return False

    monkeypatch.setattr(svc1, 'poll_once', fake_poll_1)
    monkeypatch.setattr(svc_standby, 'poll_once', fake_poll_standby)

    assert svc1.ensure() is True
    assert first_poll.wait(timeout=3.0), 'svc1 did not complete initial poll'
    assert svc_standby.ensure() is True
    assert svc_standby.collecting is False

    # Deploy v2 on disk (also exercises newly watched github.py).
    _deploy_file(plugin_dir, 'github.py', '# github.py v2 (deployed)\n')

    # Both v1 processes (active holder and standby waiter) must exit without standby stealing the lock.
    svc1._thread.join(timeout=3.0)
    svc_standby._thread.join(timeout=3.0)
    assert not svc1._thread.is_alive()
    assert not svc_standby._thread.is_alive()
    assert svc1._stale_code is True and svc1._lockfile is None
    assert svc_standby._stale_code is True and svc_standby._lockfile is None
    assert not standby_polled.is_set(), 'stale standby must not steal collector.lock and poll after deploy'

    # Post-deploy v2 Service acquires collector.lock immediately.
    svc_new = Service(home, github_factory=lambda: gh)
    new_poll = threading.Event()

    def fake_poll_new(cfg):
        new_poll.set()
        svc_new.stop()
        return False

    monkeypatch.setattr(svc_new, 'poll_once', fake_poll_new)
    assert svc_new.ensure() is True
    assert new_poll.wait(timeout=3.0), 'post-deploy svc_new did not acquire collector.lock'
    svc_new._thread.join(timeout=3.0)
    assert not svc_new._thread.is_alive()
    assert svc_new._lockfile is None
