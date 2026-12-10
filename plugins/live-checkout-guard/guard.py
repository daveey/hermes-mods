"""Compatibility facade for the standalone live-checkout decision engine.

Decision sources share this module's namespace deliberately: historical callers
import private helpers and monkeypatch guard globals. Ordinary from-import
re-exports would silently sever those bindings. Compile the cohesive sources
without an import/pyc cache so each load builds one fresh decision generation.
This module has no Hermes dependencies and can still be loaded by file path.
"""
from pathlib import Path as _SourcePath

_DECISION_SOURCES = (
    "_guard_paths.py",
    "_guard_heredocs.py",
    "_guard_lex.py",
    "_guard_git.py",
    "_guard_shell.py",
    "_guard_update.py",
    "_guard_python.py",
)

for _source_name in _DECISION_SOURCES:
    _source_path = _SourcePath(__file__).with_name(_source_name)
    exec(compile(_source_path.read_bytes(), str(_source_path), "exec"), globals())
del _source_name, _source_path
