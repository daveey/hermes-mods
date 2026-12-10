"""Backward-compatible facade for the Inbox/repoptimizer bridge.

Implementation lives in focused sibling modules. All bridge functions retain
this module's globals: callers historically patch private helpers and replace
cache state here, and each path-based load must own independent locks/caches.
"""
from __future__ import annotations


def _install_components(namespace):
    import importlib.util
    from pathlib import Path
    from types import FunctionType

    # Load fresh component instances, not process-wide import singletons. The
    # dashboard loads this facade by arbitrary names and without a package.
    for component in (
        "runtime", "telemetry", "repositories", "health", "saturation",
        "portfolio", "views", "controls", "specs", "proposals",
    ):
        path = Path(__file__).with_name(f"repopt_bridge_{component}.py")
        spec = importlib.util.spec_from_file_location(f"{__name__}_{component}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load bridge component {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for name, value in vars(module).items():
            if name.startswith("__"):
                continue
            if isinstance(value, FunctionType) and value.__globals__ is vars(module):
                bound = FunctionType(value.__code__, namespace, value.__name__,
                                     value.__defaults__, value.__closure__)
                bound.__dict__.update(value.__dict__)
                bound.__kwdefaults__ = value.__kwdefaults__
                bound.__annotations__ = value.__annotations__
                bound.__qualname__ = value.__qualname__
                bound.__module__ = __name__
                value = bound
            namespace[name] = value


_install_components(globals())
del _install_components
