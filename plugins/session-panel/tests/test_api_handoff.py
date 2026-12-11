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
    assert api._load_feed() is core


@pytest.mark.parametrize('pruned_predecessor', [False, True])
def test_register_upgrades_cached_pre_prune_generation(isolated, monkeypatch, pruned_predecessor):
    api, core, old = _held(isolated)
    if pruned_predecessor:
        # The deployed pruned feed lacks this entry point. Cleanup must use
        # current lifecycle code, not ask the cached predecessor for the shim.
        del core._close_replaced_memo
    legacy = load('_session_panel_generation', ROOT / 'tests/fixtures/generation_pre_prune.py')
    core.API_SHA = 'pre-prune'
    api._LOADER.handoff_pending = True
    releases = []
    memo = types.SimpleNamespace(close=lambda: releases.append(('memo', threading.current_thread())))
    reader = types.SimpleNamespace(
        release=lambda: releases.append(('reader', threading.current_thread())), _describe_memo=memo)
    old._resume_unused_readers = [(reader, threading.current_thread())]
    # A retained candidate's owner must retry; foreign request threads cannot
    # discard its custody merely because it has no live producer worker.
    errors = []
    plugin = load('_handoff_pre_prune_registration', isolated / '__init__.py')
    def foreign():
        try:
            plugin.register(types.SimpleNamespace(on_unload=lambda cb: None))
        except RuntimeError as error:
            errors.append(str(error))
    worker = threading.Thread(target=foreign)
    worker.start()
    worker.join(3)
    assert not worker.is_alive() and errors
    assert not releases and old._successor is None
    _no_workers(types.SimpleNamespace(_GENERATIONS=plugin._generations()), monkeypatch)
    plugin.register(types.SimpleNamespace(on_unload=lambda cb: None))
    current = sys.modules['_session_panel_feed_core']
    assert current is not core and old._successor is current.PROCESS_FEED
    assert old.epoch == current.PROCESS_FEED.epoch
    assert releases == [('reader', threading.current_thread()), ('memo', threading.current_thread())]
    assert old._resume_unused_readers == []
    assert sys.modules['_session_panel_generation'] is not legacy
    assert not api._LOADER.handoff_pending


def test_feed_keeps_legacy_memo_cleanup_contract(isolated):
    core = load('_session_panel_compat_feed', isolated / 'dashboard/feed.py')
    calls = []
    reader = types.SimpleNamespace(_describe_memo=types.SimpleNamespace(close=lambda: calls.append(True)))
    core._close_replaced_memo(reader)
    core._close_replaced_memo(object())
    assert calls == [True]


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
    path = isolated / 'dashboard/api_bootstrap.py'
    stat = path.stat()
    py_compile.compile(str(path), doraise=True)
    source = path.read_bytes()
    assert b'EVENTS_KEPT = 40' in source
    path.write_bytes(source.replace(b'EVENTS_KEPT = 40', b'EVENTS_KEPT = 41'))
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
    path = isolated / 'dashboard/api_bootstrap.py'
    stat = path.stat()
    source = path.read_bytes()
    assert b'EVENTS_KEPT = 40' in source
    path.write_bytes(source.replace(b'EVENTS_KEPT = 40', b'EVENTS_KEPT = 42'))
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


def test_handoff_starts_successor_aurora_after_publication(isolated, monkeypatch):
    api, core, old = _held(isolated)
    compile_module = api._GENERATIONS.compile_module
    started = []
    def prepare(*args, **kwargs):
        module = compile_module(*args, **kwargs)
        if args[0].endswith('_api'):
            module.CoreReaders = lambda: types.SimpleNamespace(release=lambda: None)
            module._run = module._run_decisions = module._run_board = lambda *args: None
            def start(f):
                assert sys.modules['_session_panel_feed_core'].PROCESS_FEED is f
                assert old.stopped.is_set() and old._successor is f
                assert not module._HANDOFF_PREPARING
                started.append(f)
            module._start_aurora = start
        return module
    monkeypatch.setattr(api._GENERATIONS, 'compile_module', prepare)
    core.API_SHA = 'changed'
    successor_api = api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py')
    successor = sys.modules['_session_panel_feed_core'].PROCESS_FEED
    assert started == [successor]
    assert successor is not old and not successor.stopped.is_set()
    # Re-registering unchanged bytes must not acquire a second owner.
    assert api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py') is successor_api
    assert started == [successor]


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
    with pytest.raises(RuntimeError, match='resume preparation failed'):
        api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py')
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


def test_components_share_only_their_own_facade_globals(isolated, monkeypatch):
    first = load('_session_panel_composed_first', isolated / 'dashboard/plugin_api.py')
    second = load('_session_panel_composed_second', isolated / 'dashboard/plugin_api.py')
    for api in (first, second):
        for fn in (api.json_safe, api._run, api.changes, api.post_card_action,
                   api.CoreReaders.linked, api.CoreReaders._card):
            assert fn.__globals__ is vars(api)
            assert fn.__module__ == api.__name__
        assert api.ChangesBody.__module__ == api.__name__
        assert api.BoardChanges.__module__ == api.__name__
    assert first._DECISION_LIMITERS is not second._DECISION_LIMITERS
    assert first._AURORA_ASKS_CACHE is not second._AURORA_ASKS_CACHE
    monkeypatch.setattr(first, 'FEED_ID', 'patched-feed')
    assert first.push_payload({})['feed'] == 'patched-feed'
    assert second.push_payload({})['feed'] != 'patched-feed'
    monkeypatch.setattr(first, '_slim_task_row', lambda row: {'patched': True})
    assert first._calm([{}]) == [{'patched': True}]
    assert second._calm([{}]) == [{}]
    class Readers(first.CoreReaders):
        _MAX_CARD_EVENTS = 1
    assert len(Readers._cp_card_events([{'id': 1}, {'id': 2}])) == 1


def test_late_component_syntax_failure_precedes_all_side_effects(isolated):
    core = types.SimpleNamespace(RESTART=object(), API_SHA='held')
    sys.modules['_session_panel_feed_core'] = core
    path = isolated / 'dashboard/api_working_session.py'
    path.write_text(path.read_text() + '\ndef broken(:\n')
    with pytest.raises(SyntaxError):
        load('_session_panel_broken_component', isolated / 'dashboard/plugin_api.py')
    assert core.API_SHA == 'held'
    assert '_session_panel_feed_loader' not in sys.modules


@pytest.mark.parametrize('failure', ['syntax', 'runtime'])
def test_component_candidate_failure_and_corrected_retry(isolated, monkeypatch, failure):
    api, core, old = _held(isolated)
    restart, digest = core.RESTART, core.API_SHA
    path = isolated / 'dashboard/api_serialization.py'
    source = path.read_text()
    path.write_text(source + ('\ndef broken(:\n' if failure == 'syntax'
                             else '\nraise RuntimeError("component failed")\n'))
    with pytest.raises((SyntaxError, RuntimeError)):
        api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py')
    assert sys.modules['_session_panel_feed_core'] is core
    assert core.RESTART is restart and core.API_SHA == digest
    assert core.PROCESS_FEED is old and old._successor is None
    assert api._LOADER.handoff_pending
    assert api.feed() is old
    path.write_text(source)
    _no_workers(api, monkeypatch)
    api._GENERATIONS.replace(isolated / 'dashboard/plugin_api.py')
    successor = sys.modules['_session_panel_feed_core'].PROCESS_FEED
    assert old._successor is successor and successor.epoch == old.epoch
    assert not api._LOADER.handoff_pending
