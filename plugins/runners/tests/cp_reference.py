"""Test-only CP protocol reference adapter.

Production Store/Service/JobDomain are never replaced. Their CP requests reach this
adapter; SQLite is an isolated server-side reference reducer, not a client fallback.
Unknown endpoints fail loudly rather than returning plausible empty successes.
"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import urllib.parse

RECEIPT_FIXTURES = {}

# Historical schema for this test-only remote reference service.
REPAIR_SCHEMA = '''
CREATE TABLE IF NOT EXISTS repair_domain_records (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, principal TEXT NOT NULL,
 owner TEXT NOT NULL, payload TEXT NOT NULL, brief TEXT NOT NULL,
 attempted INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS repair_domain_active_scope
 ON repair_domain_records(scope) WHERE active=1;
CREATE TABLE IF NOT EXISTS repair_domain_aliases (
 owner TEXT NOT NULL, principal TEXT NOT NULL, key TEXT NOT NULL,
 fingerprint TEXT NOT NULL, repair_id TEXT NOT NULL,
 PRIMARY KEY(owner,principal,key)
);
CREATE TABLE IF NOT EXISTS repair_domain_maintenance (
 entity_id TEXT PRIMARY KEY, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repair_domain_revision (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS repair_domain_verification_requests (
 owner TEXT NOT NULL, principal TEXT NOT NULL, key TEXT NOT NULL,
 repair_id TEXT NOT NULL, requested_at REAL NOT NULL,
 collection_id TEXT, response TEXT,
 PRIMARY KEY(owner,principal,key)
);
CREATE TABLE IF NOT EXISTS repair_domain_verification (
 repair_id TEXT PRIMARY KEY, requested_at REAL NOT NULL, payload TEXT NOT NULL
);
'''

from plugins.runners.pg_client import CPHTTPError
from plugins.runners.health import State
from plugins.runners.tests.reference_store import Store as ReferenceStore, StoreError


class ReferenceCP:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.calls = []
        self.stores = {}
        self.closed = False

    def path(self, namespace):
        return self.root / (hashlib.sha256(namespace.encode()).hexdigest() + '.db')

    def close(self):
        with self.lock:
            self.closed = True
            for store in self.stores.values():
                store.close()

    @contextmanager
    def database(self, namespace):
        with self.lock:
            if self.closed:
                raise RuntimeError("test CP service has stopped")
            store = self.stores.get(namespace)
            if store is None:
                store = ReferenceStore(self.path(namespace), check_same_thread=False)
                self.stores[namespace] = store
                store.connection.execute('PRAGMA synchronous=OFF')
            db = store.connection
            if not getattr(store, '_fixture_schema_ready', False):
                db.row_factory = sqlite3.Row
                db.executescript('''
                    CREATE TABLE IF NOT EXISTS collector_cache (key TEXT PRIMARY KEY,payload TEXT);
                    CREATE TABLE IF NOT EXISTS jobs_domain_requests (
                      id TEXT PRIMARY KEY, idempotency TEXT UNIQUE, digest TEXT, principal TEXT,
                      state TEXT, payload TEXT, created_at REAL, updated_at REAL);
                    CREATE TABLE IF NOT EXISTS jobs_domain_dispatch_calls (
                      request_id TEXT PRIMARY KEY,job_id TEXT,at REAL);
                    CREATE TABLE IF NOT EXISTS repair_domain_records (
                      id TEXT PRIMARY KEY,scope TEXT,principal TEXT,owner TEXT,payload TEXT,brief TEXT,
                      active INTEGER DEFAULT 1,attempted INTEGER DEFAULT 0,absent_since REAL);
                    CREATE TABLE IF NOT EXISTS repair_domain_maintenance (entity_id TEXT PRIMARY KEY,payload TEXT);
                ''')
                store._fixture_schema_ready = True
            yield store, db

    def request(self, namespace, method, endpoint, *, payload=None, params=None, timeout=None):
        data = deepcopy(payload if payload is not None else params or {})
        self.calls.append((namespace, method, endpoint, data))
        route = endpoint.removeprefix('/v1/stores/runners/')
        with self.database(namespace) as (store, db):
            try:
                return self._request(store, db, method, route, data)
            except StoreError as exc:
                raise CPHTTPError(409, str(exc)) from exc

    def _request(self, s, db, method, route, p):
        if route == 'records/put':
            s.put(p['kind'], p['payload'], key=p['key'], at=p['updated_at'])
            return {'ok': True}
        if route == 'records/get':
            return {'payload': s.get(p['kind'], p['key'])}
        if route == 'records/list':
            return {'records': s.list(p['kind'], limit=int(p.get('limit', 1000)))}
        if route == 'records/active':
            return {'records': s.active(p['kind'])}
        if route == 'records/put-times':
            return {'times': s.put_times(p['kind'])}
        if route == 'records/by-entity':
            rows = db.execute("SELECT payload FROM runner_records WHERE kind=? AND json_extract(payload,'$.entity_id')=? ORDER BY updated_at DESC,record_key DESC LIMIT ?",
                              (p['kind'], p['entity_id'], int(p['limit'])))
            return {'records': [json.loads(r[0]) for r in rows]}
        if route in ('records/batch-commit', 'records/batch-commit-retire'):
            with s.transaction():
                for r in p['records']:
                    s.put(r['kind'], r['payload'], key=r['key'], at=r['updated_at'])
                for r in p['health']:
                    s.save_health(r['runner_id'], State(**r['payload']))
                for r in p['cache']:
                    db.execute('INSERT OR REPLACE INTO collector_cache VALUES (?,?)', (r['key'], r['payload']))
                for r in p.get('retirements', []):
                    current = s.put_times('Runner').get(r['runner_id'])
                    if current != r['expected_updated_at']:
                        raise StoreError('listing_changed')
                    s.retire_runner(r['runner_id'], at=r['at'])
            return {'ok': True}
        if route == 'health/batch-get':
            return {'states': {rid: dict(s.load_health(rid).__dict__) for rid in p['runner_ids']}}
        if route.startswith('health/'):
            rid = urllib.parse.unquote(route.split('/', 1)[1])
            if method == 'PUT':
                s.save_health(rid, State(**p['payload']))
                return {'ok': True}
            row = db.execute('SELECT payload FROM health_states WHERE runner_id=?', (rid,)).fetchone()
            return {'payload': json.loads(row[0]) if row else None}
        if route.startswith('tombstones/'):
            return {'payload': s.tombstone(urllib.parse.unquote(route.split('/', 1)[1]))}
        if route == 'retire':
            try:
                return {'marker': s.retire_runner(p['runner_id'], at=p['at'])}
            except StoreError as exc:
                raise CPHTTPError(404 if str(exc) == 'not_found' else 409, str(exc)) from exc
        if route == 'retirement-protected':
            return {'runner_ids': []}
        if route == 'prune':
            return {'removed': s.prune(**{k: v for k, v in p.items() if k != 'namespace'})}
        if route.startswith('cache/'):
            key = urllib.parse.unquote(route.split('/', 1)[1])
            if method == 'PUT':
                db.execute('INSERT OR REPLACE INTO collector_cache VALUES (?,?)', (key, p['payload']))
            # Model the remote server's precomputed ETag: do not repeatedly
            # charge server-side snapshot hashing to the client benchmark.
            version = (db.total_changes, db.execute('PRAGMA data_version').fetchone()[0])
            cache = getattr(s, '_fixture_cache_responses', {})
            if key not in cache or cache[key][0] != version:
                row = db.execute('SELECT payload FROM collector_cache WHERE key=?', (key,)).fetchone()
                text = row[0] if row else None
                maintenance = [tuple(r) for r in db.execute('SELECT entity_id,payload FROM repair_domain_maintenance ORDER BY entity_id')]
                etag = hashlib.sha256(json.dumps([text, maintenance]).encode()).hexdigest()
                cache[key] = (version, text, maintenance, etag)
                s._fixture_cache_responses = cache
            _, text, maintenance, etag = cache[key]
            unchanged = p.get('if_none_match') == etag
            return {'payload': None if unchanged else text, 'etag': etag, 'unchanged': unchanged,
                    'maintenance': maintenance}
        if route.startswith('jobs/'):
            return self._jobs(db, method, route[5:], p)
        if route == 'repairs/init':
            db.executescript(REPAIR_SCHEMA)
            db.execute('INSERT OR IGNORE INTO repair_domain_revision VALUES (1,?)', (p['config_revision'],))
            return {'ok': True}
        if route == 'repairs/revision':
            row = db.execute('SELECT revision FROM repair_domain_revision WHERE singleton=1').fetchone()
            return {'revision': row[0] if row else 0}
        if route == 'repairs/maintenance':
            row = db.execute('SELECT payload FROM repair_domain_maintenance WHERE entity_id=?', (p['entity_id'],)).fetchone()
            return {'payload': row[0] if row else None}
        if route == 'repairs/maintenance/set':
            row = db.execute('SELECT revision FROM repair_domain_revision WHERE singleton=1').fetchone()
            revision = max(row[0] if row else 0, p['min_revision'])
            if revision != p['expected_revision']:
                raise CPHTTPError(409, 'revision_conflict')
            db.execute('INSERT OR REPLACE INTO repair_domain_maintenance VALUES (?,?)', (p['entity_id'], p['payload']))
            db.execute('INSERT OR REPLACE INTO repair_domain_revision VALUES (1,?)', (revision+1,))
            return {'ok': True}
        if route.startswith('repairs/records/') and route != 'repairs/records/query':
            return self._repairs(db, method, route.removeprefix('repairs/records/'), p)
        if route == 'repairs/records/query':
            if p['mode'] == 'by_principal_owner':
                rows = db.execute('SELECT payload FROM repair_domain_records WHERE principal=? AND owner=? ORDER BY rowid DESC LIMIT ?', (p['principal'], p['owner'], p.get('limit', 100)))
                return {'rows': [r[0] for r in rows]}
            if p['mode'] == 'by_scope':
                rows = db.execute('SELECT payload FROM repair_domain_records WHERE scope=? AND principal=? AND owner=? ORDER BY rowid DESC LIMIT ?', (p['scope'], p['principal'], p['owner'], p.get('limit', 100)))
                return {'rows': [r[0] for r in rows]}
            if p['mode'] == 'active':
                return {'rows': [dict(r) for r in db.execute('SELECT id,principal,owner FROM repair_domain_records WHERE active=1')]}
            if p['mode'] == 'verification_targets':
                return {'rows': [r[0] for r in db.execute('SELECT r.payload FROM repair_domain_records r JOIN repair_domain_verification v ON r.id=v.repair_id WHERE r.active=1 AND r.owner=? AND v.requested_at>=?', (p['owner'], p['cutoff']))]}
            if p['mode'] == 'reconcile_verifications':
                return {'rows': [dict(r) for r in db.execute('SELECT r.id,r.principal FROM repair_domain_records r JOIN repair_domain_verification v ON r.id=v.repair_id WHERE r.active=1 AND r.owner=?', (p['owner'],))]}
        raise AssertionError(('unimplemented CP endpoint', method, route, p))

    def _repairs(self, db, method, route, p):
        if method == 'GET':
            row = db.execute('SELECT * FROM repair_domain_records WHERE id=?', (urllib.parse.unquote(route),)).fetchone()
            return {'row': dict(row) if row else None}
        if route == 'update':
            fields = {k: p[k] for k in ('payload', 'active', 'attempted') if p.get(k) is not None}
            if p.get('set_absent_since'):
                fields['absent_since'] = p.get('absent_since')
            if fields:
                sql = ','.join(k + '=?' for k in fields)
                db.execute('UPDATE repair_domain_records SET ' + sql + ' WHERE id=?', (*fields.values(), p['repair_id']))
            return {'ok': True}
        assert route == 'reserve', route
        alias = db.execute('SELECT fingerprint,repair_id FROM repair_domain_aliases WHERE owner=? AND principal=? AND key=?', (p['owner'], p['principal'], p['idempotency_key'])).fetchone()
        if alias:
            if alias['fingerprint'] != p['fingerprint']:
                raise CPHTTPError(409, 'idempotency_conflict')
            repair_id = alias['repair_id']
        else:
            row = db.execute('SELECT * FROM repair_domain_records WHERE scope=? AND active=1', (p['scope'],)).fetchone()
            if row is not None:
                if row['principal'] != p['principal']:
                    raise CPHTTPError(403, 'unauthorized')
                if row['owner'] != p['owner']:
                    raise CPHTTPError(409, 'owner_conflict')
                repair_id = row['id']
            else:
                if db.execute('SELECT count(*) FROM repair_domain_records WHERE active=1').fetchone()[0] >= p['max_active']:
                    raise CPHTTPError(429, 'rate_limited')
                if db.execute('SELECT count(*) FROM repair_domain_records').fetchone()[0] >= p['max_audit']:
                    raise CPHTTPError(429, 'rate_limited')
                repair_id = p['repair_id']
                db.execute('INSERT INTO repair_domain_records(id,scope,principal,owner,payload,brief) VALUES (?,?,?,?,?,?)', (repair_id, p['scope'], p['principal'], p['owner'], p['payload'], p['brief']))
            db.execute('INSERT INTO repair_domain_aliases VALUES (?,?,?,?,?)', (p['owner'], p['principal'], p['idempotency_key'], p['fingerprint'], repair_id))
        return {'row': dict(db.execute('SELECT * FROM repair_domain_records WHERE id=?', (repair_id,)).fetchone())}

    def _jobs(self, db, method, route, p):
        if route == 'lookup-idempotency':
            row = db.execute('SELECT * FROM jobs_domain_requests WHERE idempotency=?', (p['idempotency'],)).fetchone()
            return {'row': dict(row) if row else None}
        if route == 'rate-check':
            rows = db.execute('SELECT created_at FROM jobs_domain_requests WHERE principal=? AND created_at>=? ORDER BY created_at LIMIT ?', (p['principal'], p['since'], p['limit']))
            return {'timestamps': [r[0] for r in rows]}
        if route == 'create':
            result = db.execute('INSERT OR IGNORE INTO jobs_domain_requests VALUES (?,?,?,?,?,?,?,?)', tuple(p[k] for k in ('id', 'idempotency', 'digest', 'principal', 'state', 'payload', 'created_at', 'updated_at')))
            return {'created': result.rowcount == 1}
        if route.startswith('dispatch-call/'):
            row = db.execute('SELECT at FROM jobs_domain_dispatch_calls WHERE request_id=?', (urllib.parse.unquote(route.split('/', 1)[1]),)).fetchone()
            return {'row': dict(row) if row else None}
        if route == 'dispatch-call':
            result = db.execute('INSERT OR IGNORE INTO jobs_domain_dispatch_calls VALUES (?,?,?)', (p['request_id'], p['job_id'], p['at']))
            return {'created': result.rowcount == 1}
        if route == 'list':
            return {'rows': [dict(r) for r in db.execute('SELECT * FROM jobs_domain_requests ORDER BY created_at DESC LIMIT ?', (p.get('limit', 100),))]}
        job_id = urllib.parse.unquote(route)
        row = db.execute('SELECT * FROM jobs_domain_requests WHERE id=?', (job_id,)).fetchone()
        if method == 'GET':
            return {'row': dict(row) if row else None}
        assert method == 'PUT' and row is not None, (method, route)
        if p.get('expect_state') is not None and p['expect_state'] != row['state']:
            raise CPHTTPError(409, 'job_state_changed')
        if p.get('expect_updated_at') is not None and p['expect_updated_at'] != row['updated_at']:
            return {'updated': 0}
        db.execute('UPDATE jobs_domain_requests SET payload=?,state=?,updated_at=? WHERE id=?', (p['payload'], p['state'], p['updated_at'], job_id))
        return {'updated': 1}


class ReferenceClient:
    def __init__(self, adapter, namespace):
        self.adapter, self.namespace = adapter, namespace

    def request(self, method, endpoint, **kw):
        return self.adapter.request(self.namespace, method, endpoint, **kw)

    def get_cache(self, key, **kw):
        return self.request('GET', '/v1/stores/runners/cache/' + urllib.parse.quote(key, safe=''), params=kw)

    def put_cache(self, key, payload):
        return self.request('PUT', '/v1/stores/runners/cache/' + urllib.parse.quote(key, safe=''), payload={'payload': payload})['etag']

def reference_database(path):
    """Inspect/seed the fake CP server, never a retired client-side SQLite path."""
    from plugins.runners.store import Store
    client = Store(path).cp
    return client.adapter.database(client.namespace)

def reference_path(path):
    """Fake server's test-only SQL file, not a production route or client store."""
    from plugins.runners.store import Store
    client = Store(path).cp
    return client.adapter.path(client.namespace)