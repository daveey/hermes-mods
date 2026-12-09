"""Lossless value SQLite generation codec. No operational writes or authority claims.

Protocol v1: ASCII canonical JSON, raw TEXT/BLOB bytes base64 tagged separately,
integers decimal, IEEE reals hex. The original bundle is retained independently.
This dependency-free codec is mirrored in the control plane; change in lockstep.
"""
from __future__ import annotations

import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import tempfile

SUFFIXES = ('', '-wal', '-shm', '-journal')
KEYS = {'value_items': 'item_id', 'value_events': 'event_id',
        'calibration_examples': 'item_id', 'value_meta': 'key'}
MAX_BYTES = 32 * 1024 * 1024


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


def digest(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def b64(raw):
    return base64.b64encode(raw).decode('ascii')


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def cell(kind, value):
    if kind == b'null':
        return ['null', None]
    if kind == b'integer':
        return ['integer', str(value)]
    if kind == b'real':
        return ['real', value.hex()]
    if kind in (b'text', b'blob'):
        return [kind.decode('ascii'), b64(value)]
    raise ValueError('unsupported cell')


def inventory(directory):
    """Local SQLite reconstruction is retired (historical receipts remain valid)."""
    raise RuntimeError("SQLite generation reconstruction is retired; use existing Aurora custody receipts")


def reconstruct(bundle, identity):
    """Retired local reconstruction; never materializes a SQLite bundle."""
    raise RuntimeError("SQLite generation reconstruction is retired; use existing Aurora custody receipts")


def capture(path, *, host, home, source_id):
    """Retired local source reader: existing immutable receipts remain authoritative."""
    raise RuntimeError("SQLite source capture is retired; use existing Aurora custody receipts")
