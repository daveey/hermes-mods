"""Compatibility tombstone for retired local SQLite readers.

No engine is imported or opened. Callers must use the authoritative Aurora CP API.
"""


def ro_connect(*args, **kwargs):
    raise RuntimeError('Local SQLite access retired; use Aurora CP')
