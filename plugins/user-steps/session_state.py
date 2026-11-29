"""Canonical read-only request adapter for the core SessionState collector."""
from pathlib import Path


def _api():
    # Share the production API loader and its fenced decision/outbox path.
    try:
        from .dashboard import plugin_api
    except ImportError:
        import importlib.util
        import sys
        key = 'user_steps_session_state_api'
        plugin_api = sys.modules.get(key)
        if plugin_api is None:  # load once per process, not on every collector read
            spec = importlib.util.spec_from_file_location(
                key, Path(__file__).parent / 'dashboard' / 'plugin_api.py')
            plugin_api = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(plugin_api)
            plugin_api = sys.modules.setdefault(key, plugin_api)
    return plugin_api


def read_requests(context):
    return _api().panel_requests(context['home'], context['tip'], context['lineage'], reconcile=False)


def read_inventory(context):
    api = _api()
    return api._load('session_state_inventory').read(api, context)


def register(ctx):
    try:
        from hermes_session_state_requests import register_request_provider
    except ImportError:  # older cores retain the existing panel path
        return
    import inspect
    coverage = ({'inventory_reader': read_inventory}
                if 'inventory_reader' in inspect.signature(register_request_provider).parameters else {})
    disposals = [register_request_provider('user-steps', read_requests, **coverage)]
    try:
        from hermes_session_state_actions import register_answer_handler, ActionRefused
    except ImportError:  # request-only older core
        register_answer_handler = None
    if register_answer_handler is not None:
        from threading import Lock
        lock, routers = Lock(), []

        def answer(request):
            with lock:
                if not routers:
                    routers.append(_api().create_router())
                router = routers[0]
            try:
                return router.session_state_answer(request)
            except ValueError as exc:
                if not hasattr(exc, 'status'):
                    raise
                raise ActionRefused('answer_refused', str(exc), exc.status) from exc
            except _api().HTTPException as exc:
                raise ActionRefused('answer_refused', str(exc.detail), exc.status_code) from exc

        def close():
            with lock:
                if routers:
                    routers.pop().stop_session_state_delivery()

        disposals += [register_answer_handler(answer), close]
    on_unload = getattr(ctx, 'on_unload', None)
    if callable(on_unload):
        for dispose in disposals:
            on_unload(dispose)
