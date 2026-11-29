"""Native inventory ownership: no periodic Linux rescan or shutdown tick."""
import threading
from pathlib import Path

import pytest

from test_source_coverage import api_module
from test_feed import make


def linux_watch():
    api = api_module()
    w = api.FileWatch()
    if not w.ok or w._libc is None:
        w.close()
        pytest.skip('requires inotify')
    return api, w


def test_existing_ancestor_replacement_rebinds_same_source_paths(tmp_path):
    _, w = linux_watch()
    ancestor = tmp_path / 'tree'
    db = ancestor / 'nested' / 'state.db'
    db.parent.mkdir(parents=True)
    db.write_bytes(b'old')
    try:
        w.set_paths([db])
        ancestor.rename(tmp_path / 'old-tree')
        db.parent.mkdir(parents=True)
        db.write_bytes(b'new')
        assert w.wait(.2), 'ancestor replacement must not wait for a refresh timer'
        assert w.stale
        assert w.source_changed, 'same-path replacement must admit a capture'
        w.set_paths([db])
        while w.wait(.01):
            if w.stale:
                w.set_paths([db])
        db.write_bytes(b'new committed bytes')
        assert w.wait(.2)
        (tmp_path / 'old-tree/nested/state.db').write_bytes(b'obsolete')
        assert not w.wait(.05)
    finally:
        w.close()


def test_overflow_requires_inventory_rearm(tmp_path, monkeypatch):
    import struct
    api, w = linux_watch()
    db = tmp_path / 'state.db'
    w.set_paths([db])
    db.write_bytes(b'wake real poll')
    read = api.os.read
    injected = [False]
    def overflow(fd, size):
        if fd == w._fd and not injected[0]:
            injected[0] = True
            read(fd, size)
            return struct.pack('iIII', -1, w._Q_OVERFLOW, 0, 0)
        return read(fd, size)
    monkeypatch.setattr(api.os, 'read', overflow)
    try:
        assert w.wait(.2)
        assert w.stale, 'lost directory events require rediscovery'
        assert w.source_changed and w.changed_paths is None
    finally:
        w.close()


def test_linux_idle_wait_has_no_inventory_deadline_and_stop_interrupts(tmp_path, monkeypatch):
    api, w = linux_watch()
    f, r, _, _ = make()
    r.watch_paths = lambda: [tmp_path / 'state.db']
    r.watch_directories = lambda: [tmp_path]
    monkeypatch.setattr(api, '_keyed_hints', lambda: None)
    entered = threading.Event()
    waits = []
    original = w.wait
    def wait(timeout):
        waits.append(timeout)
        entered.set()
        return original(timeout)
    monkeypatch.setattr(w, 'wait', wait)
    thread = threading.Thread(target=api._watch, args=(f, w, r.watch_paths))
    thread.start()
    try:
        assert entered.wait(2)
        assert waits == [None], 'healthy Linux inventory must block without a timer'
    finally:
        f.stopped.set()
        # Failure cleanup does not supply the successful stop oracle.
        thread.join(.5)
        alive = thread.is_alive()
        if alive:
            (tmp_path / 'state.db').write_bytes(b'cleanup wake')
            thread.join(2)
        assert not alive, 'stop must interrupt the native wait without a source write'


def test_stop_before_native_registration_does_not_wait(tmp_path, monkeypatch):
    api, w = linux_watch()
    f, r, _, _ = make()
    f.stopped.set()
    r.watch_paths = lambda: [tmp_path / 'state.db']
    monkeypatch.setattr(w, 'wait', lambda _: pytest.fail('stopped feed must not wait'))
    api._watch(f, w, r.watch_paths)
    assert getattr(f, '_watching', True) is not False
    assert not w.ok


def test_alias_guard_cannot_replace_source_filters(tmp_path):
    _, w = linux_watch()
    real = tmp_path / 'real'
    (real / 'sub').mkdir(parents=True)
    alias = tmp_path / 'alias'
    alias.symlink_to(real, target_is_directory=True)
    db, other = real / 'state.db', alias / 'sub' / 'other.db'
    db.write_bytes(b'old')
    other.write_bytes(b'old')
    try:
        w.set_paths([db, other])
        db.write_bytes(b'new')
        assert w.wait(.2), 'alias ancestor guard must retain exact source filter'
        assert db in w.changed_paths
        # Removing the alias path must not remove shared target coverage.
        w.set_paths([db])
        while w.wait(.01):
            pass
        db.write_bytes(b'newer')
        assert w.wait(.2)
    finally:
        w.close()


def test_symlink_target_ancestor_replacement_is_covered(tmp_path):
    _, w = linux_watch()
    target = tmp_path / 'storage' / 'current'
    (target / 'home').mkdir(parents=True)
    alias = tmp_path / 'home-link'
    alias.symlink_to(target / 'home', target_is_directory=True)
    db = alias / 'state.db'
    db.write_bytes(b'old')
    try:
        w.set_paths([db])
        target.rename(target.with_name('old'))
        (target / 'home').mkdir(parents=True)
        db.write_bytes(b'new')
        assert w.wait(.2) and w.stale and w.source_changed
        w.set_paths([db])
        while w.wait(.01):
            if w.stale:
                w.set_paths([db])
        db.write_bytes(b'latest')
        assert w.wait(.2)
    finally:
        w.close()


def test_same_path_replacement_during_registration_admits_capture(tmp_path, monkeypatch):
    api, w = linux_watch()
    f, r, _, _ = make()
    ancestor = tmp_path / 'tree'
    db = ancestor / 'nested' / 'state.db'
    db.parent.mkdir(parents=True)
    db.write_bytes(b'old captured state')
    r.watch_paths = lambda: [db]
    monkeypatch.setattr(api, '_keyed_hints', lambda: None)
    libc = w._libc
    replaced = []
    class Libc:
        inotify_rm_watch = libc.inotify_rm_watch
        def inotify_add_watch(self, fd, path, mask):
            wd = libc.inotify_add_watch(fd, path, mask)
            if path == bytes(db.parent) and not replaced:
                replaced.append(True)
                ancestor.rename(tmp_path / 'obsolete')
                db.parent.mkdir(parents=True)
                db.write_bytes(b'new committed state')
            return wd
    w._libc = Libc()
    def wait(timeout):
        assert f._wake.is_set(), 'same-path rebind requires capture even without a kernel hint'
        f.stopped.set()
        return False
    monkeypatch.setattr(w, 'wait', wait)
    api._watch(f, w, r.watch_paths)
    assert replaced and getattr(f, '_watching', True) is not False


@pytest.mark.parametrize('was_present', [False, True])
def test_dangling_symlink_target_creation_and_restoration(tmp_path, was_present):
    import shutil
    _, w = linux_watch()
    local, external = tmp_path / 'local', tmp_path / 'external'
    local.mkdir()
    external.mkdir()
    target = external / 'target'
    alias = local / 'alias'
    alias.symlink_to(target, target_is_directory=True)
    db = alias / 'state.db'
    try:
        if was_present:
            target.mkdir()
            db.write_bytes(b'previous source')
            w.set_paths([db], directories=[local])
            shutil.rmtree(target)
            assert w.wait(.2) and w.stale
        w.set_paths([db], directories=[local])
        while w.wait(.01):
            if w.stale:
                w.set_paths([db], directories=[local])
        target.mkdir()
        db.write_bytes(b'created')
        assert w.wait(.2), 'target-side creation must wake without inventory polling'
        assert w.stale
        w.set_paths([db], directories=[local])
        while w.wait(.01):
            if w.stale:
                w.set_paths([db], directories=[local])
        db.write_bytes(b'subsequent commit')
        assert w.wait(.2)
    finally:
        w.close()


def test_registration_rescan_captures_pre_watch_creation(tmp_path, monkeypatch):
    api, w = linux_watch()
    f, r, _, _ = make()
    r.watch_paths = lambda: sorted(tmp_path.glob('*.db'))
    r.watch_directories = lambda: [tmp_path]
    monkeypatch.setattr(api, '_keyed_hints', lambda: None)
    original = w.set_paths
    calls = []
    def register(paths, **kw):
        if not calls:
            # No descriptor covers this directory yet, so there is no event.
            (tmp_path / 'raced.db').write_bytes(b'committed before registration')
        calls.append(tuple(paths))
        original(paths, **kw)
    monkeypatch.setattr(w, 'set_paths', register)
    def wait(timeout):
        assert f._wake.is_set() and f._decide.is_set()
        assert tmp_path / 'raced.db' in calls[-1]
        f.stopped.set()
        return False
    monkeypatch.setattr(w, 'wait', wait)
    api._watch(f, w, r.watch_paths)
    assert getattr(f, '_watching', True) is not False
    assert len(calls) == 2


def test_disappearing_directory_at_registration_retries_without_idle_poll(tmp_path, monkeypatch):
    api, w = linux_watch()
    f, r, _, _ = make()
    directory = tmp_path / 'source'
    directory.mkdir()
    r.watch_paths = lambda: [directory / 'state.db']
    monkeypatch.setattr(api, '_keyed_hints', lambda: None)
    original = w.set_paths
    calls = []
    def register(paths, **kw):
        calls.append(tuple(paths))
        if len(calls) == 1:
            directory.rmdir()
            raise FileNotFoundError(2, 'injected registration race')
        original(paths, **kw)
    monkeypatch.setattr(w, 'set_paths', register)
    def wait(timeout):
        assert timeout is None
        f.stopped.set()
        return False
    monkeypatch.setattr(w, 'wait', wait)
    api._watch(f, w, r.watch_paths)
    assert getattr(f, '_watching', True) is not False
    assert len(calls) == 3


def test_keyed_recovery_does_not_rescan_linux_inventory(tmp_path, monkeypatch):
    from types import SimpleNamespace
    api, w = linux_watch()
    f, r, _, _ = make()
    listings, recoveries = [], []
    r.watch_paths = lambda: (listings.append(1), [tmp_path / 'state.db'])[1]
    clock = [0.0]
    class Hints:
        reader = SimpleNamespace(source_dirty=False)
        next_reconcile = 30
        def due(self):
            if clock[0] >= self.next_reconcile:
                self.next_reconcile += 30
                return True
            return False
    hints = Hints()
    monkeypatch.setattr(api, '_keyed_hints', lambda: hints)
    monkeypatch.setattr(api, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(f, 'queue_keyed', lambda keys: recoveries.append(clock[0]))
    def wait(timeout):
        assert timeout == 30
        assert len(listings) == 2
        clock[0] += timeout
        if clock[0] == 90:
            f.stopped.set()
        return False
    monkeypatch.setattr(w, 'wait', wait)
    api._watch(f, w, r.watch_paths)
    assert getattr(f, '_watching', True) is not False
    assert recoveries[:2] == [30, 60]
    assert len(listings) == 2


def test_existing_profile_without_checkpoint_is_in_inventory(tmp_path):
    api = api_module()
    r = object.__new__(api.CoreReaders)
    r._state_db = tmp_path / 'state.db'
    r.board_paths = lambda: []
    r.external_paths = lambda: []
    profile = tmp_path / 'profiles' / 'new'
    profile.mkdir(parents=True)
    assert profile / 'processes.json' in r.watch_paths()


def test_profile_discovery_roots_include_empty_new_profiles(tmp_path):
    pytest.importorskip('hermes_cli.kanban_db')
    from types import SimpleNamespace
    api = api_module()
    r = object.__new__(api.CoreReaders)
    r._state_db = tmp_path / 'state.db'
    r._explicit_home = lambda: SimpleNamespace(home=tmp_path)
    profiles = tmp_path / 'profiles'
    profile = profiles / 'new'
    profile.mkdir(parents=True)
    roots = r.watch_directories()
    assert profiles in roots and profile in roots


def test_stop_during_registration_cannot_enter_wait(tmp_path, monkeypatch):
    api, w = linux_watch()
    f, r, _, _ = make()
    r.watch_paths = lambda: [tmp_path / 'state.db']
    original = w.set_paths
    def register(paths, **kw):
        original(paths, **kw)
        f.stopped.set()
    monkeypatch.setattr(w, 'set_paths', register)
    monkeypatch.setattr(w, 'wait', lambda _: pytest.fail('stop was published during registration'))
    api._watch(f, w, r.watch_paths)
    assert getattr(f, '_watching', True) is not False
    f.stopped.set()  # idempotent after descriptor cleanup
    assert not w.ok
