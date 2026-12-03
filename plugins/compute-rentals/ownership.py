"""Local-only many-to-many ownership registry; never modifies cloud resources."""
from __future__ import annotations
import json
from pathlib import Path
import sqlite3
import importlib.util


def _pg_bridge():
    import sys
    import uuid
    name = '_compute_ledger_pg_' + uuid.uuid4().hex
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('pg_bridge.py'))
    if spec is None or spec.loader is None:
        raise RuntimeError('cannot load CP ledger adapter')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


_PG = _pg_bridge()


def identity_value(value):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise ValueError('identity fields must be nonempty strings without control characters')
    return value


def validate_key(key):
    try:
        parts = json.loads(key)
    except (TypeError, ValueError) as exc:
        raise ValueError('machine_key must be a JSON array of four strings') from exc
    if not isinstance(parts, list) or len(parts) != 4:
        raise ValueError('machine_key must be a JSON array of four strings')
    for part in parts:
        identity_value(part)
    canonical = json.dumps(parts, ensure_ascii=False, separators=(',', ':'))
    if key != canonical:
        raise ValueError('machine_key must use canonical compact JSON encoding')
    return key


class _ClosingConnection(sqlite3.Connection):
    """sqlite3 connection whose ``with`` block also closes it.

    The stock ``with conn:`` only commits or rolls back; the connection (and its
    registry.db file descriptor) then lives until the garbage collector finds it.
    Every caller here is poll- or request-driven, so FDs piled up between cyclic
    GC passes. Commit/rollback semantics are unchanged: they run first, and the
    close happens even if they raise.
    """

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


class OwnershipStore:
    def __init__(self, path):
        self.path = Path(path)
        if _PG.ledger_config(self.path, 'compute_rentals') is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS bindings (machine_key TEXT NOT NULL, gateway_id TEXT NOT NULL, profile TEXT NOT NULL, session_id TEXT NOT NULL, source TEXT NOT NULL DEFAULT \'manual\', PRIMARY KEY(machine_key,gateway_id,profile,session_id))')
            # 'source' (manual|auto) distinguishes explicit links from evidence
            # auto-links. Its presence also makes the legacy 4-value INSERT
            # (blanket auto-link in pre-fix code) fail instead of polluting.
            if 'source' not in [r[1] for r in db.execute('PRAGMA table_info(bindings)')]:
                db.execute("ALTER TABLE bindings ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")

    def connect(self, timeout=30):
        # Use as `with store.connect() as db:`; leaving the block commits or
        # rolls back and then closes the connection.
        pg = _PG.open_ledger_pg(self.path, 'compute_rentals', timeout=timeout, closing=True)
        if pg is not None:
            return pg
        return sqlite3.connect(self.path, timeout=timeout, factory=_ClosingConnection)

    def _values(self, key, gateway_id, profile, session_id):
        return (validate_key(key), *(identity_value(v) for v in (gateway_id, profile, session_id)))

    def attach(self, machine_key, gateway_id, profile, session_id, source='manual'):
        values = self._values(machine_key, gateway_id, profile, session_id)
        if source not in ('manual', 'auto'):
            raise ValueError('source must be manual or auto')
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO bindings (machine_key,gateway_id,profile,session_id,source) VALUES (?,?,?,?,?)', (*values, source))
        return self.owners(machine_key)

    def detach(self, machine_key, gateway_id, profile, session_id):
        values = self._values(machine_key, gateway_id, profile, session_id)
        with self.connect() as db:
            db.execute('DELETE FROM bindings WHERE machine_key=? AND gateway_id=? AND profile=? AND session_id=?', values)
        return self.owners(machine_key)

    def owners_many(self, machine_keys):
        """Bounded batch read; inventory polls must not make one CP trip per machine."""
        keys = sorted({validate_key(key) for key in machine_keys})
        out = {key: [] for key in keys}
        if not keys:
            return out
        with self.connect() as db:
            for offset in range(0, len(keys), 500):
                batch = keys[offset:offset + 500]
                rows = db.execute('SELECT machine_key,gateway_id,profile,session_id FROM bindings '
                                  f'WHERE machine_key IN ({",".join("?" for _ in batch)}) '
                                  'ORDER BY gateway_id,profile,session_id', batch)
                for key, gateway, profile, session in rows:
                    out[key].append(dict(gateway_id=gateway, profile=profile, session_id=session))
        return out

    def owners(self, machine_key):
        validate_key(machine_key)
        with self.connect() as db:
            rows = db.execute('SELECT gateway_id,profile,session_id FROM bindings WHERE machine_key=? ORDER BY gateway_id,profile,session_id', (machine_key,)).fetchall()
        return [dict(zip(('gateway_id','profile','session_id'), row)) for row in rows]
