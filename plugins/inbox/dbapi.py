"""Compatibility exports from the shared Control Plane DB-API bridge."""
import importlib.util
from pathlib import Path

# Resolve symlinked plugin directories back to their common repository parent.
# No sys.path/sys.argv mutation, plugin activation, or partially published module.
_spec = importlib.util.spec_from_file_location(
    __name__ + "_shared", Path(__file__).resolve().parents[1] / "pg_bridge.py",
)
if _spec is None or _spec.loader is None:
    raise ImportError("Cannot load shared CP bridge")
_bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bridge)
class CPPostgresConnection(_bridge.CPPostgresConnection):
    def __init__(self, base_url, token, schema="inbox", *, read_only=False, timeout=30.0):
        super().__init__(base_url, token, schema, read_only=read_only, timeout=timeout)

PGCursor = _bridge.PGCursor
PGRow = _bridge.PGRow

