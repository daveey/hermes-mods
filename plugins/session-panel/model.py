"""PanelModel v1 compatibility facade.

Implementation lives in the cohesive model_* modules. Each load creates a fresh
reducer generation, including mutable constants and sibling dependencies. The
facade retains the historical namespace (including private test imports) and
function-global lookup semantics used by feed._model and fixture overrides.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import threading as _threading
from types import FunctionType as _FunctionType

def _load_panel_part(mod_name: str, filename: str):
    import threading as _hermes_threading
    with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
        spec = importlib.util.spec_from_file_location(mod_name, Path(__file__).with_name(filename))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        mod._hermes_loading = True
        prev = sys.modules.get(spec.name)
        sys.modules[spec.name] = mod
        try:
            # New model parts must follow feed._model's source-byte freshness,
            # not timestamp/size based .pyc reuse during a rolling reload.
            compiler = globals().get('_model_part_code')
            source = Path(spec.origin).read_bytes()
            code = (compiler(source, spec.origin) if compiler is not None
                    else compile(source, spec.origin, 'exec'))
            exec(code, mod.__dict__)
        except BaseException:
            if prev is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = prev
            raise
        finally:
            mod.__dict__.pop('_hermes_loading', None)
    return mod


def _populate_model(namespace):
    # Sibling modules use explicit acyclic imports. Hold the same loader lock
    # across the whole generation so concurrent facades cannot mix dependencies.
    with sys.__dict__.setdefault('_hermes_mods_load_lock', _threading.RLock()):
        parts = []
        parts.append(_load_panel_part('_panel_model_common', 'model_common.py'))
        parts.append(_load_panel_part('_panel_model_waits', 'model_waits.py'))
        parts.append(_load_panel_part('_panel_model_cards', 'model_cards.py'))
        parts.append(_load_panel_part('_panel_model_attention', 'model_attention.py'))
        parts.append(_load_panel_part('_panel_model_asks', 'model_asks.py'))
        parts.append(_load_panel_part('_panel_model_diagnostics', 'model_diagnostics.py'))
        parts.append(_load_panel_part('_panel_model_blockers', 'model_blockers.py'))
        parts.append(_load_panel_part('_panel_model_reducer', 'model_reducer.py'))
        for part in parts:
            namespace.update({name: value for name, value in vars(part).items()
                              if not name.startswith('__')})
        # Re-home only functions defined by the extracted modules, not imported
        # sibling helpers. This preserves model.diagnostic/observation/_brief
        # overrides, function metadata and fresh per-facade globals exactly as
        # before the split; no mutable module state is shared across generations.
        for name, value in tuple(namespace.items()):
            if isinstance(value, _FunctionType) and value.__module__ in {p.__name__ for p in parts}:
                function = _FunctionType(value.__code__, namespace, value.__name__,
                                         value.__defaults__, value.__closure__)
                function.__kwdefaults__ = value.__kwdefaults__
                function.__annotations__ = value.__annotations__
                function.__dict__.update(value.__dict__)
                function.__qualname__ = value.__qualname__
                function.__module__ = namespace['__name__']
                namespace[name] = function


_populate_model(globals())
del _populate_model
