"""Live-path-only DB-API adapter for auxiliary SQLite stores moved to CP.

Uses the existing user-steps wire protocol, not a direct database credential.
A configured but unavailable CP fails closed; it never opens legacy SQLite.
"""
from __future__ import annotations

import importlib.util
import os
import sqlite3
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=None)
def _load(relative):
    path = Path(__file__).resolve().parents[1] / relative
    import uuid
    spec = importlib.util.spec_from_file_location('_sqlite_cp_' + path.stem + '_' + uuid.uuid4().hex, path)
    if spec is None or spec.loader is None:
        raise ImportError('Cannot load CP store adapter: ' + str(path))
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        if sys.modules.get(spec.name) is mod:
            sys.modules.pop(spec.name, None)
        raise
    return mod


def namespace(path, relative):
    """Stable archive partition for the default home or a named profile."""
    home = Path(path).expanduser().resolve()
    for _ in Path(relative).parts:
        home = home.parent
    return 'profile:' + home.name if home.parent.name == 'profiles' else 'default'


def config(path, relative, feature):
    """Select only exact default/profile live paths; force flags cannot enroll fixtures.

    Environment overrides aurora-cp.env, which overrides .env. For named
    profiles, profile settings override root settings. A false feature flag is
    an explicit operator opt-out, not an automatic error fallback.
    """
    path = Path(path).expanduser().resolve()
    roots = [Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser().resolve(),
             (Path.home() / '.hermes').resolve()]
    root = None
    base = None
    for candidate in roots:
        if path == candidate / relative:
            root = candidate
            base = candidate.parent.parent if candidate.parent.name == 'profiles' else candidate
            break
        try:
            rel = path.relative_to(candidate / 'profiles')
        except ValueError:
            continue
        if len(rel.parts) >= 2 and Path(*rel.parts[1:]) == Path(relative):
            base, root = candidate, candidate / 'profiles' / rel.parts[0]
            break
    if root is None or base is None:
        return None
    guard = _load('aurora_cp.py')
    settings = {}
    for home in dict.fromkeys((base, root)):
        if not guard.pytest_live_aurora_blocked() or guard.env_files_allowed_under_pytest(home):
            settings.update(guard.read_env_file(home / '.env'))
            settings.update(guard.read_env_file(home / 'aurora-cp.env'))
    settings.update({k: v for k, v in os.environ.items() if v.strip()})
    explicit = settings.get(feature, '').strip().lower()
    if explicit in guard.FALSY:
        return None
    primary = settings.get('HERMES_AURORA_PRIMARY', '').strip().lower()
    stores = settings.get('HERMES_AURORA_STORES', '').strip().lower()
    if explicit not in guard.TRUTHY and primary not in guard.TRUTHY and stores not in guard.TRUTHY:
        return None
    url = settings.get('HERMES_AURORA_CP_URL', guard.DEFAULT_CP_URL).rstrip('/')
    token = next((settings[k] for k in guard.TOKEN_KEYS if settings.get(k)), '')
    if not token:
        raise sqlite3.OperationalError('Aurora primary selected but CP token is missing')
    return url, token


@lru_cache(maxsize=1)
def connection_type():
    bridge = _load('user-steps/pg_bridge.py')

    class Connection(bridge.CPPostgresConnection):
        """Explicit transactions preserve SQLite's multi-statement atomicity.

        SQLite BEGIN IMMEDIATE serializes even absent-key read/modify/write.
        A per-schema transaction advisory lock provides the same guarantee
        across CP clients (SELECT FOR UPDATE alone cannot lock a missing row).
        """
        def _post(self, path, payload):
            guard = _load('aurora_cp.py')
            refusal = guard.live_cp_refusal_message(self.base_url)
            if refusal:
                raise sqlite3.OperationalError(refusal)
            return super()._post(path, payload)

        def begin(self, *, read_only=None):
            if self.in_transaction:
                return
            super().begin(read_only=read_only)
            if not self.read_only and read_only is not True:
                try:
                    self.execute('SELECT pg_advisory_xact_lock(hashtextextended(?, 0))',
                                 ('hermes-store:' + self.schema,))
                except BaseException:
                    self.rollback()
                    raise

        def __enter__(self):
            self.begin()
            return self

    return Connection


def open_store(path, relative, feature, schema, *, read_only=False, timeout=10):
    cfg = config(path, relative, feature)
    if cfg is None:
        return None
    return connection_type()(*cfg, schema=schema, read_only=read_only, timeout=timeout)