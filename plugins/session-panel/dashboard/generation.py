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


def state():
    loader = sys.modules.setdefault('_session_panel_feed_loader', types.ModuleType('_session_panel_feed_loader'))
    loader.__dict__.setdefault('admission_lock', threading.RLock())
    loader.__dict__.setdefault('handoff_lock', threading.RLock())
    loader.__dict__.setdefault('admissions', set())
    return loader


def digest(path):
    root = Path(path).parent
    h = hashlib.sha256()
    for file in sorted(root.glob('*.py')) + [root.parent / 'model.py']:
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
            if name in ('feed', 'start_publication', '_facts_mode_changed', 'register_snapshot_readers'):
                return getattr(sys.modules.get(KEY), 'PROCESS_FEED', None) if name == 'feed' else None
            raise RuntimeError('panel producer handoff in progress')
        active = getattr(loader, 'active_api', None)
        if active is not None and token is not active._API_TOKEN:
            if name in ('stop_facts', '_facts_mode_changed', 'install_facts', 'register_snapshot_readers'):
                return None  # a saved teardown/callback cannot own a replacement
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
    """Fence before any saved INSTALL_FACTS; failures retain old authority."""
    loader = state()
    with loader.handoff_lock:
        old = sys.modules.get(KEY)
        if old is None:
            with loader.admission_lock:
                loader.handoff_pending = False
                loader.facts_transition_pending = False
                loader.facts_unloading = False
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
            loader.facts_transition_pending = True
            loader.facts_unloading = True
            loader.facts_mount = None
            admissions = tuple(loader.admissions)
            if not hasattr(old_api, '_API_TOKEN'):
                # Fence pre-admission bytecode BEFORE compiling anything. Its
                # saved _load_feed otherwise hot-loads and activates feed.py.
                old_api._LOADER = _RetiredLoader(loader)
                old_api._load_feed = lambda: sys.modules[KEY]
                old_api._install_facts = lambda *a, **k: None
                old_api._stop_facts = lambda *a, **k: None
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
        # Stop readiness admission before draining its possible full() call.
        registration = getattr(loader, 'facts_registration', None)
        loader.facts_binding_token = None
        _fence_readiness(registration)
        if previous is not None:
            _cleanup_retained_readers(previous, old, end)
        if previous is not None and not old_api._quiesce(previous, timeout=max(0., end - time.monotonic())):
            raise RuntimeError('panel producer did not quiesce; handoff refused')
        if registration is not None:
            _close_bounded(loader, registration, end)
            loader.facts_registration = None
        adapter = getattr(previous, '_fact_subscription', None)
        if adapter is not None:
            _close_bounded(loader, adapter, end)
        index = getattr(loader, 'generation', 0) + 1
        name = f'_session_panel_candidate_{index}'
        core = api = None
        readers = successor = None
        try:
            core = compile_module(name + '_feed', Path(path).with_name('feed.py'))
            core.PROCESS_LOCK = old.PROCESS_LOCK
            api = compile_module(name + '_api', path, _HANDOFF_PREPARING=True, _PREPARED_CORE=core)
            core.SNAPSHOT_READER_FACTORY = api.CoreReaders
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
            core.RESTART, core.INSTALL_FACTS, core.STOP_FACTS = api.feed, api.install_facts, api.stop_facts
            core.API_SHA = current_digest
            # No fallible preparation follows resume. Publish all entry/readers
            # behind the same admission lock before lifting the fence.
            with loader.admission_lock, old.PROCESS_LOCK:
                if successor is not None:
                    successor.commit_resume(previous)
                api._HANDOFF_PREPARING = False
                loader.active_api = api
                loader.snapshot_reader_factory = api.CoreReaders
                loader.generation = index
                loader.facts_mode = 'legacy'
                loader.facts_generation = -1
                sys.modules[KEY] = core
                if not hasattr(old_api, '_API_TOKEN'):
                    old_api.feed = api.feed
            if successor is not None:
                try:
                    successor._feed_thread.start()
                    successor._decision_thread.start()
                    successor._board_thread.start()
                except BaseException:
                    # Thread creation failure is not a reason to reset the epoch
                    # or revive predecessor authority. Retain committed custody.
                    with loader.admission_lock:
                        loader.handoff_pending = True
                    successor.stopped.set()
                    # start() may raise after successfully launching a worker.
                    # ident survives worker exit; is_alive() alone would discard
                    # completed workers too. Only remove proven unstarted handles
                    # here, while handoff_lock excludes every later launch/retry.
                    for attr in ('_feed_thread', '_decision_thread', '_board_thread'):
                        thread = getattr(successor, attr)
                        if thread.ident is None:
                            setattr(successor, attr, None)
                    if successor._feed_thread is None and successor.readers is readers:
                        # No feed worker took this reader. Its creating thread
                        # still owes cleanup, even though publication committed.
                        successor.__dict__.setdefault('_resume_unused_readers', []).append(
                            (readers, threading.current_thread()))
                        _cleanup_retained_readers(successor, core, end)
                    raise
            with loader.admission_lock:
                loader.handoff_pending = False
                loader.facts_transition_pending = False
                loader.facts_unloading = False
            return api
        except BaseException:
            if sys.modules.get(KEY) is old:
                if readers is not None and (successor is None or successor.readers is readers):
                    pending = previous.__dict__.setdefault('_resume_unused_readers', [])
                    if not any(owned is readers for owned, _ in pending):
                        custody = (readers, threading.current_thread())
                        pending.append(custody)
                        readers.release()
                        core._close_replaced_memo(readers)
                        pending.remove(custody)
                for suffix in ('_feed', '_api'):
                    sys.modules.pop(name + suffix, None)
            raise


def _cleanup_retained_readers(previous, core, end):
    """Retry failed preparation cleanup only on its actual owning thread.

    Quiescence must keep rejecting unresolved custody, so perform this explicit
    cleanup before that gate, not inside it or after candidate construction.
    A release/memo failure leaves the exact entry for the next owning retry.
    """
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
                reader.release()
                core._close_replaced_memo(reader)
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
            loader.facts_unloading = True
            loader.facts_transition_pending = True
            loader.facts_binding_token = None
            loader.facts_mount = None
            admissions = tuple(loader.admissions)
        for released in admissions:
            if not released.wait(max(0., end - time.monotonic())):
                raise RuntimeError('panel producer admission did not drain on unload')
        core = sys.modules.get(KEY)
        registration = getattr(loader, 'facts_registration', None)
        _fence_readiness(registration)
        previous = _current_feed(core, end) if core is not None else None
        if previous is not None:
            namespace = core.RESTART.__globals__
            api = getattr(loader, 'active_api', None) or sys.modules[namespace['__name__']]
            if not api._quiesce(previous, timeout=max(0., end - time.monotonic())):
                raise RuntimeError('panel producer did not quiesce on unload')
            adapter = getattr(previous, '_fact_subscription', None)
            if adapter is not None:
                _close_bounded(loader, adapter, end)
        if registration is not None:
            _close_bounded(loader, registration, end)
            loader.facts_registration = None
        sys.modules.pop('_session_panel_facts_binding', None)
        # Fence stays raised until successful registration. Saved starts and
        # INSTALL_FACTS are not permission to revive a disabled producer.


def _fence_readiness(registration):
    for name in ('stopped', 'wake'):
        event = getattr(registration, name, None)
        if event is not None:
            event.set()


class _RetiredLoader:
    facts_unloading = True
    facts_transition_pending = True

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


def _close_bounded(loader, registration, end):
    # A close may wait for a full read or invoke a core callback. Timeout retains
    # this exact worker; a retry never starts a second close beside it.
    closes = loader.__dict__.setdefault('handoff_closes', {})
    key = id(registration)
    if key in closes:
        _, released, errors, worker = closes[key]
        # Thread.start can raise after OS launch but before ident is published.
        # Only explicit target revocation or an exited failed attempt permits
        # retry. Legacy attempts without a revocation token retain custody.
        revoked = getattr(worker, '_panel_close_revoked', None)
        if released.is_set() and errors:
            worker.join(max(0., end - time.monotonic()))
        if (revoked is not None and revoked.is_set()) or (released.is_set() and errors and not worker.is_alive()):
            del closes[key]
    if key not in closes:
        released, errors = threading.Event(), []
        admission = threading.Lock()
        entered, revoked = threading.Event(), threading.Event()
        def close():
            # Serialize target admission with interrupted-start recovery. A
            # delayed bootstrap can still run, but a revoked target is inert.
            with admission:
                if revoked.is_set():
                    return
                entered.set()
            try:
                registration.close()
            except BaseException as error:
                errors.append(error)
            finally:
                released.set()
        worker = threading.Thread(target=close, name='session-panel-close', daemon=True)
        worker._panel_close_revoked = revoked
        closes[key] = (registration, released, errors, worker)
        try:
            worker.start()
        except BaseException:
            with admission:
                if not entered.is_set():
                    revoked.set()
            raise
    _, released, errors, worker = closes[key]
    if not released.wait(max(0., end - time.monotonic())):
        raise RuntimeError('panel readiness close did not drain')
    if errors:
        raise RuntimeError('panel readiness close failed') from errors[0]
    del closes[key]
