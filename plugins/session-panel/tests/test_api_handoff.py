"""Producer generations must not replace the mounted router or its authorization."""
import importlib.util
import os
from pathlib import Path
import shutil
import py_compile
import sys
import threading
import types

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path, **values):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    module.__dict__.update(values)
    sys.modules[name] = module
    exec(compile(path.read_bytes(), str(path), 'exec'), module.__dict__)
    return module


@pytest.fixture
def isolated(tmp_path):
    saved = {k: v for k, v in sys.modules.copy().items() if k.startswith('_session_panel_')}
    for k in saved:
        sys.modules.pop(k)
    root = tmp_path / 'session-panel'
    shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy(ROOT.parent / 'kanban_inventory.py', tmp_path / 'kanban_inventory.py')
    yield root
    for k in list(sys.modules):
        if k.startswith('_session_panel_'):
            sys.modules.pop(k)
    sys.modules.update(saved)


def test_candidate_import_is_inert(isolated):
    core = types.SimpleNamespace(PROCESS_FEED=object())
    sys.modules['_session_panel_feed_core'] = core
    api = load('_session_panel_candidate_test', isolated / 'dashboard/plugin_api.py',
               _HANDOFF_PREPARING=True, _PREPARED_CORE=core)
    assert sys.modules['_session_panel_feed_core'] is core
    assert not hasattr(core, 'RESTART')
    assert not hasattr(api._LOADER, 'snapshot_reader_factory')
    assert api._load_feed() is core


def test_same_mtime_feed_bytes_are_compiled(isolated):
    api = load('_handoff_same_time', isolated / 'dashboard/plugin_api.py')
    old = api._load_feed()
    path = isolated / 'dashboard/feed.py'
    py_compile.compile(str(path), doraise=True)
    stat = path.stat()
    source = path.read_bytes()
    assert b'HEARTBEAT_S = 20.0' in source
    path.write_bytes(source.replace(b'HEARTBEAT_S = 20.0', b'HEARTBEAT_S = 21.0'))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    new = api._load_feed()
    assert new is not old
    assert new.HEARTBEAT_S == 21.0


def test_register_replaces_producer_not_router(isolated, monkeypatch):
    api = load('_handoff_mounted', isolated / 'dashboard/plugin_api.py')
    core = api._load_feed()
    router = api.router
    saved_restart = core.RESTART
    path = isolated / 'dashboard/plugin_api.py'
    stat = path.stat()
    py_compile.compile(str(path), doraise=True)
    path.write_bytes(path.read_bytes().replace(b'EVENTS_KEPT = 40', b'EVENTS_KEPT = 41'))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    plugin = load('_handoff_registration', isolated / '__init__.py')
    callbacks = []
    plugin.register(types.SimpleNamespace(on_unload=callbacks.append))
    new = sys.modules['_session_panel_feed_core']
    assert new.RESTART.__globals__ is not saved_restart.__globals__
    assert new.RESTART.__globals__['EVENTS_KEPT'] == 41
    assert api.router is router
    assert new.PROCESS_FEED is None
    assert len(callbacks) == 1


def test_preparation_failure_retains_epoch_and_authority(isolated, monkeypatch):
    api = load('_handoff_failure', isolated / 'dashboard/plugin_api.py')
    core = api._load_feed()
    old = core.Feed(types.SimpleNamespace(release=lambda: None), emit=lambda p: None)
    core.PROCESS_FEED = old
    path = isolated / 'dashboard/plugin_api.py'
    path.write_text(path.read_text() + '\nraise RuntimeError("candidate failed")\n')
    plugin = load('_handoff_failed_registration', isolated / '__init__.py')
    with pytest.raises(RuntimeError, match='candidate failed'):
        plugin.register(types.SimpleNamespace(on_unload=lambda cb: None))
    assert sys.modules['_session_panel_feed_core'] is core
    assert core.PROCESS_FEED is old and old._successor is None
    assert old.stopped.is_set()
    assert api._LOADER.handoff_pending
    assert api.feed() is old


def test_real_manager_force_reload_keeps_mounted_auth_and_lifespan(isolated, tmp_path, monkeypatch):
    plugins = pytest.importorskip('hermes_cli.plugins')
    from fastapi import FastAPI, Depends, HTTPException, Request
    from fastapi.testclient import TestClient
    from contextlib import asynccontextmanager
    home = tmp_path / 'home'
    home.mkdir()
    manager = plugins.PluginManager(scope_key=str(home))
    manifest = plugins.PluginManifest(name='session-panel', path=isolated, source='user')
    monkeypatch.setattr(manager, '_discover_and_load_inner', lambda: manager._load_plugin(manifest))
    monkeypatch.setattr(manager, '_refresh_secret_sources_after_discovery', lambda: None)
    monkeypatch.setattr(manager, '_re_register_config_hooks_after_force', lambda: None)
    manager.discover_and_load()
    assert not manager._plugins['session-panel'].error
    api = load('_handoff_manager_mounted', isolated / 'dashboard/plugin_api.py')
    core = api._load_feed()
    saved = core.RESTART
    held = core.Feed(types.SimpleNamespace(release=lambda: None), emit=lambda p: None)
    core.PROCESS_FEED = held
    _no_workers(api, monkeypatch)
    events = []
    @asynccontextmanager
    async def lifespan(app):
        events.append('start')
        yield
        events.append('stop')
    async def authorized(request: Request):
        if request.headers.get('x-fixture-auth') != 'yes':
            raise HTTPException(401)
    app = FastAPI(lifespan=lifespan)
    app.include_router(api.router, prefix='/panel', dependencies=[Depends(authorized)])
    routes = tuple(app.routes)
    path = isolated / 'dashboard/plugin_api.py'
    stat = path.stat()
    path.write_bytes(path.read_bytes().replace(b'EVENTS_KEPT = 40', b'EVENTS_KEPT = 42'))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    try:
        with TestClient(app) as client:
            manager.discover_and_load(force=True)
            assert not manager._plugins['session-panel'].error
            replacement = sys.modules['_session_panel_feed_core']
            assert replacement.RESTART is not saved
            assert replacement.RESTART.__globals__['EVENTS_KEPT'] == 42
            assert replacement.PROCESS_FEED is held._successor
            assert replacement.PROCESS_FEED.epoch == held.epoch
            assert tuple(app.routes) == routes
            assert client.get('/panel/status').status_code == 401
            assert client.get('/panel/status', headers={'x-fixture-auth': 'yes'}).status_code == 200
            assert events == ['start']
        assert events == ['start', 'stop']
    finally:
        manager.unload()


def _held(isolated):
    api = load('_handoff_held', isolated / 'dashboard/plugin_api.py')
    core = api._load_feed()
    f = core.Feed(types.SimpleNamespace(release=lambda: None), emit=lambda p: None)
    core.PROCESS_FEED = f
    return api, core, f


def _no_workers(api, monkeypatch):
    compile_module = api._GENERATIONS.compile_module
    def prepare(*args, **kwargs):
        module = compile_module(*args, **kwargs)
        if args[0].endswith('_api'):
            module.CoreReaders = lambda: types.SimpleNamespace(release=lambda: None)
            module._run = module._run_decisions = module._run_board = lambda *args: None
        return module
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', prepare)


def test_stale_unload_install_readers_and_restart(isolated, monkeypatch):
    api, core, old = _held(isolated)
    _no_workers(api, monkeypatch)
    plugin = load('_handoff_tokens', isolated / '__init__.py')
    callbacks = []
    plugin.register(types.SimpleNamespace(on_unload=callbacks.append))
    old_unload = callbacks[-1]
    old_unload()
    assert api.feed() is old and old.stopped.is_set()
    plugin.register(types.SimpleNamespace(on_unload=callbacks.append))
    new_core = sys.modules['_session_panel_feed_core']
    new = new_core.PROCESS_FEED
    assert new is not old and new.epoch == old.epoch
    old_unload()
    assert not new.stopped.is_set()
    assert api.install_facts(None, None, None) is None
    api.register_snapshot_readers(object())
    assert new_core.SNAPSHOT_READER_FACTORY is api._LOADER.active_api.CoreReaders
    # A saved restart uses new producer functions rather than old namespace readers.
    monkeypatch.setattr(api._LOADER.active_api, 'feed', lambda: new)
    assert core.RESTART() is new


def test_fence_precedes_saved_install_and_startup_during_prepare(isolated, monkeypatch):
    api, core, old = _held(isolated)
    entered, release = threading.Event(), threading.Event()
    compile_module = api._GENERATIONS.compile_module
    def prepare(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        raise RuntimeError('preparation stopped')
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', prepare)
    core.API_SHA = 'changed'
    errors = []
    def run():
        try:
            api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py')
        except RuntimeError as error:
            errors.append(str(error))
    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert entered.wait(3)
        assert core.RESTART() is old
        assert not api.start_publication()
        with pytest.raises(RuntimeError, match='handoff'):
            core.INSTALL_FACTS(None, None, None)
        assert old._successor is None
    finally:
        release.set()
        worker.join(3)
    assert errors == ['preparation stopped']
    assert sys.modules['_session_panel_feed_core'] is core


def test_bounded_close_keeps_exact_custody_for_retry(isolated, monkeypatch):
    api, core, old = _held(isolated)
    _no_workers(api, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls = []
    def close():
        calls.append(1)
        entered.set()
        release.wait(3)
    registration = types.SimpleNamespace(close=close)
    api._LOADER.facts_registration = registration
    core.API_SHA = 'changed'
    try:
        with pytest.raises(RuntimeError, match='close did not drain'):
            api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py', timeout=.05)
        assert entered.is_set()
        assert api._LOADER.facts_registration is registration
        assert old._successor is None
        assert api.feed() is old
    finally:
        release.set()
    api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py')
    assert calls == [1]
    assert sys.modules['_session_panel_feed_core'].PROCESS_FEED.epoch == old.epoch


@pytest.mark.parametrize('failure', ['before_start', 'close_exception', 'after_start', 'after_start_exception'])
def test_failed_close_journal_recovers(isolated, monkeypatch, failure):
    api, core, old = _held(isolated)
    _no_workers(api, monkeypatch)
    calls, attempted = [], []
    def close():
        calls.append(registration)
        if failure in ('close_exception', 'after_start_exception') and len(calls) == 1:
            raise RuntimeError('transient close')
    registration = types.SimpleNamespace(close=close, stopped=threading.Event(), wake=threading.Event())
    api._LOADER.facts_registration = registration
    core.API_SHA = 'changed'
    path = isolated / 'dashboard/plugin_api.py'
    start = threading.Thread.start
    with monkeypatch.context() as patch:
        if failure != 'close_exception':
            def fail_start(thread, *args, **kwargs):
                if thread.name == 'session-panel-close':
                    attempted.append(thread)
                    if failure != 'before_start':
                        start(thread, *args, **kwargs)
                        thread.join(3)
                        assert not thread.is_alive()
                    raise RuntimeError('transient start')
                return start(thread, *args, **kwargs)
            patch.setattr(threading.Thread, 'start', fail_start)
        with pytest.raises(RuntimeError, match='transient start|close failed'):
            api._GENERATIONS.replace(path, timeout=.2)
    assert sys.modules['_session_panel_feed_core'] is core
    assert api._LOADER.facts_registration is registration
    assert old._successor is None and api._LOADER.handoff_pending
    assert registration.stopped.is_set() and registration.wake.is_set()
    assert core.RESTART() is old
    with pytest.raises(RuntimeError, match='handoff'):
        core.INSTALL_FACTS(None, None, None)
    api._GENERATIONS.replace(path, timeout=.5)
    assert calls == [registration] * (2 if 'exception' in failure else 1)
    assert old._successor is sys.modules['_session_panel_feed_core'].PROCESS_FEED
    assert old._successor.epoch == old.epoch
    assert api._LOADER.facts_registration is None
    assert not api._LOADER.handoff_pending
    assert not api._LOADER.handoff_closes


@pytest.mark.parametrize('after_start', [False, True])
def test_running_close_retry_never_duplicates_worker(isolated, monkeypatch, after_start):
    api, core, old = _held(isolated)
    _no_workers(api, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls = []
    def close():
        calls.append(registration)
        entered.set()
        assert release.wait(5)
    registration = types.SimpleNamespace(close=close)
    api._LOADER.facts_registration = registration
    core.API_SHA = 'changed'
    path = isolated / 'dashboard/plugin_api.py'
    start = threading.Thread.start
    try:
        with monkeypatch.context() as patch:
            if after_start:
                def fail_start(thread, *args, **kwargs):
                    result = start(thread, *args, **kwargs)
                    if thread.name == 'session-panel-close':
                        assert entered.wait(3)
                        raise RuntimeError('after start')
                    return result
                patch.setattr(threading.Thread, 'start', fail_start)
            with pytest.raises(RuntimeError, match='after start|close did not drain'):
                api._GENERATIONS.replace(path, timeout=.05)
        assert entered.wait(3)
        entry = api._LOADER.handoff_closes[id(registration)]
        with pytest.raises(RuntimeError, match='close did not drain'):
            api._GENERATIONS.replace(path, timeout=.05)
        assert api._LOADER.handoff_closes[id(registration)] is entry
        assert entry[0] is registration and entry[3].is_alive()
        assert calls == [registration]
        assert api._LOADER.facts_registration is registration
        assert old._successor is None and api._LOADER.handoff_pending
        assert sys.modules['_session_panel_feed_core'] is core
    finally:
        release.set()
        entry = api._LOADER.handoff_closes.get(id(registration))
        if entry is not None and entry[3].ident is not None:
            entry[3].join(3)
    api._GENERATIONS.replace(path, timeout=.5)
    assert calls == [registration]
    assert old._successor is sys.modules['_session_panel_feed_core'].PROCESS_FEED
    assert old._successor.epoch == old.epoch
    assert not api._LOADER.handoff_pending


def test_unknown_full_call_owner_fails_closed(isolated):
    api, core, old = _held(isolated)
    owner = types.SimpleNamespace(store=object(), lock=threading.RLock(), closed=False, pending={})
    old._source_coordinator = owner
    core.API_SHA = 'changed'
    with pytest.raises(RuntimeError, match='did not quiesce'):
        api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py', timeout=.05)
    assert sys.modules['_session_panel_feed_core'] is core
    assert old._successor is None and old.stopped.is_set()


def test_pre_admission_saved_callbacks_cannot_revive_retired_api(isolated, monkeypatch):
    path = isolated / 'dashboard/plugin_api.py'
    current = path.read_text()
    path.write_text(current.replace('@_producer_entry\n', '').replace('_API_TOKEN = object()\n', ''))
    api, core, old = _held(isolated)
    restart, install, stop = core.RESTART, core.INSTALL_FACTS, core.STOP_FACTS
    path.write_text(current)
    _no_workers(api, monkeypatch)
    def forbidden_loader():
        pytest.fail('saved legacy entry reached its activating loader during preparation')
    monkeypatch.setattr(api, '_load_feed', forbidden_loader)
    prepare = api._GENERATIONS.compile_module
    def interleave(*args, **kwargs):
        assert restart() is old
        return prepare(*args, **kwargs)
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', interleave)
    new_api = api._GENERATIONS.replace(path)
    new_core = sys.modules['_session_panel_feed_core']
    new = new_core.PROCESS_FEED
    new.stopped.set()
    # Even a stopped successor is not permission for saved legacy bytecode to
    # reconstruct it with old readers or reset its epoch on a resume exception.
    assert restart() is new
    assert install(None, None, None) is None
    stop()
    assert new_core.PROCESS_FEED is new
    assert new_core.RESTART is new_api.feed


def test_admitted_install_is_drained_before_candidate_compile(isolated, monkeypatch):
    api, core, old = _held(isolated)
    entered, release = threading.Event(), threading.Event()
    def install(*args):
        entered.set()
        release.wait(3)
    monkeypatch.setattr(api, '_install_facts', install)
    worker = threading.Thread(target=core.INSTALL_FACTS, args=(None, None, None))
    worker.start()
    core.API_SHA = 'changed'
    try:
        assert entered.wait(3)
        with pytest.raises(RuntimeError, match='admission did not drain'):
            api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py', timeout=.05)
        assert old._successor is None
        assert not hasattr(api._LOADER, 'active_api')
        assert core.RESTART() is old
    finally:
        release.set()
        worker.join(3)


def test_resume_failure_does_not_publish_hooks_or_readers(isolated, monkeypatch):
    api, core, old = _held(isolated)
    compile_module = api._GENERATIONS.compile_module
    releases = []
    def prepare(*args, **kwargs):
        module = compile_module(*args, **kwargs)
        if args[0].endswith('_feed'):
            def fail(self, prev, **kwargs):
                raise RuntimeError('resume preparation failed')
            module.Feed.resume = fail
        if args[0].endswith('_api'):
            module.CoreReaders = lambda: types.SimpleNamespace(release=lambda: releases.append(True))
        return module
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', prepare)
    core.API_SHA = 'changed'
    readers = api._LOADER.snapshot_reader_factory
    with pytest.raises(RuntimeError, match='resume preparation failed'):
        api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py')
    assert api._LOADER.snapshot_reader_factory is readers
    assert core.RESTART is api.feed
    assert releases == [True]
    assert sys.modules['_session_panel_feed_core'] is core
    assert old._successor is None


def test_failed_resume_release_retries_only_on_owning_thread(isolated, monkeypatch):
    api, core, old = _held(isolated)
    compile_module = api._GENERATIONS.compile_module
    releases = []
    class Readers:
        def release(self):
            releases.append(threading.current_thread())
            if len(releases) == 1:
                raise RuntimeError('transient release')
    reader = Readers()
    def prepare(*args, **kwargs):
        module = compile_module(*args, **kwargs)
        if args[0].endswith('_feed'):
            def fail(*args, **kwargs):
                raise RuntimeError('resume failed')
            module.Feed.resume = fail
        if args[0].endswith('_api'):
            module.CoreReaders = lambda: reader
        return module
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', prepare)
    core.API_SHA = 'changed'
    path = isolated / 'dashboard/plugin_api.py'
    with pytest.raises(RuntimeError, match='transient release'):
        api._GENERATIONS.replace(path)
    assert old._resume_unused_readers == [(reader, threading.current_thread())]
    errors = []
    def foreign_retry():
        try:
            api._GENERATIONS.replace(path, timeout=.1)
        except RuntimeError as error:
            errors.append(str(error))
    worker = threading.Thread(target=foreign_retry)
    worker.start()
    worker.join(3)
    assert not worker.is_alive() and errors
    assert len(releases) == 1
    assert sys.modules['_session_panel_feed_core'] is core
    assert old._successor is None and api._LOADER.handoff_pending
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', compile_module)
    _no_workers(api, monkeypatch)
    api._GENERATIONS.replace(path)
    assert releases == [threading.current_thread()] * 2
    assert old._resume_unused_readers == []
    assert old._successor is sys.modules['_session_panel_feed_core'].PROCESS_FEED
    assert old._successor.epoch == old.epoch
    assert not api._LOADER.handoff_pending


@pytest.mark.parametrize('position', [0, 1, 2])
@pytest.mark.parametrize('after_start', [False, True])
def test_launch_failure_retains_started_workers_and_recovers(isolated, monkeypatch, position, after_start):
    api, core, old = _held(isolated)
    compile_module = api._GENERATIONS.compile_module
    release_workers = threading.Event()
    entered = [threading.Event() for _ in range(3)]
    exited = [threading.Event() for _ in range(3)]
    releases = []
    class Readers:
        def release(self):
            releases.append(threading.current_thread())
    reader = Readers()
    def run(index, f, *args):
        entered[index].set()
        try:
            assert release_workers.wait(5)
        finally:
            if index == 0:
                f.readers.release()
            exited[index].set()
    def prepare(*args, **kwargs):
        module = compile_module(*args, **kwargs)
        if args[0].endswith('_api'):
            module.CoreReaders = lambda: reader
            module._run = lambda *a: run(0, *a)
            module._run_decisions = lambda *a: run(1, *a)
            module._run_board = lambda *a: run(2, *a)
        return module
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', prepare)
    names = ['session-panel-feed', 'session-panel-decisions', 'session-panel-board']
    start = threading.Thread.start
    attempted = []
    def fail_start(thread, *args, **kwargs):
        if thread.name in names:
            attempted.append(thread)
            if thread.name == names[position]:
                if after_start:
                    start(thread, *args, **kwargs)
                raise RuntimeError('launch failed')
        return start(thread, *args, **kwargs)
    monkeypatch.setattr(threading.Thread, 'start', fail_start)
    core.API_SHA = 'changed'
    path = isolated / 'dashboard/plugin_api.py'
    try:
        with pytest.raises(RuntimeError, match='launch failed'):
            api._GENERATIONS.replace(path)
        new = sys.modules['_session_panel_feed_core'].PROCESS_FEED
        assert old._successor is new and new.stopped.is_set()
        assert new.epoch == old.epoch and api._LOADER.handoff_pending
        started_count = position + int(after_start)
        for event in entered[:started_count]:
            assert event.wait(3)
        monkeypatch.setattr(threading.Thread, 'start', start)
        monkeypatch.setattr(api._GENERATIONS, 'compile_module', compile_module)
        _no_workers(api, monkeypatch)
        if started_count:
            with pytest.raises(RuntimeError, match='did not quiesce'):
                api._GENERATIONS.replace(path, timeout=.02)
            assert new._successor is None
    finally:
        release_workers.set()
        for thread in attempted:
            if thread.ident is not None:
                thread.join(3)
    api._GENERATIONS.replace(path)
    final = sys.modules['_session_panel_feed_core'].PROCESS_FEED
    assert new._successor is final and final.epoch == old.epoch
    assert all(event.is_set() for event in exited[:started_count])
    assert len(releases) == 1
    assert releases[0] is (attempted[0] if started_count else threading.current_thread())
    assert not api._LOADER.handoff_pending


def test_same_mtime_acquisition_and_coordinator_ignore_pyc(isolated):
    api = load('_handoff_dependency_bytes', isolated / 'dashboard/plugin_api.py')
    core = api._load_feed()
    capture = api.CoreReaders.snapshot_modules()
    coordinator = core.Feed._source_module()
    for leaf, before, after in (
        ('board_capture.py', b'variable_limit: int = 999', b'variable_limit: int = 998'),
        ('source_coordinator.py', b'FULL_CALL_CUSTODY = True', b'FULL_CALL_CUSTODY = None'),
    ):
        path = isolated / 'dashboard' / leaf
        py_compile.compile(str(path), doraise=True)
        stat = path.stat()
        assert before in path.read_bytes()
        path.write_bytes(path.read_bytes().replace(before, after))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    new_capture = api.CoreReaders.snapshot_modules()
    new_coordinator = core.Feed._source_module()
    assert new_capture is not capture
    assert new_capture.CaptureHints.__dataclass_fields__['variable_limit'].default == 998
    assert new_coordinator is not coordinator
    assert new_coordinator.SourceCoordinator.FULL_CALL_CUSTODY is None
