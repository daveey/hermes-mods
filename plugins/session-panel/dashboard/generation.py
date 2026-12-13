"""Process-local producer admission and transactional replacement.

The mounted ASGI router is deliberately not reloaded. Its saved lifecycle entries
use this custody ledger; HTTP readers keep the last committed publication.
"""
import hashlib
import importlib.util
from pathlib import Path
import sys
import threading
import time
import types

KEY = '_session_panel_feed_core'


def _close_replaced_memo(readers):
    # The cached predecessor can be the pruned version with no helper at all.
    # Cleanup belongs to this lifecycle, never to that predecessor's interface.
    memo = getattr(readers, '__dict__', {}).get('_describe_memo')
    if memo is not None:
        memo.close()


def state():
    loader = sys.modules.setdefault('_session_panel_feed_loader', types.ModuleType('_session_panel_feed_loader'))
    loader.__dict__.setdefault('admission_lock', threading.RLock())
    loader.__dict__.setdefault('handoff_lock', threading.RLock())
    loader.__dict__.setdefault('admissions', set())
    return loader


def digest(path):
    root = Path(path).parent
    h = hashlib.sha256()
    model = root.parent / 'model.py'
    for file in sorted(root.glob('*.py')) + [model, *sorted(model.parent.glob('model_*.py'))]:
        h.update(file.name.encode())
        h.update(file.read_bytes())
    return h.hexdigest()


def compile_module(name, path, **values):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    module.__dict__.update(values)
    sys.modules[name] = module
    try:
        exec(compile(Path(path).read_bytes(), str(path), 'exec'), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def invoke(token, name, fn, args, kwargs):
    loader = state()
    with loader.admission_lock:
        if getattr(loader, 'handoff_pending', False):
            if name in ('feed', 'start_publication'):
                return getattr(sys.modules.get(KEY), 'PROCESS_FEED', None) if name == 'feed' else None
            raise RuntimeError('panel producer handoff in progress')
        active = getattr(loader, 'active_api', None)
        if active is not None and token is not active._API_TOKEN:
            fn = getattr(active, name)
        released = threading.Event()
        loader.admissions.add(released)
    try:
        return fn(*args, **kwargs)
    finally:
        with loader.admission_lock:
            loader.admissions.discard(released)
            released.set()


def replace(path, timeout=25.0):
    """Transactional reload of feed + plugin_api; failures retain old authority."""
    loader = state()
    with loader.handoff_lock:
        old = sys.modules.get(KEY)
        if old is None:
            with loader.admission_lock:
                loader.handoff_pending = False
            return None  # a plugin in a non-serving process starts nothing
        active = getattr(loader, 'active_api', None)
        namespace = getattr(getattr(old, 'RESTART', None), '__globals__', {})
        old_api = active or sys.modules.get(namespace.get('__name__'))
        if old_api is None:
            raise RuntimeError('panel predecessor has no producer custody API')
        current_digest = digest(path)
        if (not getattr(loader, 'handoff_pending', False)
                and getattr(old, 'API_SHA', None) == current_digest):
            return old_api
        end = time.monotonic() + timeout
        with loader.admission_lock:
            loader.handoff_pending = True
            admissions = tuple(loader.admissions)
            if not hasattr(old_api, '_API_TOKEN'):
                # Fence pre-admission bytecode BEFORE compiling anything. Its
                # saved _load_feed otherwise hot-loads and activates feed.py.
                old_api._LOADER = _RetiredLoader(loader)
                old_api._load_feed = lambda: sys.modules[KEY]
        for released in admissions:
            if not released.wait(max(0., end - time.monotonic())):
                raise RuntimeError('panel producer admission did not drain')
        # An already-entered legacy loader may still be publishing a feed
        # module. Its name is now fenced; settle that last call before capture.
        if not loader.lock.acquire(timeout=max(0., end - time.monotonic())):
            raise RuntimeError('panel legacy loader did not drain')
        try:
            old = sys.modules[KEY]
        finally:
            loader.lock.release()
        previous = _current_feed(old, end)
        if previous is not None:
            _cleanup_retained_readers(previous, old, end)
        if previous is not None and not old_api._quiesce(previous, timeout=max(0., end - time.monotonic())):
            raise RuntimeError('panel producer did not quiesce; handoff refused')
        index = getattr(loader, 'generation', 0) + 1
        name = f'_session_panel_candidate_{index}'
        core = api = None
        readers = successor = None
        try:
            core = compile_module(name + '_feed', Path(path).with_name('feed.py'))
            core.PROCESS_LOCK = old.PROCESS_LOCK
            api = compile_module(name + '_api', path, _HANDOFF_PREPARING=True, _PREPARED_CORE=core)
            successor = None
            if previous is not None:
                readers = api.CoreReaders()
                successor = core.Feed(readers, emit=api._emit)
                # Allocate launch resources before resume's irrevocable publication.
                successor._feed_thread = threading.Thread(target=api._run, args=(successor,),
                                                         name='session-panel-feed', daemon=True)
                successor._decision_thread = threading.Thread(target=api._run_decisions, args=(successor,),
                                                             name='session-panel-decisions', daemon=True)
                successor._board_thread = threading.Thread(target=api._run_board, args=(successor, core.BoardLane),
                                                          name='session-panel-board', daemon=True)
                successor._board_service_required = True
                successor.resume(previous, publish=False)
            core.PROCESS_FEED = successor
            core.RESTART = api.feed
            core.API_SHA = current_digest
            # No fallible preparation follows resume. Publish all entry/readers
            # behind the same admission lock before lifting the fence.
            with loader.admission_lock, old.PROCESS_LOCK:
                if successor is not None:
                    successor.commit_resume(previous)
                api._HANDOFF_PREPARING = False
                loader.active_api = api
                loader.generation = index
                sys.modules[KEY] = core
                if not hasattr(old_api, '_API_TOKEN'):
                    old_api.feed = api.feed
            if successor is not None:
                try:
                    successor._feed_thread.start()
                    successor._decision_thread.start()
                    successor._board_thread.start()
                    # replace() launches workers directly, bypassing feed()'s
                    # startup path. Transfer the push owner to this generation too.
                    api._start_aurora(successor)
                except BaseException:
                    # Thread creation failure is not a reason to reset the epoch
                    # or revive predecessor authority. Retain committed custody.
                    with loader.admission_lock:
                        loader.handoff_pending = True
                    successor.stopped.set()
                    for attr in ('_feed_thread', '_decision_thread', '_board_thread'):
                        thread = getattr(successor, attr)
                        if thread.ident is None:
                            setattr(successor, attr, None)
                    if successor._feed_thread is None and successor.readers is readers:
                        successor.__dict__.setdefault('_resume_unused_readers', []).append(
                            (readers, threading.current_thread()))
                        _cleanup_retained_readers(successor, core, end)
                    raise
            with loader.admission_lock:
                loader.handoff_pending = False
            return api
        except BaseException:
            if sys.modules.get(KEY) is old:
                if readers is not None and (successor is None or successor.readers is readers):
                    pending = previous.__dict__.setdefault('_resume_unused_readers', [])
                    if not any(owned is readers for owned, _ in pending):
                        custody = (readers, threading.current_thread())
                        pending.append(custody)
                        getattr(readers, 'retire', readers.release)()
                        _close_replaced_memo(readers)
                        pending.remove(custody)
                for suffix in ('_feed', '_api'):
                    sys.modules.pop(name + suffix, None)
            raise


def _cleanup_retained_readers(previous, core, end):
    """Retry failed preparation cleanup only on its actual owning thread."""
    if not getattr(previous, '_resume_unused_readers', ()):
        return
    if not previous.compute_lock.acquire(timeout=max(0., end - time.monotonic())):
        raise RuntimeError('panel retained reader cleanup did not drain')
    try:
        if not previous.lock.acquire(timeout=max(0., end - time.monotonic())):
            raise RuntimeError('panel retained reader cleanup did not drain')
        try:
            pending = getattr(previous, '_resume_unused_readers', [])
            while pending:
                reader, owner = pending[0]
                if owner is not threading.current_thread():
                    raise RuntimeError('failed resume reader still belongs to another thread')
                getattr(reader, 'retire', reader.release)()
                _close_replaced_memo(reader)
                pending.pop(0)
        finally:
            previous.lock.release()
    finally:
        previous.compute_lock.release()


def unload(token, stop):
    loader = state()
    with loader.handoff_lock:
        if getattr(loader, 'registration_token', None) is not token:
            return
        end = time.monotonic() + 25.0
        with loader.admission_lock:
            loader.handoff_pending = True
            admissions = tuple(loader.admissions)
        for released in admissions:
            if not released.wait(max(0., end - time.monotonic())):
                raise RuntimeError('panel producer admission did not drain on unload')
        core = sys.modules.get(KEY)
        previous = _current_feed(core, end) if core is not None else None
        if previous is not None:
            namespace = core.RESTART.__globals__
            api = getattr(loader, 'active_api', None) or sys.modules[namespace['__name__']]
            if not api._quiesce(previous, timeout=max(0., end - time.monotonic())):
                raise RuntimeError('panel producer did not quiesce on unload')


class _RetiredLoader:
    def __init__(self, loader):
        self._loader = loader

    def __getattr__(self, name):
        return getattr(self._loader, name)


def _current_feed(core, end):
    if not core.PROCESS_LOCK.acquire(timeout=max(0., end - time.monotonic())):
        raise RuntimeError('panel startup did not drain')
    try:
        return core.PROCESS_FEED
    finally:
        core.PROCESS_LOCK.release()
