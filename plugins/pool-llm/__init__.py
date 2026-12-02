"""pool-llm: Hermes subscription account pool for scripts/evals (bin/hermes-pool-llm) + credit-error hooks."""
from __future__ import annotations

if __package__:
    from . import hooks
else:  # pytest imports a hyphenated plugin dir without a parent package
    import importlib.util
    import os
    import sys
    _key = "pool_llm_plugin_hooks"
    _spec = importlib.util.spec_from_file_location(_key, os.path.join(os.path.dirname(__file__), "hooks.py"))
    hooks = importlib.util.module_from_spec(_spec)
    import sys as _hermes_sys, threading as _hermes_threading
    with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
        hooks._hermes_loading = True
        _prev_mod = _hermes_sys.modules.get(_spec.name)
        _hermes_sys.modules[_spec.name] = hooks
        try:
            _spec.loader.exec_module(hooks)
        except BaseException:
            if _prev_mod is None:
                _hermes_sys.modules.pop(_spec.name, None)
            else:
                _hermes_sys.modules[_spec.name] = _prev_mod
            raise
        finally:
            hooks.__dict__.pop('_hermes_loading', None)
    hooks = sys.modules.setdefault(_key, hooks)


def register(ctx) -> None:
    hooks.register(ctx)
