"""Stdlib DB-API transport for this plugin's restricted CP schema.
No backend selection or retired-plugin imports; schema/config supplied by pg_bridge.
Implementation lives in ../pg_dbapi.py; this shim binds the plugin-local error types.
"""
from __future__ import annotations
import importlib.util as _ilu
import sys as _sys
import urllib.request  # noqa: F401  tests intercept module.urllib.request.urlopen
from pathlib import Path as _Path

_errors_path = _Path(__file__).with_name("mods_db_errors.py")
_errors_name = "_hermes_storage_errors_" + str(_errors_path.resolve())
storage = _sys.modules.get(_errors_name)
if storage is None:
    _spec = _ilu.spec_from_file_location(_errors_name, _errors_path)
    if _spec is None or _spec.loader is None:
        raise ImportError("cannot load database error types")
    storage = _ilu.module_from_spec(_spec)
    _sys.modules[_errors_name] = storage
    try:
        _spec.loader.exec_module(storage)
    except BaseException:
        _sys.modules.pop(_errors_name, None)
        raise

_impl_path = _Path(__file__).resolve().parents[1] / "pg_dbapi.py"
_impl_name = "_pg_dbapi_impl_" + str(_errors_path.resolve())
_impl_spec = _ilu.spec_from_file_location(_impl_name, _impl_path)
if _impl_spec is None or _impl_spec.loader is None:
    raise ImportError("cannot load shared PG DB-API adapter")
_impl = _ilu.module_from_spec(_impl_spec)
_impl.storage = storage
_sys.modules[_impl_name] = _impl
try:
    _impl_spec.loader.exec_module(_impl)
except BaseException:
    _sys.modules.pop(_impl_name, None)
    raise
PGRow, PGCursor, CPPostgresConnection = _impl.PGRow, _impl.PGCursor, _impl.CPPostgresConnection
