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
import sqlite3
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
    """Recover only a disposable copy, retaining original bundle bytes elsewhere."""
    path = Path(directory) / 'value.sqlite'
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        # Bound malicious/corrupt SQLite VM work as well as input byte size.
        steps = [0]
        def progress():
            steps[0] += 1000
            return int(steps[0] > 100_000_000)
        db.set_progress_handler(progress, 1000)
        db.text_factory = bytes
        db.execute('BEGIN')
        if db.execute('PRAGMA integrity_check').fetchall() != [(b'ok',)]:
            raise ValueError('SQLite integrity failed')
        objects = db.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
        tables = {}
        for kind, raw_name, sql in objects:
            if kind != b'table':
                continue
            name = raw_name.decode('utf-8')
            if sql is None or not sql.upper().startswith(b'CREATE TABLE'):
                raise ValueError('unsupported virtual source table')
            columns = [r[1].decode('utf-8') for r in db.execute('PRAGMA table_xinfo(' + quote(name) + ')')]
            if any(c.lower() in ('rowid', '_rowid_', 'oid') for c in columns):
                raise ValueError('shadowed source rowid')
            expressions = []
            for c in columns:
                q = quote(c)
                expressions.extend(('typeof(' + q + ')', 'CASE WHEN typeof(' + q + ")='text' THEN CAST(" + q + ' AS BLOB) ELSE ' + q + ' END'))
            rows = []
            for row in db.execute('SELECT rowid,' + ','.join(expressions) + ' FROM ' + quote(name) + ' ORDER BY rowid'):
                cells = [cell(row[i], row[i+1]) for i in range(1, len(row), 2)]
                rows.append({'rowid': str(row[0]), 'cells': cells})
            key = KEYS.get(name)
            keys = [[r['cells'][columns.index(key)]] if key in columns else [r['rowid']] for r in rows]
            tables[name] = {'columns': columns, 'rows': rows, 'count': len(rows),
                            'key_sha256': digest(keys), 'content_sha256': digest(rows),
                            'table_sha256': digest({'columns': columns, 'rows': rows})}
        if not set(KEYS) <= set(tables):
            raise ValueError('missing value source tables')
        return tables


def reconstruct(bundle, identity):
    if not isinstance(identity, dict) or set(identity) != {'source_id', 'host', 'home', 'device', 'inode'}:
        raise ValueError('invalid physical source identity')
    if any(not isinstance(v, str) or not v or len(v) > 4096 for v in identity.values()):
        raise ValueError('invalid physical source identity')
    if not isinstance(bundle, dict) or set(bundle) != set(SUFFIXES) or bundle[''] is None:
        raise ValueError('invalid source bundle')
    total = 0
    manifest = {}
    with tempfile.TemporaryDirectory(prefix='value-generation-') as tmp:
        for suffix in SUFFIXES:
            encoded = bundle[suffix]
            if encoded is None:
                manifest[suffix] = None
                continue
            raw = base64.b64decode(encoded, validate=True)
            total += len(raw)
            if total > MAX_BYTES:
                raise ValueError('source bundle too large')
            (Path(tmp) / ('value.sqlite' + suffix)).write_bytes(raw)
            manifest[suffix] = {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        # Never depend on copied SHM lock state. Retain it as bytes, rebuild for read.
        (Path(tmp) / 'value.sqlite-shm').unlink(missing_ok=True)
        tables = inventory(tmp)
    return {'version': 1, 'identity': identity, 'files': manifest, 'tables': tables,
            'authority': 'historical-source-only', 'operational_parity': False}


def capture(path, *, host, home, source_id):
    """Stable fingerprint/copy/fingerprint, never sqlite3.connect on the source."""
    path = Path(path).resolve(strict=True)
    def read():
        data, signatures = {}, []
        for suffix in SUFFIXES:
            p = path.with_name(path.name + suffix)
            try:
                before = p.stat()
                if before.st_size > MAX_BYTES:
                    raise ValueError('source bundle too large')
                raw = p.read_bytes()
                after = p.stat()
            except FileNotFoundError:
                if p.exists():
                    raise RuntimeError('source changed during capture')
                data[suffix] = None
                signatures.append(None)
                continue
            sig = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            if sig(before) != sig(after):
                raise RuntimeError('source changed during capture')
            data[suffix] = b64(raw)
            signatures.append(sig(after))
        return data, signatures
    bundle, before = read()
    if before[0] is None:
        raise ValueError('missing main source')
    identity = dict(source_id=source_id, host=host, home=home,
                    device=str(before[0][0]), inode=str(before[0][1]))
    document = reconstruct(bundle, identity)
    again, after = read()
    if before != after or bundle != again:
        raise RuntimeError('source changed during capture')
    return {'identity': identity, 'bundle': bundle, 'generation_id': digest(document)}, document
