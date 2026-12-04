"""session-panel (backend half): no hooks or tools. The feed lives in dashboard/ (plugin_api.py routes, feed.py)."""
import sys
import importlib.util
import hashlib
import threading
from pathlib import Path


def _generations():
    key = '_session_panel_generation'
    path = Path(__file__).parent / 'dashboard/generation.py'
    source = path.read_bytes()
    digest = hashlib.sha256(source).hexdigest()
    # The pre-prune module was cached forever. Its replace() still calls the
    # removed facts API even after the producer changes. Keep the shared custody
    # ledger, but compile current lifecycle code before the next handoff.
    old = sys.modules.get(key)
    lock = old.state().handoff_lock if old is not None else sys.__dict__.setdefault(
        '_session_panel_generation_load_lock', threading.RLock())
    with lock:
        old = sys.modules.get(key)
        if old is not None and getattr(old, '_SOURCE_SHA', None) == digest:
            return old
        spec = importlib.util.spec_from_file_location(key, path)
        module = importlib.util.module_from_spec(spec)
        # Publish only after compilation; failure retains the predecessor.
        exec(compile(source, str(path), 'exec'), module.__dict__)
        module._SOURCE_SHA = digest
        sys.modules[key] = module
        return module


def register(ctx) -> None:
    generations = _generations()
    with generations.state().handoff_lock:
        generations.replace(Path(__file__).parent / 'dashboard/plugin_api.py')
        token = object()
        generations.state().registration_token = token
        on_unload = getattr(ctx, 'on_unload', None)
        if callable(on_unload):
            on_unload(lambda: generations.unload(token, stop))
        restart_after_reload()


def restart_after_reload() -> None:
    """A reload (unload, then register again) in a process whose feed ran: resume it now, off this thread (the resume
    waits for the stopped feed's in-flight push). Desktops keep their live window instead of lapsing until their
    next catch-up. A process that never served the feed starts nothing here."""
    core = sys.modules.get('_session_panel_feed_core')
    f, restart = getattr(core, 'PROCESS_FEED', None), getattr(core, 'RESTART', None)
    if f is None or not f.stopped.is_set() or not callable(restart):
        return
    import threading
    threading.Thread(target=restart, name='session-panel-feed-resume', daemon=True).start()


def stop() -> None:
    core = sys.modules.get('_session_panel_feed_core')
    f = getattr(core, 'PROCESS_FEED', None)
    if f is not None:
        f.stopped.set()
