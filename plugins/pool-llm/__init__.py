"""pool-llm: Hermes subscription account pool for scripts/evals (bin/hermes-pool-llm) + credit-error hooks."""
from __future__ import annotations

if __package__:
    from . import hooks
else:  # pytest imports a hyphenated plugin dir without a parent package
    import importlib.util
    import os
    import sys
    import sys as _hermes_sys, threading as _hermes_threading
    _key = "pool_llm_plugin_hooks"
    hooks = _hermes_sys.modules.get(_key)
    if hooks is None or getattr(hooks, "_hermes_loading", False):
        with _hermes_sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            hooks = _hermes_sys.modules.get(_key)
            if hooks is None or getattr(hooks, "_hermes_loading", False):
                _spec = importlib.util.spec_from_file_location(_key, os.path.join(os.path.dirname(__file__), "hooks.py"))
                _mod = importlib.util.module_from_spec(_spec)
                _mod._hermes_loading = True
                _prev_mod = _hermes_sys.modules.get(_spec.name)
                _hermes_sys.modules[_spec.name] = _mod
                try:
                    _spec.loader.exec_module(_mod)
                except BaseException:
                    if _prev_mod is None:
                        _hermes_sys.modules.pop(_spec.name, None)
                    else:
                        _hermes_sys.modules[_spec.name] = _prev_mod
                    raise
                finally:
                    _mod.__dict__.pop('_hermes_loading', None)
                hooks = _mod


def register(ctx) -> None:
    hooks.register(ctx)
