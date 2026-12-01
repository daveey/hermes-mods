"""Cached reads and bounded persistent refresh requests; never remote I/O."""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import itertools
import json
import marshal
import math
import os
from operator import itemgetter
import pickle
from datetime import datetime
from functools import lru_cache
from pathlib import Path
import sqlite3
import threading
import time

from .collector import ident, iso, readiness, operational_evidence, readiness_evidence
from .health import State, project, Policy
from .models import validate
from .pg_client import CPHTTPError, RunnersCPClient, aurora_runners_config

try:
    import msgspec
except ImportError:  # older installations remain correct until dependencies are refreshed
    msgspec = None


def _decode_snapshot(text):
    """Fast JSON, never an executable persisted codec. Retain legacy JSON extensions.

    msgspec retains arbitrary precision integers (unlike some fast decoders). It
    rejects NaN/Infinity, overflowing floats and lone surrogates; the authoritative
    stdlib decoder handles those and supplies the historical malformed-JSON error.
    """
    if msgspec is not None:
        try:
            return msgspec.json.decode(text)
        except (msgspec.DecodeError, UnicodeError):
            pass
    return json.loads(text)


# Served by store.py's runner_entity expression index (schema v2): the
# json_extract expression must stay textually equivalent to the indexed one.
OBSERVATION_HISTORY_SQL = ("SELECT payload FROM runner_records WHERE kind='Observation' AND "
                           "json_extract(payload,'$.entity_id')=? ORDER BY updated_at DESC LIMIT ?")
INCIDENT_HISTORY_SQL = ("SELECT payload FROM runner_records WHERE kind='Incident' AND "
                        "json_extract(payload,'$.entity_id')=? ORDER BY updated_at DESC LIMIT ?")


def connect(path, *, write=False):
    uri = Path(path).resolve().as_uri()
    if write:
        return sqlite3.connect(uri+'?mode=rw', uri=True, timeout=1)
    try:
        db=sqlite3.connect(uri+'?mode=ro',uri=True,timeout=1)
        db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone()
    except sqlite3.OperationalError:
        try:
            db.close()
        except UnboundLocalError:
            pass
        db=sqlite3.connect(uri+'?mode=rw',uri=True,timeout=1)
    db.execute('PRAGMA query_only=ON')
    return db


# Change-keyed reads (design t_01a1d563324d7e8e card L). Each dashboard and tool read decoded the 2.4 MB snapshot
# row and deep-copied every runner row: ~56 ms of CPU per inventory() on the hub (1.9k runners), and the fleet
# panel decoded the snapshot a second time for host load. Now:
#   * ``_read`` memoizes the decoded snapshot and the maintenance overlay on the state file's and its WAL's
#     (ino, size, mtime_ns); a moved key re-reads the row and decodes it only when its text changed;
#   * ``inventory`` memoizes its result on (that snapshot, the overlay, the config's fingerprint) for the clock
#     window in which none of its time comparisons can change (``_flips``), and hands out copies (or, with
#     shared=True, the memo itself to read-only callers);
#   * the P1 fallback ceiling: neither memo is used for longer than REUSE_MAX_S, so a write the file key missed or a
#     time comparison ``_flips`` does not know of is seen that late at most.
REUSE_MAX_S = 30.0
TOOLS_TTL_S = 900  # collector.readiness: tools_observed_at counts for 900 s
FLIP_EARLY_S = 1e-3
_MEMO_LOCK = threading.Lock()
_GENERATION = itertools.count(1)
_READS: dict = {}  # state file path -> _Read
_RESULTS: dict = {}  # state file path -> _Result
# A process normally reads one store. Bound retained multi-megabyte object graphs
# when stores/profiles are replaced; eviction only causes an authoritative rebuild.
MEMO_PATHS_MAX = 4
_UNREAD = object()
_NO_CARRY = object()
ROWS_MAX_S = 300.0  # a carried runner row is computed afresh at least this often (its P1 ceiling)


class _Carry:
    """One build's per-row results, reusable by the next build: rows maps a runner id to (its snapshot row, its
    state, the output row, its projection, its provenance entry, when computed); hosts maps a host id to (its
    host result, its maintenance) as that build saw them."""

    __slots__ = ('current', 'built_at', 'rows', 'hosts', 'computed', 'blocks', 'cache_epochs', 'vector', 'reduction')

    def __init__(self, current, built_at):
        self.current, self.built_at = current, built_at
        self.rows, self.hosts, self.computed = {}, {}, 0
        self.blocks = []
        self.cache_epochs = []
        self.vector: tuple | None = None
        self.reduction: tuple | None = None


@dataclass
class _Read:
    key: tuple
    read_at: float
    text: object
    snapshot: object
    generation: int
    overlay: object


class _Result:
    """A memoized inventory. ``shared`` is never handed to a caller that may mutate it: copies are unpickled
    from ``blob``, pickled on the first such request (a fleet panel that only reads never pays for it)."""

    __slots__ = ('key', 'built_at', 'until', 'shared', 'blob', 'lock', 'carry', 'cache_epochs')

    def __init__(self, key, built_at, until, shared, carry=None):
        self.key, self.built_at, self.until, self.shared = key, built_at, until, shared
        self.carry = carry
        # Parse once per memo generation, never once per scope on every panel read.
        epochs = {}
        self.cache_epochs = []
        if carry is not None:
            self.cache_epochs = carry.cache_epochs
        for row in (() if carry is not None else shared['meta'].get('inventory_cache', ())):
            stamp = row['fetched_at']
            if stamp not in epochs:
                epochs[stamp] = datetime.fromisoformat(stamp).timestamp() if stamp is not None else None
            self.cache_epochs.append((row, epochs[stamp]))
        self.blob = None
        self.lock = threading.Lock()

    def view(self, shared, now):
        fresh = dict(request_id=ident('request'), generated_at=iso(now))
        if 'inventory_cache' in self.shared['meta']:
            fresh['inventory_cache'] = [dict(row, age_s=max(0, now-epoch) if epoch is not None else None)
                                        for row, epoch in self.cache_epochs]
        if shared:
            return dict(self.shared, meta=dict(self.shared['meta'], **fresh))
        with self.lock:
            if self.blob is None:
                self.blob = pickle.dumps(self.shared, protocol=pickle.HIGHEST_PROTOCOL)
        result = pickle.loads(self.blob)
        result['meta'].update(fresh)
        return result


def _scope_cache(scopes, snapshot, now, previous=(), *, timestamp=iso):
    """Carry unchanged scope templates, without retaining entire snapshots.

    Re-evaluate future timestamps on each build, including after clock rollback.
    Age is projected only in the response view, never mutated on a carried row.
    """
    old = {entry[0]['scope_id']: entry for entry in previous}
    saved_results = (snapshot or {}).get('scope_results', {})
    result, formatted = [], {}
    for scope in scopes:
        sid = scope['id']
        saved = saved_results.get(sid, {})
        fetched = saved.get('last_success_at')
        if fetched is None and saved.get('complete'):
            fetched = saved.get('observed_at')
        if type(fetched) not in (int, float) or not math.isfinite(fetched) or fetched > now:
            fetched = None
        incomplete = not bool(saved.get('complete')) or fetched is None
        entry = old.get(sid)
        if entry is None or entry[1] != fetched or entry[0]['incomplete'] != incomplete:
            if fetched not in formatted:
                formatted[fetched] = timestamp(fetched) if fetched is not None else None
            entry = (dict(scope_id=sid, fetched_at=formatted[fetched], age_s=None,
                          incomplete=incomplete), fetched)
        result.append(entry)
    return result


def _next_flip(stamps, ttls, now):
    """min(x + d >= now) over numeric stamps x and thresholds d: a `0 <= now - x <= d` test can change its answer
    only when the clock crosses x or x + d (at x + d itself it still holds: it flips just after, and >= keeps
    the bound at or before that). Each bound is FLIP_EARLY_S early: provenance compares the clock with x + d
    after an ISO round trip, which rounds to the microsecond."""
    best = math.inf
    seen_int, seen_float = set(), set()
    for x in stamps:
        if type(x) not in (int, float):
            continue
        # Equal ints/floats can have different addition rounding at large values.
        seen = seen_int if type(x) is int else seen_float
        if x in seen:
            continue
        seen.add(x)  # most states share a collection timestamp
        try:
            if not math.isfinite(x):
                continue
        except OverflowError:  # an int beyond float range: its thresholds are never reached
            continue
        for d in ttls:
            # Bounds in (now - FLIP_EARLY_S, now] stay: they end the memo at once, until the clock passes x + d.
            if now <= x + d and x + d - FLIP_EARLY_S < best:
                best = x + d - FLIP_EARLY_S
    return best


_LIVENESS_ONLY = dict(processed_at=None, cycle=None, absent_cycles=None, healthy_cycles=None)


def _same_state(a, b):
    """Runner states equal but for the collector's per-cycle bookkeeping: ``health.advance`` reads these, the
    projection never does. Of them the inventory shows only ``cycle`` (as provenance ``collection_id``), which
    ``_inventory`` patches on a carried row."""
    if a == b:
        return True
    if type(a) is not dict or type(b) is not dict:
        return False
    left, right = a.copy(), b.copy()
    left.update(_LIVENESS_ONLY)
    right.update(_LIVENESS_ONLY)
    return left == right


_STATE_KEYS = frozenset(State.__dataclass_fields__)
_STATE_VALUES = itemgetter(*(key for key in State.__dataclass_fields__ if key not in _LIVENESS_ONLY))


def _state_signature(state):
    # The getter proves projection keys exist; length plus the four excluded
    # bookkeeping keys then proves the exact schema, without a full key-set scan.
    if (len(state) == len(_STATE_KEYS) and 'processed_at' in state and 'cycle' in state
            and 'absent_cycles' in state and 'healthy_cycles' in state):
        try:
            return _STATE_VALUES(state)
        except KeyError:
            pass
    # Keep unknown/missing keys: ignoring them would hide a State constructor error.
    normalized = state.copy()
    normalized.update(_LIVENESS_ONLY)
    return normalized


def _carry_aligned(snap, carry, built, same_hosts, now, rows, projections, provenance):
    """An unchanged membership/order needs no block rebuilding or per-block reduction.

    Keep entries and their original leases; only changed rows go through the
    authoritative projection. Never mutate the previous generation's arrays.
    """
    ids, previous = carry.vector
    states = snap.get('states', {})
    sources = snap['runners']
    signatures = list(map(_state_signature, map(states.__getitem__, ids)))
    dirty = [i for i, (entry, src, signature) in enumerate(zip(previous, sources, signatures))
             if not (entry[5] <= now < entry[6] and now < entry[5] + ROWS_MAX_S
                     and src.get('host_id') in same_hosts
                     and entry[7] == signature and entry[0] == src)]
    built.rows = carry.rows.copy()
    offset, provenance_offset = len(rows), len(provenance)
    for i in dirty:
        yield sources[i]
    # The ordinary row path appended computed rows. Reassemble in snapshot order.
    del rows[offset:]
    del projections[offset:]
    del provenance[provenance_offset:]
    entries = list(previous)
    for i in dirty:
        entries[i] = built.rows[ids[i]]
    rows.extend(map(itemgetter(2), entries))
    projections.extend(map(itemgetter(3), entries))
    provenance.extend(p if p['collection_id'] == states[p['source_id']]['cycle']
                      else {**p, 'collection_id': states[p['source_id']]['cycle']}
                      for p in map(itemgetter(4), entries) if p is not None)
    count, hosts = carry.reduction
    if len(dirty) > len(entries) // 2:
        # Clock/lease flips can invalidate almost the whole vector: one full
        # reduction is cheaper than subtracting and adding two large subsets.
        count, hosts = _row_counts(rows, projections, states)
    elif dirty:
        old_entries = [previous[i] for i in dirty]
        new_entries = [entries[i] for i in dirty]
        before, _ = _row_counts(list(map(itemgetter(2), old_entries)),
                               list(map(itemgetter(3), old_entries)),
                               {entry[0]['id']: entry[1] for entry in old_entries})
        after, _ = _row_counts(list(map(itemgetter(2), new_entries)),
                              list(map(itemgetter(3), new_entries)), states)
        count = {key: value + after[key] - before[key] for key, value in count.items()}
        hosts = {row['host_id'] for row in rows if row['host_id']}
    built.vector = (ids, entries)
    built.reduction = (count, hosts)


def _carry_sources(snap, carry, built, host_results, maintenance, now, rows, projections, provenance):
    """Yield dirty blocks to the ordinary row path; carry equal blocks in C-sized batches.

    Retain the ORIGINAL row computation times and flip bounds, not the latest build
    time. A carried block never refreshes its own lease. The caller still owns the
    global 30-second ceiling, configuration and snapshot-currentness invalidation.
    """
    sources = snap['runners'] if snap else []
    if built is None or len({src['id'] for src in sources}) != len(sources):
        yield from sources
        return
    inputs = {}
    for src in sources:
        hid = src.get('host_id')
        if hid not in inputs:
            inputs[hid] = (host_results.get(hid), maintenance.get(hid, {}))
    built.hosts.update(inputs)
    same_hosts = {hid for hid, value in inputs.items()
                  if carry is not None and carry.hosts.get(hid, _NO_CARRY) == value}
    if (snap and carry is not None and carry.vector is not None
            and carry.vector[0] == list(map(itemgetter('id'), sources))):
        yield from _carry_aligned(snap, carry, built, same_hosts, now, rows, projections, provenance)
        return
    # Keep sparse refreshes from dirtying the entire fleet: a 5% scattered
    # refresh touches every 64-row block, but fewer than half of eight-row blocks.
    # Clean blocks retain their reductions/provenance; dirty ones still carry rows.
    block_size = 8
    for index, start in enumerate(range(0, len(sources), block_size)):
        chunk = sources[start:start + block_size]
        states = [_state_signature(snap['states'][src['id']]) for src in chunk]
        old = carry.blocks[index] if carry is not None and index < len(carry.blocks) else None
        if (old is not None and old[5] <= now < old[6] and old[7] <= same_hosts
                and old[0] == chunk and old[1] == states):
            built.rows.update(old[2])
            rows.extend(old[3]); projections.extend(old[4])
            cycles = [snap['states'][src['id']]['cycle'] for src in chunk]
            if cycles != old[8]:
                patched = [dict(p, collection_id=snap['states'][p['source_id']]['cycle'])
                           for p in old[9]]
                old = (*old[:8], cycles, patched, old[10])
            provenance.extend(old[9])
            built.blocks.append(old)
            continue
        offset = len(rows)
        provenance_offset = len(provenance)
        for src, signature in zip(chunk, states):
            rid, hid = src['id'], src.get('host_id')
            entry = carry.rows.get(rid) if carry is not None else None
            if (entry is not None and hid in same_hosts
                    and entry[5] <= now < entry[6] and now < entry[5] + ROWS_MAX_S
                    and entry[0] == src and entry[7] == signature):
                built.rows[rid] = entry
                rows.append(entry[2]); projections.append(entry[3])
                if entry[4] is not None:
                    previous = entry[4]
                    cycle = snap['states'][rid]['cycle']
                    provenance.append(previous if previous['collection_id'] == cycle
                                      else dict(previous, collection_id=cycle))
            else:
                yield src
        entries = {src['id']: built.rows[src['id']] for src in chunk}
        floor = max(entry[5] for entry in entries.values())
        deadline = min(min(entry[6], entry[5] + ROWS_MAX_S) for entry in entries.values())
        built.blocks.append((chunk, states, entries, rows[offset:], projections[offset:],
                             floor, deadline, {src.get('host_id') for src in chunk},
                             [snap['states'][src['id']]['cycle'] for src in chunk],
                             provenance[provenance_offset:],
                             _row_counts(rows[offset:], projections[offset:], snap['states'])))


def _row_counts(rows, projections, states):
    # Dirty blocks need all six counts: reduce them together instead of walking
    # the same projections once per metric and materializing a current-row list.
    online = busy = verified = unverified = issues = 0
    hosts = set()
    for row, p in zip(rows, projections):
        ready = p.ready
        verified += ready
        issues += ('source_unavailable' in p.reasons or p.health in
                   ('missing', 'offline', 'unavailable', 'degraded', 'stale', 'unknown', 'suspected_offline'))
        if (p.freshness == 'fresh' and not states[row['id']].get('source_error')
                and p.registration == 'online'):
            online += 1
            busy += p.activity == 'busy'
            unverified += not ready
        if row['host_id']:
            hosts.add(row['host_id'])
    return (dict(registrations=len(rows), online=online, busy=busy, verified_ready=verified,
                 readiness_unverified=unverified, issues=issues), hosts)


def _file_key(path):
    out = []
    for name in (path, path + '-wal'):
        try:
            st = os.stat(name)
        except FileNotFoundError:
            out.append(None)
        else:
            out.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
    return tuple(out)


def _fingerprint(config):
    """Digest of the whole config (a Service gets a fresh copy per call), or None when it holds a type marshal
    cannot encode: then nothing is memoized."""
    try:
        return hashlib.blake2b(marshal.dumps(config), digest_size=16).digest()
    except ValueError:
        return None


class _NoAccounting:
    """Stand-in for core's ``loop_accounting.Pass`` outside a Hermes runtime (or on an older core)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def skip(self):
        pass

    def change(self, changed=True):
        pass

    def fallback(self, fell_back=True):
        pass

    def rows(self, n):
        pass


def _accounted_pass(name):
    """One P1 loop-accounting pass (core ``hermes_cli.loop_accounting``), or a no-op without it."""
    try:
        from hermes_cli.loop_accounting import pass_
    except Exception:  # outside a Hermes runtime, or a core without P1
        return _NoAccounting()
    return pass_(name)


class Service:
    def __init__(self,path,config,*,clock=time.time,fingerprint=None):
        self.path,self.config,self.clock=path,config,clock
        # The caller's precomputed config_fingerprint(config) (the dashboard caches it with the parsed config).
        self._fingerprint=fingerprint

    @staticmethod
    def config_fingerprint(config):
        return _fingerprint(config)

    def _snapshot(self):
        """The collector snapshot. It is shared between calls (see ``_read``): never mutate it."""
        return self._owned(self._read().snapshot)

    def _owned(self, snapshot):
        owner={k:self.config[k] for k in ('owner_gateway_id','owner_profile','owner_epoch','config_revision')}
        if snapshot and snapshot.get('owner') != owner:
            raise RuntimeError('owner_conflict')
        return snapshot

    def _read(self):
        """The decoded snapshot and maintenance overlay, re-read only when the state file's key moved."""
        path = str(self.path)
        now = time.monotonic()
        aurora = aurora_runners_config(self.path)
        if aurora is not None:
            cp = RunnersCPClient(*aurora)
            with _MEMO_LOCK:
                memo = _READS.get(path)
            if memo is not None and isinstance(memo.key, tuple) and memo.key and memo.key[0] == 'aurora' and 0 <= now - memo.read_at < 2.0:
                return memo
            prev_etag = memo.key[1] if (memo is not None and isinstance(memo.key, tuple) and len(memo.key) >= 2 and memo.key[0] == 'aurora') else None
            res = cp.get_cache('snapshot', if_none_match=prev_etag, include_maintenance=True)
            etag = res.get('etag') or ''
            maint_rows = res.get('maintenance')
            overlay = tuple((r[0], r[1]) for r in maint_rows) if maint_rows is not None else None
            if res.get('unchanged') and memo is not None:
                text, snapshot, generation = memo.text, memo.snapshot, memo.generation
            else:
                text = res.get('payload')
                if memo is not None and memo.text == text:
                    snapshot, generation = memo.snapshot, memo.generation
                else:
                    snapshot, generation = (_decode_snapshot(text) if text else None), next(_GENERATION)
            fresh = _Read(('aurora', etag), now, text, snapshot, generation, overlay)
            with _MEMO_LOCK:
                if path not in _READS and len(_READS) >= MEMO_PATHS_MAX:
                    oldest = next(iter(_READS))
                    del _READS[oldest]
                    _RESULTS.pop(oldest, None)
                _READS[path] = fresh
            return fresh
        key = _file_key(path)  # before the read: a write racing it moves the key again
        with _MEMO_LOCK:
            memo = _READS.get(path)
        if memo is not None and memo.key == key and 0 <= now - memo.read_at < REUSE_MAX_S:
            return memo
        db=connect(self.path)
        try:
            row=db.execute("SELECT payload FROM collector_cache WHERE key='snapshot'").fetchone()
            overlay=None
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='repair_domain_maintenance'").fetchone():
                overlay=tuple(db.execute('SELECT entity_id,payload FROM repair_domain_maintenance ORDER BY entity_id'))
        finally:
            db.close()
        text = row[0] if row else None
        if memo is not None and memo.text == text:
            snapshot, generation = memo.snapshot, memo.generation  # rewritten, not changed: no decode
        else:
            snapshot, generation = (_decode_snapshot(text) if text else None), next(_GENERATION)
        fresh = _Read(key, now, text, snapshot, generation, overlay)
        with _MEMO_LOCK:
            if path not in _READS and len(_READS) >= MEMO_PATHS_MAX:
                oldest = next(iter(_READS))
                del _READS[oldest]
                _RESULTS.pop(oldest, None)
            _READS[path] = fresh
        return fresh

    def _meta(self,snapshot,*,shared=False,cache_epochs=None):
        # shared=True (a memoized build): coverage and source errors stay the shared snapshot's own (never mutated
        # here or by a reader), provenance entries are copied one level (their state is set below).
        copy = (lambda v: v) if shared else deepcopy
        prov = (lambda v: [dict(p) for p in v]) if shared else deepcopy
        now=self.clock(); c=self.config; at=snapshot['at'] if snapshot else None
        ttl=c['thresholds']['inventory_stale_seconds']
        cache = []
        formatted = {}
        def timestamp(value):
            if value is None:
                return None
            if value not in formatted:
                formatted[value] = iso(value)
            return formatted[value]
        if cache_epochs is None:
            cache_epochs = _scope_cache(c['scopes'], snapshot, now, timestamp=timestamp)
            cache = [dict(row, age_s=now-epoch if epoch is not None else None)
                     for row, epoch in cache_epochs]
        else:
            cache = [row for row, _ in cache_epochs]
        return dict(inventory_cache=cache, contract_version=1,request_id=ident('request'),owner=dict(gateway_id=c['owner_gateway_id'],profile=c['owner_profile'],owner_epoch=c['owner_epoch'],config_revision=c['config_revision']),
                    generated_at=timestamp(now),observed_at=timestamp(at),expires_at=timestamp(at+ttl) if at is not None else None,
                    freshness=('fresh' if 0<=now-at<=ttl else 'stale') if at is not None else 'unknown',
                    provenance=prov(snapshot['provenance']) if snapshot else [],coverage=copy(snapshot['coverage']) if snapshot else [],source_errors=copy(snapshot['source_errors']) if snapshot else [])

    def inventory(self, *, shared=False):
        """The inventory. ``shared=True`` returns the memoized result itself: the caller must not mutate it."""
        if not self.config['features']['observe']:
            raise RuntimeError('feature_disabled')
        with _accounted_pass('runners.inventory') as acct:
            read = self._read()
            snap = self._owned(read.snapshot)
            fingerprint = self._fingerprint if self._fingerprint is not None else _fingerprint(self.config)
            path, now = str(self.path), self.clock()
            key = (read.generation, read.overlay, fingerprint)
            with _MEMO_LOCK:
                memo = _RESULTS.get(path)
            if (fingerprint is not None and memo is not None and memo.key == key
                    and memo.built_at <= now < memo.until):
                acct.skip()
                return memo.view(shared, now)
            acct.change(memo is None or memo.key != key)
            acct.fallback(memo is not None and memo.key == key)  # a flip instant or the REUSE_MAX_S ceiling
            if fingerprint is None:
                return self._inventory(snap, read.overlay)  # no memo: the caller owns a deep result
            # Rows of an earlier build carry over while their inputs are equal (but for liveness-only fields) and
            # none of their own time comparisons has flipped since they were computed (see _inventory).
            carry = memo.carry if memo is not None and memo.key[2] == fingerprint else None
            # Rows share nested values with the shared snapshot here: the memo hands out only pickled copies
            # or, to read-only callers, the shared result (see _Result.view).
            result, rows = self._inventory(snap, read.overlay, copy_rows=False, carry=carry, now=now)
            acct.rows(rows.computed)
            until = min(self._flips(snap, result['data']['hosts'], now), now + REUSE_MAX_S)
            # A late carried build must not extend original row leases through a
            # result-memo hit. Blocks already aggregate their original deadlines.
            if rows.blocks:
                until = min(until, min(block[6] for block in rows.blocks))
            elif rows.rows:
                until = min(until, min(min(entry[6], entry[5] + ROWS_MAX_S) for entry in rows.rows.values()))
            fresh = _Result(key, now, until, result, rows)
            with _MEMO_LOCK:
                # A concurrent cold-path read may have evicted/replaced our read
                # while we built. Do not resurrect an orphan result cache entry.
                if _READS.get(path) is read:
                    _RESULTS[path] = fresh
            return fresh.view(shared, now)

    def _ttl(self, name):
        v = self.config['thresholds'].get(name)
        return v if type(v) in (int, float) and math.isfinite(v) else 0

    def _host_flip(self, host_result, maintenance, now):
        """The earliest instant at or after ``now`` at which a comparison of the clock with this host's evidence
        or maintenance can change its answer (the host result's, its facts' and its evidence's timestamps against
        0, the host threshold and the tools' 900 s; the maintenance expiry)."""
        stamps = []
        if host_result:
            stamps.append(host_result.get('at'))
            facts = host_result.get('facts') or {}
            stamps.extend(v for k, v in facts.items() if k.endswith('_at'))
            for items in (facts.get('operational_evidence') or {}).values():
                for item in items:
                    stamps.extend((item.get('observed_at'), item.get('recorded_at')))
        flip = _next_flip(stamps, (0, self._ttl('host_stale_seconds'), TOOLS_TTL_S), now)
        expires = (maintenance or {}).get('expires_at') if (maintenance or {}).get('state') == 'active' else None
        if expires:
            at = datetime.fromisoformat(expires.replace('Z', '+00:00')).timestamp()
            if at >= now:
                flip = min(flip, at)
        return flip

    def _flips(self, snap, hosts, now):
        """The earliest instant at or after ``now`` at which a time comparison in ``_inventory`` can change its
        answer: the snapshot's and each runner state's timestamp against 0 and the inventory threshold, the expiry of
        each fresh provenance entry of the snapshot's own, and each
        host's evidence and maintenance (``_host_flip``)."""
        ttls = (0, self._ttl('inventory_stale_seconds'))
        flips = [_next_flip([snap.get('at')] if snap else [], ttls, now)]
        if snap:
            flips.append(_next_flip([state.get('at') for state in snap.get('states', {}).values()], ttls, now))
            # The collector's own provenance entries: a fresh one turns stale once the clock passes its expiry.
            expiries = []
            for item in snap.get('provenance') or ():
                if type(item) is dict and item.get('state') == 'fresh' and type(item.get('expires_at')) is str:
                    try:
                        expiries.append(datetime.fromisoformat(item['expires_at'].replace('Z', '+00:00')).timestamp())
                    except (ValueError, OverflowError, OSError):
                        pass
            flips.append(_next_flip(expiries, (0,), now))
            # Every host result, mapped to a configured host or not (a row may name any host id).
            maintenance = {host['id']: host.get('maintenance') for host in hosts}
            for hid, result in snap.get('host_results', {}).items():
                flips.append(self._host_flip(result, maintenance.get(hid), now))
        flips.extend(self._host_flip(None, host.get('maintenance'), now) for host in hosts)
        return min(flips)

    def _inventory(self, snap, overlay=_UNREAD, *, copy_rows=True, carry=_NO_CARRY, now=None):
        """The inventory. With ``carry`` (an earlier build's ``_Carry`` or None) it also returns this build's
        ``_Carry``, and reuses each runner row whose inputs equal the carried ones (see ``inventory``)."""
        tracked = carry is not _NO_CARRY
        cache_epochs = (_scope_cache(self.config['scopes'], snap, now,
                                    carry.cache_epochs if carry not in (_NO_CARRY, None) else ())
                        if tracked else None)
        meta=self._meta(snap, shared=not copy_rows, cache_epochs=cache_epochs); c=self.config; rows=[]; projections=[]
        # Collection timestamps repeat across rows. Bound this build-local cache;
        # typed keys preserve numeric representation at datetime boundaries.
        stamp = lru_cache(maxsize=256, typed=True)(iso)
        hosts=deepcopy(c['hosts'])
        if overlay is _UNREAD:
            overlay = self._read().overlay
        if overlay is not None:
            maintenance={entity_id:json.loads(payload) for entity_id,payload in overlay}
            for host in hosts:
                host['maintenance']=maintenance.get(host['resource_id'],host['maintenance'])
        for host in hosts:
            m=host['maintenance']
            if m['state']=='active' and datetime.fromisoformat(m['expires_at'].replace('Z','+00:00')).timestamp()<=self.clock():
                host['maintenance']=dict(state='inactive',reason=None,expires_at=None)
        policy=Policy(inventory_ttl=c['thresholds']['inventory_stale_seconds'],host_ttl=c['thresholds']['host_stale_seconds'])
        current = meta['freshness'] == 'fresh'
        host_results = snap.get('host_results', {}) if snap else {}
        built = _Carry(current, now) if tracked else None
        if built is not None:
            built.cache_epochs = cache_epochs
        if carry is _NO_CARRY or (carry is not None and carry.current != current):
            carry = None
        host_flip = {}  # host id -> _host_flip
        # Preserve first-match semantics even for callers supplying duplicate host ids.
        maintenance_by_host = {}
        for host in hosts:
            maintenance_by_host.setdefault(host['id'], host['maintenance'])
        for src in _carry_sources(snap, carry, built, host_results, maintenance_by_host,
                                  now, rows, projections, meta['provenance']):
            rid, hid = src['id'], src.get('host_id')
            observed = snap['states'][rid]
            maintenance=maintenance_by_host.get(hid, {})
            if tracked:
                inputs = (host_results.get(hid), maintenance)
                built.hosts[hid] = inputs
                built.computed += 1
            # Only top-level keys of a row are set below: a memoized build (copy_rows=False) may share the rest.
            row=deepcopy(src) if copy_rows else dict(src)
            checks, ready=readiness(c,row,host_results,self.clock(), snapshot_current=current)
            # This is host projection data, never provider-supplied runner data.
            row.pop('operational_evidence', None)
            row.pop('readiness_evidence', None)
            causes = readiness_evidence(c, row, host_results, self.clock(), checks, snapshot_current=current)
            if causes is not None:
                row['readiness_evidence'] = causes
            operational = operational_evidence(c, row, host_results, self.clock(), snapshot_current=current)
            if operational:
                row['operational_evidence'] = operational
            host=host_results.get(hid,{})
            until=(datetime.fromisoformat(maintenance['expires_at'].replace('Z','+00:00')).timestamp()
                   if maintenance.get('state')=='active' else None)
            p=project(State(**observed),now=self.clock(),policy=policy,checks=checks,management=host.get('management','unknown'),host_at=host.get('at'),maintenance_until=until)
            row.update(registration=p.registration,activity=p.activity,freshness=p.freshness,readiness=ready)
            rows.append(row); projections.append(p)
            at = observed.get('at')
            provenance = None
            if at is not None:
                provenance = dict(
                    source_id=row['id'], collection_id=observed['cycle'],
                    observed_at=stamp(at), expires_at=stamp(at+policy.inventory_ttl),
                    state='fresh' if p.freshness == 'fresh' and not observed.get('source_error') else 'stale',
                    observation_ids=row['observation_ids'])
                meta['provenance'].append(provenance)
            if tracked:
                if hid not in host_flip:
                    host_flip[hid] = self._host_flip(host_results.get(hid), maintenance, now)
                flip = min(host_flip[hid], _next_flip((observed.get('at'),), (0, policy.inventory_ttl), now))
                built.rows[rid] = (src, observed, row, p, provenance, now, flip, _state_signature(observed))
        # Many rows share an expiry. Cache parsing within this build only; the
        # clock is still checked for every row and no threshold is rounded.
        expiry_times = {}
        # Retained row provenance is immutable; freshness overlays copy on write.
        for provenance_index, provenance in enumerate(meta['provenance']):
            if provenance['state'] != 'fresh':
                continue
            if meta['freshness'] != 'fresh':
                meta['provenance'][provenance_index] = dict(provenance, state='stale')
                continue
            clock = self.clock()
            expires = provenance['expires_at']
            if expires not in expiry_times:
                expiry_times[expires] = datetime.fromisoformat(expires.replace('Z', '+00:00')).timestamp()
            if clock > expiry_times[expires]:
                meta['provenance'][provenance_index] = dict(provenance, state='stale')
        # online/busy/unverified describe CURRENT evidence (plan §3/§5: stale inventory keeps
        # last-known values per row but never counts as live); same rule as the Desktop chip.
        if built is not None and built.reduction is not None:
            count, mapped_hosts = built.reduction
        elif built is not None and built.blocks:
            count = dict.fromkeys(built.blocks[0][10][0], 0)
            mapped_hosts = set()
            for block in built.blocks:
                contribution, host_ids = block[10]
                for name, value in contribution.items():
                    count[name] += value
                mapped_hosts.update(host_ids)
        else:
            count, mapped_hosts = _row_counts(rows, projections, snap['states'] if snap else {})
        if built is not None:
            built.reduction = (count, mapped_hosts)
            if built.vector is None and len(built.rows) == len(rows):
                ids = list(map(itemgetter('id'), rows))
                built.vector = (ids, list(map(built.rows.__getitem__, ids)))
        count = dict(count, mapped_hosts=len(mapped_hosts), host_capacity=None)
        state='loading' if not snap else ('ready' if snap['collection']['state']=='complete' else 'partial')
        if snap and any(p['state']!='fresh' for p in meta['provenance']): state='partial'
        if not c['scopes']: state='not_configured'
        if snap and meta['freshness']=='stale': state='owner_disconnected'
        for host in hosts:
            evidence=(snap or {}).get('host_results',{}).get(host['id'])
            at = evidence['at'] if evidence else None
            fresh = at is not None and 0 <= self.clock()-at <= policy.host_ttl
            if fresh:
                host['management']=evidence['management']
            host['observation_ids'] = list(evidence.get('observation_ids', [])) if evidence else []
            meta['provenance'].append(dict(
                source_id=host['resource_id'], collection_id=None,
                observed_at=iso(at) if at is not None else None,
                expires_at=iso(at+policy.host_ttl) if at is not None else None,
                state=('fresh' if evidence['management']=='reachable' else 'unavailable') if fresh else ('stale' if evidence else 'unknown'),
                observation_ids=host['observation_ids']))
        count['issues'] += sum(host['id'] in mapped_hosts and host['management']=='unreachable' for host in hosts)
        data=dict(state=state,collection=snap['collection'] if snap else None,counts=count,hosts=hosts,runners=rows,scopes=c['scopes'],providers=c['providers'],targets=c['execution_targets'])
        if tracked:
            return dict(meta=meta,data=data), built
        return dict(meta=meta,data=data)

    def inspect(self,runner_id,history_limit=100,*,principal=None):
        validate('InspectRequest',dict(runner_id=runner_id,history_limit=history_limit))
        if not self.config['features']['observe']:
            raise RuntimeError('feature_disabled')
        snap=self._snapshot()
        inventory=self._inventory(snap)
        runner=next((r for r in inventory['data']['runners'] if r['id']==runner_id),None)
        if runner is None: raise KeyError('not_found')
        aurora = aurora_runners_config(self.path)
        if aurora is not None:
            cp = RunnersCPClient(*aurora)
            observations = cp.request(
                "GET",
                "/v1/stores/runners/records/by-entity",
                params={"namespace": cp.namespace, "kind": "Observation", "entity_id": runner_id, "limit": history_limit},
            ).get("records", [])
            incidents = cp.request(
                "GET",
                "/v1/stores/runners/records/by-entity",
                params={"namespace": cp.namespace, "kind": "Incident", "entity_id": runner_id, "limit": 100},
            ).get("records", [])
            repairs = []
            if principal and self.config['features']['repair_sessions']:
                scope = 'host:' + runner['host_id'] if runner.get('host_id') else 'runner:' + runner_id
                owner = json.dumps(inventory['meta']['owner'], sort_keys=True, separators=(',', ':'), ensure_ascii=True)
                qres = cp.request(
                    "POST",
                    "/v1/stores/runners/repairs/records/query",
                    payload={"namespace": cp.namespace, "mode": "by_scope", "scope": scope, "principal": principal, "owner": owner, "limit": 100},
                )
                repairs = [json.loads(p) for p in qres.get("rows", [])]
        else:
            db=connect(self.path)
            try:
                # JSON filtering occurs before LIMIT; do not silently lose older matching rows.
                observations=[json.loads(r[0]) for r in db.execute(OBSERVATION_HISTORY_SQL,(runner_id,history_limit))]
                incidents=[json.loads(r[0]) for r in db.execute(INCIDENT_HISTORY_SQL,(runner_id,100))]
                repairs=[]
                if principal and self.config['features']['repair_sessions'] and db.execute("SELECT 1 FROM sqlite_master WHERE name='repair_domain_records'").fetchone():
                    scope='host:'+runner['host_id'] if runner.get('host_id') else 'runner:'+runner_id
                    owner=json.dumps(inventory['meta']['owner'],sort_keys=True,separators=(',',':'),ensure_ascii=True)
                    repairs=[json.loads(r[0]) for r in db.execute('SELECT payload FROM repair_domain_records WHERE scope=? AND principal=? AND owner=? ORDER BY rowid DESC LIMIT 100',(scope,principal,owner))]
            finally: db.close()
        monitoring, jobs = self._job_evidence(snap, runner, history_limit)
        return dict(meta=inventory['meta'],data=dict(runner=runner,observations=observations,incidents=incidents,repairs=repairs,jobs=[],job_monitoring=monitoring,observed_jobs=jobs))

    def _job_evidence(self, snap, runner, limit):
        """External observations are not dispatched Job records or health proof."""
        sid=runner['scope_id']; evidence=snap.get('job_results', {}).get(sid)
        configured=snap.get('job_monitoring_scopes')
        at=evidence.get('observed_at') if evidence else None
        ttl=self.config['thresholds']['inventory_stale_seconds']
        fresh=at is not None and 0<=self.clock()-at<=ttl
        state,reason='unknown','not_observed'
        if configured is not None and sid not in configured:
            state,reason='not_configured','not_configured'
            evidence=None; at=None
        elif evidence and configured is not None:
            error=evidence.get('error')
            if not fresh: state,reason='unknown','stale_evidence'
            elif error=='forbidden': state,reason='forbidden',error
            elif evidence['complete'] or error=='enrichment_truncated':
                state,reason='configured',error or 'bounded_query_complete'
            else: state,reason='unavailable',error or 'incomplete'
        monitoring=dict(state=state,reason_code=reason,observed_at=iso(at) if at is not None else None,
                        expires_at=iso(at+ttl) if at is not None else None)
        rows=[]
        for row in (evidence or {}).get('rows', []):
            if row['runner_id'] != runner['provider_runner_id']:
                continue
            rows.append(dict(row, observed_at=iso(at), expires_at=iso(at+ttl),
                url=f"https://github.com/{row['repository']}/actions/runs/{row['run_id']}/job/{row['job_id']}"))
            if len(rows)>=limit: break
        return monitoring, rows if limit else []

    def refresh(self,request):
        request=validate('RefreshRequest',request)
        inv=self.inventory(); c=self.config
        allowed={s['id'] for s in c['scopes']}|{h['resource_id'] for h in c['hosts']}|{r['id'] for r in inv['data']['runners']}
        if not set(request['target_ids'])<=allowed: raise ValueError('unsafe_target')
        targets=json.dumps(sorted(request['target_ids'])); now=self.clock()
        aurora = aurora_runners_config(self.path)
        if aurora is not None:
            cp = RunnersCPClient(*aurora)
            try:
                res = cp.refresh_request(request['idempotency_key'], targets, ident('collection'), now)
            except CPHTTPError as exc:
                if exc.status == 409:
                    raise ValueError(exc.detail or 'idempotency_conflict') from exc
                if exc.status == 429:
                    raise RuntimeError(exc.detail or 'rate_limited') from exc
                raise
            return dict(meta=inv['meta'], data=dict(id=res['id'], state=res['state'], target_ids=request['target_ids']))
        db=connect(self.path,write=True)
        try:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT targets,collection_id FROM collector_request_keys WHERE key=?',(request['idempotency_key'],)).fetchone()
            if old and old[0]!=targets: raise ValueError('idempotency_conflict')
            row=db.execute('SELECT id,state FROM collector_refresh WHERE id=?',(old[1],)).fetchone() if old else db.execute("SELECT id,state FROM collector_refresh WHERE targets=? AND state IN ('pending','running') ORDER BY created LIMIT 1",(targets,)).fetchone()
            if row is None:
                if db.execute("SELECT count(*) FROM collector_refresh WHERE state IN ('pending','running')").fetchone()[0]>=100: raise RuntimeError('rate_limited')
                row=(ident('collection'),'pending')
                db.execute('INSERT INTO collector_refresh VALUES (?,?,?,?)',(row[0],targets,row[1],now))
            if not old:
                if db.execute('SELECT count(*) FROM collector_request_keys').fetchone()[0]>=10000: raise RuntimeError('rate_limited')
                db.execute('INSERT INTO collector_request_keys VALUES (?,?,?,?)',(request['idempotency_key'],targets,row[0],now))
            db.commit()
            return dict(meta=inv['meta'],data=dict(id=row[0],state=row[1],target_ids=request['target_ids']))
        finally: db.close()
