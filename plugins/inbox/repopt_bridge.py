"""Backward-compatible facade for the Inbox/repoptimizer bridge.

Implementation lives in focused sibling modules (including Lane Chat contracts). All bridge functions retain
this module's globals: callers historically patch private helpers and replace
cache state here, and each path-based load must own independent locks/caches.
"""
from __future__ import annotations


def _install_components(namespace):
    import importlib.util
    import sys
    import uuid
    from pathlib import Path
    from types import FunctionType

    # Load fresh component instances, not process-wide import singletons. The
    # dashboard loads this facade by arbitrary names and without a package.
    for component in (
        "runtime", "telemetry", "repositories", "health",
        "portfolio", "views", "controls", "specs", "proposals",
    ):
        path = Path(__file__).with_name(f"repopt_bridge_{component}.py")
        spec = importlib.util.spec_from_file_location(
            f"{__name__}_{component}_{uuid.uuid4().hex}", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load bridge component {path}")
        module = importlib.util.module_from_spec(spec)
        # Register during execution for import-time introspection, without
        # retaining duplicate component caches or clobbering concurrent loads.
        sys.modules[spec.name] = module
        try:
            # The dashboard watches nanosecond mtimes. Timestamp-based pyc
            # validation only sees whole seconds and size, so execute source.
            exec(compile(path.read_bytes(), str(path), "exec"), vars(module))
        finally:
            sys.modules.pop(spec.name, None)
        namespace.setdefault("__annotations__", {}).update(
            getattr(module, "__annotations__", {}))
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


def get_lane_policy(hermes_home, lane=None):
    if lane is None:
        cfg = _cp_config(hermes_home)
        path = "/v1/lanes/policy/schema"
        if cfg is None:
            raise RuntimeError("Aurora Control Plane is not configured")
    else:
        cfg, path = _lane_controls()._connection(_controls_bridge(), hermes_home, lane)
        path += "/policy"
    return _cp_request(*cfg, "GET", path, timeout=20.0)


def update_lane_role_policy(hermes_home, lane, payload):
    """Compatibility preset route using CP-owned policy validation."""
    lane_name = str(lane or "").strip()
    with _key_lock(_LANE_CONTROL_LOCKS, str(hermes_home) + ":roles:" + lane_name):
        return _lane_controls().role_frequency(_controls_bridge(), hermes_home, lane_name, payload)


def update_lane_governor(hermes_home, lane, payload):
    """Compatibility endpoint: policy cap clearing and lifecycle pause/resume only."""
    lane_name = str(lane or "").strip()
    with _key_lock(_LANE_CONTROL_LOCKS, str(hermes_home) + ":governor:" + lane_name):
        return _lane_controls().governor(_controls_bridge(), hermes_home, lane_name, payload)
