"""Live-path-only DB-API adapter for auxiliary SQLite stores moved to CP.

Uses the existing user-steps wire protocol, not a direct database credential.
A configured but unavailable CP fails closed; it never opens legacy SQLite.
"""
from __future__ import annotations

import importlib.util
import os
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


def config(path, relative, feature, *, require_token=True):
    """Select only exact default/profile live paths; force flags cannot enroll fixtures.

    Environment overrides aurora-cp.env, which overrides .env. For named
    profiles, profile settings override root settings. Live paths are permanently
    CP-backed: legacy feature/primary flags cannot restore SQLite after cutover.
    Unrecognized paths are refused too; tests must inject their own backend.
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
        raise _load('throughput/pg_bridge.py').OperationalError('Aurora store requires an exact default/profile path')
    guard = _load('aurora_cp.py')
    # Resolve aliases within each precedence layer, not key-by-key across
    # merged files: an environment token alias must beat any file token alias.
    layers = [os.environ]
    for home in dict.fromkeys((root, base)):
        # Use the shared guarded layer reader; merging aliases before resolving
        # them would incorrectly let a lower-priority file win by key order.
        layers.extend(guard._read_root_env_layers(home))

    def resolve(keys, default=''):
        return next((str(layer[k]).strip() for layer in layers for k in keys
                     if str(layer.get(k) or '').strip()), default)

    url = resolve(guard.URL_KEYS, guard.DEFAULT_CP_URL).rstrip('/')
    token = resolve(guard.TOKEN_KEYS)
    if require_token and not token:
        raise _load('throughput/pg_bridge.py').OperationalError('Aurora primary selected but CP token is missing')
    return url, token


@lru_cache(maxsize=1)
def connection_type():
    bridge = _load('throughput/pg_bridge.py')

    class Connection(bridge.CPPostgresConnection):
        """Explicit transactions preserve SQLite's multi-statement atomicity.

        SQLite BEGIN IMMEDIATE serializes even absent-key read/modify/write.
        A per-schema transaction advisory lock provides the same guarantee
        across CP clients (SELECT FOR UPDATE alone cannot lock a missing row).
        """
        def _post(self, path, payload, **kwargs):
            guard = _load('aurora_cp.py')
            refusal = guard.live_cp_refusal_message(self.base_url)
            if refusal:
                raise _load('throughput/pg_bridge.py').OperationalError(refusal)
            return super()._post(path, payload, **kwargs)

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
    return connection_type()(*cfg, schema=schema, read_only=read_only, timeout=timeout)


OperationalError = _load('throughput/pg_bridge.py').OperationalError
IntegrityError = _load('throughput/pg_bridge.py').IntegrityError
