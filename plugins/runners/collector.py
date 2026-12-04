"""Observe-only collection. Instantiate only in the supervised collector process.

Store transactions commit observations, reducer state and the cached snapshot
atomically. API workers never instantiate Collector. Remote adapters are injected.
"""
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
import fcntl
import json
import logging
import os
import time
import uuid

from .health import Sample, advance, Checks, Policy, disk_state
from .models import validate
from .probes.lifecycle import valid_timestamp


PRUNE_INTERVAL = 3600
# Absence retirement (Store docstring): an unbound runner the provider stopped
# listing is retired once its last listing is this old.
RETIRE_AFTER = 3600


def ident(prefix='obj'):
    return prefix + '_' + uuid.uuid4().hex


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace('+00:00', 'Z')


class OwnerLock(AbstractContextManager):
    def __init__(self, path, config, identity):
        self.path, self.config, self.identity = path, config, identity
        self.fd = None

    def __enter__(self):
        c = self.config
        if tuple(self.identity) != (c['owner_gateway_id'], c['owner_profile'], c['owner_epoch']):
            raise RuntimeError('owner_conflict')
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.fd)
            self.fd = None
            raise RuntimeError('collector_running') from None
        return self

    def __exit__(self, *_):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def operational_evidence(config, row, host_results, now, *, snapshot_current=True):
    """Project only the verified service's evidence, never host-wide guesses.

    Journal observation times belong to the source record, not the SSH poll.
    Historical label events cannot assert a present hold, even if read today.
    """
    binding = next((b for b in config['bindings']
                    if b['runner_id'] == row['id'] and b['host_id'] == row.get('host_id')), None)
    if binding is None:
        return []
    host = host_results.get(binding['host_id'], {})
    facts = host.get('facts', {})
    ttl = config['thresholds']['host_stale_seconds']
    host_at = host.get('at')
    current = (valid_timestamp(host_at, ttl) and valid_timestamp(now)
               and 0 <= now-host_at < ttl and snapshot_current)
    rows = []
    for item in facts.get('operational_evidence', {}).get(binding['service_ref'], []):
        at = item['observed_at']
        historical = item['kind'] == 'label_withdrawn'
        recorded = item['recorded_at']
        valid = ((at is None or valid_timestamp(at, 0 if historical else ttl))
                 and (recorded is None or valid_timestamp(recorded)))
        if not valid:
            at = recorded = None
        if historical:
            freshness = 'unknown'
        elif host.get('management') != 'reachable':
            freshness = 'unavailable'
        elif at is None:
            freshness = 'unknown'
        else:
            freshness = 'fresh' if (current and 0 <= now-at < ttl
                                    and (recorded is None or recorded <= now)) else 'stale'
        rows.append(dict(kind=item['kind'], source=item['source'],
                         state='unknown' if historical or not valid else item['state'], freshness=freshness,
                         observed_at=iso(at) if at is not None else None,
                         expires_at=iso(at+ttl) if at is not None and not historical else None,
                         recorded_at=iso(recorded) if recorded is not None else None))
    return rows


def readiness(config, row, host_results, now, *, snapshot_current=True):
    """Only persisted authenticated host links may consume host evidence."""
    evidence=host_results.get(row.get('host_id'), {})
    binding=next((b for b in config['bindings'] if b['runner_id']==row['id'] and b['host_id']==row.get('host_id')),None)
    if not snapshot_current or not binding or not evidence or evidence['management']!='reachable':
        return Checks(), 'not_checked'
    at=evidence['at']; ttl=config['thresholds']['host_stale_seconds']
    if not 0<=now-at<=ttl:
        return Checks(at=at), 'not_checked'
    facts=evidence['facts']; statuses={}
    free=facts.get('disk_free_bytes')
    statuses['disk']=disk_state(free/1024**3,warn_gib=config['thresholds']['disk_warn_gib'],fail_gib=config['thresholds']['disk_fail_gib']) if free is not None else 'not_checked'
    service=facts.get('services',{}).get(binding['service_ref'],'unknown')
    statuses['service']='pass' if service=='running' else ('fail' if service in ('stopped','failed','missing') else 'not_checked')
    tools_at=facts.get('tools_observed_at',at)
    for tool,value in facts.get('tools',{}).items():
        statuses['tool:'+tool]=('pass' if value else 'fail') if tools_at is not None and 0<=now-tools_at<=900 else 'not_checked'
    for item in operational_evidence(config, row, host_results, now):
        if item['kind'] == 'label_withdrawn':
            continue
        # Unknown/expired configured checks cannot silently become clear.
        key = 'operational:' + item['kind'] + ':' + item['source']
        statuses[key] = ('fail' if item['state'] == 'held' else
                         'pass' if item['state'] == 'clear' else 'not_checked') if item['freshness'] == 'fresh' else 'not_checked'
    checks=Checks(at=at,required=tuple(statuses),passed=tuple(k for k,v in statuses.items() if v=='pass'),failed=tuple(k for k,v in statuses.items() if v=='fail'),warned=tuple(k for k,v in statuses.items() if v=='warn'))
    state='fail' if checks.failed else ('warn' if checks.warned else ('pass' if set(checks.required)<=set(checks.passed) else 'not_checked'))
    return checks,state


def readiness_evidence(config, row, host_results, now, checks, *, snapshot_current=True):
    """Expose computed check causes without making another observation.

    A drained/systemd held fact is emitted only by service_evidence after
    proving configured intentional drain with loaded+disabled+inactive state.
    Pair it with stopped (never failed/missing) for the exact bound service.
    """
    binding = next((b for b in config['bindings']
                    if b['runner_id'] == row['id'] and b['host_id'] == row.get('host_id')), None)
    if binding is None:
        return None
    host = host_results.get(binding['host_id'], {})
    at = host.get('at')
    ttl = config['thresholds']['host_stale_seconds']
    if not valid_timestamp(at, ttl):
        at = None
    if not host or at is None:
        freshness = 'unknown'
    elif host.get('management') != 'reachable':
        freshness = 'unavailable'
    else:
        freshness = 'fresh' if snapshot_current and 0 <= now-at < ttl else 'stale'
    explained = []
    if freshness == 'fresh':
        for item in operational_evidence(config, row, host_results, now):
            if item['state'] != 'held' or item['freshness'] != 'fresh':
                continue
            key = 'operational:' + item['kind'] + ':' + item['source']
            if key not in checks.failed:
                continue
            explained.append(key)
            if (item['kind'], item['source']) == ('drained', 'systemd'):
                service = host.get('facts', {}).get('services', {}).get(binding['service_ref'])
                if service == 'stopped' and 'service' in checks.failed:
                    explained.append('service')
    return dict(required=list(checks.required), passed=list(checks.passed),
                failed=list(checks.failed), warned=list(checks.warned),
                hold_explained_failures=[key for key in checks.failed if key in explained],
                observed_at=iso(at) if at is not None else None,
                expires_at=iso(at+ttl) if at is not None else None, freshness=freshness)


def initialize(store):
    # Additive extension, independent of the foundation's schema version.
    if getattr(store, 'is_aurora', False):
        return
    with store.transaction():
        store.connection.execute('CREATE TABLE IF NOT EXISTS collector_cache (key TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        store.connection.execute('CREATE TABLE IF NOT EXISTS collector_refresh (id TEXT PRIMARY KEY, targets TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL)')
        store.connection.execute('CREATE TABLE IF NOT EXISTS collector_request_keys (key TEXT PRIMARY KEY, targets TEXT NOT NULL, collection_id TEXT NOT NULL, created REAL NOT NULL)')


AURORA_BUDGET_FLUSH_INTERVAL_S = 30.0
_BUDGET_LOW_REMAINING_THRESHOLD = 100


def _budget_needs_immediate_flush(prev_state, new_state):
    """Return True when ``new_state`` records a real error, backoff, or low-quota transition."""
    if not isinstance(prev_state, dict) or not isinstance(new_state, dict):
        return True
    for key, cur in new_state.items():
        if key == '@global-hourly-attempts' or not isinstance(cur, dict):
            continue
        prev = prev_state.get(key)
        if not isinstance(prev, dict):
            if cur.get('cause') is not None or (cur.get('failures') or 0) > 0:
                return True
            continue
        if cur.get('cause') is not None and cur.get('cause') != prev.get('cause'):
            return True
        if (cur.get('failures') or 0) > (prev.get('failures') or 0):
            return True
        rem = cur.get('remaining')
        prev_rem = prev.get('remaining')
        if isinstance(rem, int) and rem <= _BUDGET_LOW_REMAINING_THRESHOLD and (
                prev_rem is None or rem < prev_rem):
            return True
    return False


class Collector:
    def __init__(self, store, config, adapter, *, clock=time.time, host_probe=None,
                 max_scopes=16, tick_budget=20, monotonic=time.monotonic,
                 job_repositories=None, max_job_scopes=2, repair_service=None,
                 retire_after=RETIRE_AFTER, budget_flush_interval_s=None):
        self.store, self.config, self.adapter, self.clock = store, config, adapter, clock
        if type(retire_after) not in (int, float) or retire_after <= 0:
            raise ValueError('invalid_retire_after')
        self.retire_after = retire_after
        self.repair_service = repair_service
        self._repair_checked_at = None
        self._pruned_at = None
        if budget_flush_interval_s is None:
            self.budget_flush_interval_s = (
                AURORA_BUDGET_FLUSH_INTERVAL_S if getattr(store, 'is_aurora', False) else 0.0
            )
        else:
            self.budget_flush_interval_s = max(0.0, float(budget_flush_interval_s))
        self._last_budget_payload = None
        self._last_budget_state = None
        self._last_budget_flush_at = None
        self._pending_budget_payload = None
        self._pending_budget_state = None
        if type(max_scopes) is not int or max_scopes < 1 or tick_budget <= 0:
            raise ValueError('invalid_collection_budget')
        self.max_scopes, self.tick_budget, self.monotonic = max_scopes, tick_budget, monotonic
        self.host_probe = host_probe
        if type(max_job_scopes) is not int or not 1 <= max_job_scopes <= 10:
            raise ValueError('invalid_job_budget')
        self.job_repositories = deepcopy(job_repositories or {})
        self.max_job_scopes = max_job_scopes
        self.job_results = {}
        self.host_results, self.scope_results = {}, {}
        self.refresh_progress = {}
        self.next_scope_lane = 'active'
        initialize(store)
        if getattr(store, 'is_aurora', False):
            budget_payload = store.cp.get_cache('provider_budget').get('payload')
            if budget_payload:
                parsed_budget = json.loads(budget_payload)
                self._last_budget_state = deepcopy(parsed_budget)
                self._last_budget_payload = json.dumps(parsed_budget, sort_keys=True)
                self._last_budget_flush_at = self.monotonic()
                if hasattr(adapter, 'restore_state'):
                    adapter.restore_state(parsed_budget)
            cached_payload = store.cp.get_cache('snapshot').get('payload')
            cached = (cached_payload,) if cached_payload else None
        else:
            budget = store.connection.execute("SELECT payload FROM collector_cache WHERE key='provider_budget'").fetchone()
            if budget and hasattr(adapter, 'restore_state'):
                adapter.restore_state(json.loads(budget[0]))
            cached = store.connection.execute("SELECT payload FROM collector_cache WHERE key='snapshot'").fetchone()
        if cached:
            cached = json.loads(cached[0])
            prior, owner = cached.get('owner'), self.owner()
            if prior is not None and prior != owner:
                # A newer CAS config revision for the same owner/epoch is a
                # normal config edit: drop the old-revision observations and
                # recollect. Foreign owners, epochs or older revisions refuse.
                same = all(prior.get(k) == owner[k] for k in ('owner_gateway_id', 'owner_profile', 'owner_epoch'))
                rev = prior.get('config_revision')
                if not (same and type(rev) is int and rev < owner['config_revision']):
                    raise RuntimeError('owner_conflict')
                cached = {}
            self.host_results = cached.get('host_results', {})
            self.scope_results = cached.get('scope_results', {})
            self.refresh_progress = cached.get('refresh_progress', {})
            self.job_results = cached.get('job_results', {})
            self.next_scope_lane = cached.get('next_scope_lane', 'active')
        if hasattr(adapter, 'state_sink'):
            adapter.state_sink = self._save_budget

    def _flush_pending_budget(self, *, force=False):
        if not getattr(self.store, 'is_aurora', False) or self._pending_budget_payload is None:
            return
        if self._pending_budget_payload == self._last_budget_payload:
            self._pending_budget_payload = None
            self._pending_budget_state = None
            return
        now_m = self.monotonic()
        if not force and self._last_budget_flush_at is not None and (
                now_m - self._last_budget_flush_at) < self.budget_flush_interval_s:
            return
        self.store.cp.put_cache('provider_budget', self._pending_budget_payload)
        self._last_budget_payload = self._pending_budget_payload
        self._last_budget_state = self._pending_budget_state
        self._last_budget_flush_at = now_m
        self._pending_budget_payload = None
        self._pending_budget_state = None

    def _save_budget(self, state):
        if getattr(self.store, 'is_aurora', False):
            payload = json.dumps(state, sort_keys=True)
            if self.store._depth > 0:
                if payload != self._last_budget_payload:
                    self.store._tx_cache['provider_budget'] = payload
                    self._last_budget_payload = payload
                    self._last_budget_state = deepcopy(state)
                    self._last_budget_flush_at = self.monotonic()
                self._pending_budget_payload = None
                self._pending_budget_state = None
                return
            if payload == self._last_budget_payload:
                self._pending_budget_payload = None
                self._pending_budget_state = None
                return
            now_m = self.monotonic()
            interval = self.budget_flush_interval_s
            due = (
                self._last_budget_flush_at is None
                or interval <= 0
                or (now_m - self._last_budget_flush_at) >= interval
            )
            if due or _budget_needs_immediate_flush(self._last_budget_state, state):
                self.store.cp.put_cache('provider_budget', payload)
                self._last_budget_payload = payload
                self._last_budget_state = deepcopy(state)
                self._last_budget_flush_at = now_m
                self._pending_budget_payload = None
                self._pending_budget_state = None
            else:
                self._pending_budget_payload = payload
                self._pending_budget_state = deepcopy(state)
            return
        with self.store.transaction():
            self.store.connection.execute(
                'INSERT INTO collector_cache VALUES (?,?) ON CONFLICT(key) DO UPDATE SET payload=excluded.payload',
                ('provider_budget', json.dumps(state)))

    def _runners(self):
        # Unbounded and key-ordered: list() caps at 1000 rows and would hide
        # (and drop host_id mappings of) every runner whose key sorts later.
        return sorted(self.store.active('Runner'), key=lambda r: r['id'])

    def _retirable(self, row, state, listed_at, now):
        """Absence retirement: confirmed missing (>=2 complete enumerations without
        it), last listed more than retire_after ago, and never a bound runner."""
        if state.registration != 'missing' or listed_at is None or now - listed_at < self.retire_after:
            return False
        return not (row.get('host_id') or any(b['runner_id'] == row['id'] for b in self.config['bindings']))

    def _retire(self, ids, now, listed_at=None):
        from .store import StoreError
        remote = getattr(self.store, 'is_aurora', False)
        protected = set()
        if remote and ids:
            # Read once; CP rechecks reservations/work under its write lock.
            protected.update(self.store.cp.request('GET', '/v1/stores/runners/retirement-protected',
                params={'namespace': self.store.cp.namespace})['runner_ids'])
            protected.update(j['assigned_runner_id'] for j in self.store.active('Job'))
            protected.update(r['entity_id'] for r in self.store.active('Repair'))
        retired = []
        for rid in ids:
            if rid in protected:
                continue
            if remote and len(retired) >= 64:
                break  # Work bound, not an inventory cap; overflow stays active.
            try:
                if remote:
                    self.store.retire_runner(rid, at=now, expected_updated_at=(listed_at or {}).get(rid))
                else:
                    self.store.retire_runner(rid, at=now)
            except StoreError as error:
                if error.args == ('active_work',):
                    continue  # active Job/Repair keeps the registration
                raise
            retired.append(rid)
        if retired:
            gone = set(retired)
            # Only the empty investigation context goes; incidents with
            # transitions and other dimensions are retained independently.
            for incident in self.store.active('Incident'):
                if (incident['entity_id'] in gone and incident['dimension'] == 'investigation'
                        and not incident['transitions']):
                    self.store.put('Incident', dict(incident, resolved_at=iso(now), last_seen=iso(now)), at=now)
        return retired

    def owner(self):
        return {k:self.config[k] for k in ('owner_gateway_id','owner_profile','owner_epoch','config_revision')}

    def _targets(self, targets):
        scopes, hosts = set(), set()
        if not targets:
            return {s['id'] for s in self.config['scopes']}, {h['id'] for h in self.config['hosts']}
        runners = {r['id']:r for r in self._runners()}
        for target in targets:
            if target in runners:
                scopes.add(runners[target]['scope_id'])
                if runners[target]['host_id']: hosts.add(runners[target]['host_id'])
            for scope in self.config['scopes']:
                if target == scope['id']: scopes.add(target)
            for host in self.config['hosts']:
                if target == host['resource_id']: hosts.add(host['id'])
        return scopes, hosts

    def _hosts(self, now, force=()):
        from concurrent.futures import ThreadPoolExecutor
        if self.host_probe is None:
            return set()
        due = [h for h in self.config['hosts'] if h['id'] in force or now-self.host_results.get(h['id'], {}).get('at', -1e20)>=60]
        def collect(host):
            try:
                fresh_probe = getattr(self.host_probe, 'refresh', self.host_probe)
                facts=(fresh_probe if host['id'] in force else self.host_probe)(host)
                return host['id'], dict(at=self.clock(),management='reachable',facts=facts)
            except Exception:
                return host['id'], dict(at=self.clock(),management='unreachable',facts={})
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.host_results.update(pool.map(collect,due))
        return {h['id'] for h in due}

    def tick(self):
        # Independent status-only lane: no provider I/O or runtime dispatch is
        # required to reconcile a repair. Never infer completion from absence.
        if (self.config['features']['observe'] and
                self.config['features'].get('repair_sessions') and
                self.repair_service is not None):
            now = self.monotonic()
            if self._repair_checked_at is None or now - self._repair_checked_at >= 30:
                try:
                    self.repair_service.reconcile_all()
                except RuntimeError as exc:
                    # An unavailable optional receipt reader cannot freeze
                    # inventory. Preserve every reservation; never invent an
                    # absent/terminal receipt, start a turn, or hide CP errors.
                    if type(exc) is not RuntimeError or str(exc) not in (
                            'repair_core_unavailable', 'repair_session_store_unavailable'):
                        raise
                    logging.getLogger(__name__).warning('repair_reconciliation_unavailable:%s', exc)
                self._repair_checked_at = now
        # A failed commit must not advance the in-memory scheduler or refresh
        # progress. Provider request budgets deliberately are NOT rolled back:
        # those requests happened even when persistence failed.
        previous = deepcopy((self.host_results, self.scope_results, self.refresh_progress, self.job_results, self.next_scope_lane))
        tick_failed = False
        try:
            snapshot = self._tick()
        except BaseException:
            tick_failed = True
            self.host_results, self.scope_results, self.refresh_progress, self.job_results, self.next_scope_lane = previous
            raise
        finally:
            # Persist consumed rate budgets even when the observation transaction
            # failed. This does not persist credentials or ETag response caches.
            if hasattr(self.adapter, 'export_state') and not hasattr(self.adapter, 'state_sink'):
                self._save_budget(self.adapter.export_state())
            self._flush_pending_budget(force=tick_failed)
        if self.repair_service is not None:
            self.repair_service.reconcile_verifications()
        # Existing retention policy (Store.prune); hourly, after a committed tick.
        if self._pruned_at is None or self.monotonic() - self._pruned_at >= PRUNE_INTERVAL:
            self.store.prune(now=self.clock(), **self.config['retention'])
            self._pruned_at = self.monotonic()
        return snapshot

    def _tick(self):
        if not self.config['features']['observe']:
            raise RuntimeError('feature_disabled')
        now, cycle = self.clock(), ident('collection')
        scopes = self.config['scopes']
        # Claim the current batch before I/O. Requests arriving during collection
        # remain pending for the NEXT tick rather than falsely completing.
        if getattr(self.store, 'is_aurora', False):
            # Refresh completion is unsupported by the atomic batch. Do not claim
            # legacy pending requests and then wedge every observation tick; leave
            # their state untouched until the server supports atomic completion.
            claimed = []
        else:
            with self.store.transaction():
                claimed = list(self.store.connection.execute("SELECT id,targets,created,state FROM collector_refresh WHERE state IN ('pending','running') ORDER BY created"))
                self.store.connection.executemany("UPDATE collector_refresh SET state='running' WHERE id=?", ((r[0],) for r in claimed))
        wanted, forced_hosts = set(), set()
        if self.repair_service is not None:
            targets = self.repair_service.verification_targets()
            if targets:
                ss, hh = self._targets(targets)
                wanted.update(ss)
                forced_hosts.update(hh)
        for key, targets, created, status in claimed:
            ss, hh = self._targets(json.loads(targets))
            progress=self.refresh_progress.get(key,{'scopes':[],'hosts':[]})
            wanted.update(ss-set(progress['scopes']))
            forced_hosts.update(hh-set(progress['hosts']))
        # Bound local retries without treating them as actual provider service.
        due = [s for s in scopes if s['id'] in wanted or now-self.scope_results.get(s['id'],{}).get('attempted_at',-1e20)>=30]
        # Deferral is not service: keep its place in the fair queue even though
        # attempted_at still throttles local retries to once per poll interval.
        def served_at(scope):
            saved = self.scope_results.get(scope['id'], {})
            return saved.get('served_at', saved.get('attempted_at', -1e20)
                             if saved.get('error') not in ('budget_deferred', 'cycle_budget') else -1e20)
        due.sort(key=lambda s:(served_at(s), s['id']))
        populated = {r['scope_id'] for r in self._runners()}
        # Refresh is a fair service lane, not an unbounded priority override.
        lane_order = ('active', 'discovery', 'refresh')
        lanes = {
            # Refresh must not move populated scopes out of their regular
            # lane: repeated refresh-all requests would erase active fairness.
            'active': [s for s in due if s['id'] in populated],
            'discovery': [s for s in due if s['id'] not in populated],
            'refresh': [s for s in due if s['id'] in wanted],
        }
        def following(lane):
            return lane_order[(lane_order.index(lane) + 1) % len(lane_order)]

        # Share bounded attempts between credential references before choosing
        # the oldest unserved scope within a reference. Otherwise a large
        # backed-off credential can hide a healthy one behind the batch limit.
        # Existing persisted attempts supply the restart-safe credential cursor.
        credential_attempts = {}
        for scope in scopes:
            ref = scope['credential_ref']
            attempted = self.scope_results.get(scope['id'], {}).get('attempted_at', -1e20)
            credential_attempts[ref] = max(credential_attempts.get(ref, -1e20), attempted)
        results=[]; deadline=self.monotonic()+self.tick_budget
        lane = self.next_scope_lane
        first_lane = None
        serviced = False
        if hasattr(self.adapter,'begin_cycle'): self.adapter.begin_cycle()
        for _ in range(min(len(due), self.max_scopes)):
            if self.monotonic()>=deadline: break
            while not lanes[lane]:
                lane = following(lane)
            if first_lane is None:
                first_lane = lane
            # min is stable: scopes of a shared credential retain served_at
            # ordering, even after other scope attempts were locally deferred.
            scope = min(lanes[lane], key=lambda s: credential_attempts[s['credential_ref']])
            for queue in lanes.values():
                if scope in queue:
                    queue.remove(scope)
            credential_attempts[scope['credential_ref']] = now
            result=self.adapter.enumerate(scope)
            results.append((scope,result))
            # Try another lane after a deferral, without granting it service.
            # Actual service advances the persisted cursor; local retries must
            # not overwrite that cursor when a shared budget has run out.
            lane = following(lane)
            if result.error not in ('budget_deferred', 'cycle_budget'):
                self.next_scope_lane = lane
                serviced = True
        if first_lane is not None and not serviced:
            # With a one-attempt batch, an indefinitely deferred first lane
            # must still yield a chance to independent credentials next tick.
            self.next_scope_lane = following(first_lane)
        # Advisory job reads use the SAME adapter/cycle budget and only explicit
        # private allowlists. Failures never alter registration/health evidence.
        candidates = [(s, r) for s, r in results if r.complete and self.job_repositories.get(s['id'])]
        candidates.sort(key=lambda pair: self.job_results.get(pair[0]['id'], {}).get('observed_at', 0))
        for scope, inventory in candidates[:self.max_job_scopes]:
            if self.monotonic() >= deadline:
                break
            recent = [row['provider_runner_id'] for row in self._runners()
                      if row['scope_id'] == scope['id'] and row['activity'] == 'busy']
            jobs = self.adapter.enrich_jobs(scope, inventory.rows,
                allowed_repositories=self.job_repositories[scope['id']], recent_runner_ids=recent)
            # A cooldown is no new observation. Preserve original timestamps;
            # do not replace useful evidence with an empty advisory result.
            if jobs.error == 'enrichment_cooldown':
                continue
            self.job_results[scope['id']] = dict(rows=list(jobs.rows), complete=jobs.complete,
                error=jobs.error, observed_at=jobs.observed_at)
        probed=self._hosts(now, forced_hosts)
        for key, targets, created, status in claimed:
            progress=self.refresh_progress.setdefault(key,{'scopes':[],'hosts':[]})
            progress['scopes']=sorted(set(progress['scopes'])|{s['id'] for s,r in results})
            progress['hosts']=sorted(set(progress['hosts'])|probed)
        now=self.clock()
        ttl=self.config['thresholds']['inventory_stale_seconds']
        policy=Policy(inventory_ttl=ttl,host_ttl=self.config['thresholds']['host_stale_seconds'])
        with self.store.transaction():
            for host in self.config['hosts']:
                if host['id'] not in probed:
                    continue
                evidence = self.host_results[host['id']]
                oid = ident()
                self.store.put('Observation', dict(
                    id=oid, entity_id=host['resource_id'], dimension='management',
                    value=evidence['management'], reason_code='fixed_host_probe',
                    source_id=host['resource_id'], collected_at=iso(evidence['at']),
                    expires_at=iso(evidence['at']+policy.host_ttl),
                    evidence_summary='Bounded fixed SSH management probe',
                    error_class=None if evidence['management']=='reachable' else 'network'), at=now)
                evidence['observation_ids'] = [oid]
            old = self._runners()
            if getattr(self.store, 'is_aurora', False):
                self.store.preload_health([r['id'] for r in old])
            identities = {(r['scope_id'], r['provider_runner_id']): r for r in old}
            listed_at = self.store.put_times('Runner')
            retire = []
            coverage, provenance, errors = [], [], []
            for scope, result in results:
                sid = scope['id']
                previous_scope = self.scope_results.get(sid, {})
                last_success = previous_scope.get('last_success_at')
                if last_success is None and previous_scope.get('complete'):
                    last_success = previous_scope.get('observed_at')
                self.scope_results[sid] = dict(attempted_at=now,
                    last_success_at=result.observed_at if result.complete else last_success,
                    served_at=served_at(scope) if result.error in ('budget_deferred', 'cycle_budget') else now,
                    coverage=dict(scope_id=sid, state='complete' if result.complete else 'partial',
                                  enumerated_count=len(result.rows), provider_total_count=result.total_count,
                                  pagination_complete=result.complete, reason_code=result.error),
                    provenance=dict(source_id=sid, collection_id=cycle,
                                    observed_at=iso(result.observed_at), expires_at=iso(result.observed_at+ttl),
                                    state='fresh' if result.complete else 'unavailable', observation_ids=[]),
                    error=result.error, retry_after_seconds=result.retry_after_seconds,
                    complete=result.complete, observed_at=result.observed_at)
                seen = set()
                # Incomplete page sets cannot replace last-known evidence.
                for row in result.rows if result.complete else ():
                    row = deepcopy(row)
                    row.pop('readiness_evidence', None)
                    row.pop('operational_evidence', None)
                    previous = identities.get((sid, row['provider_runner_id']))
                    if previous is None and self.store.tombstone(row['id']) is not None:
                        # Retired identities are never re-put (Store contract) and
                        # GitHub never reuses a runner id: skip, don't fail the tick.
                        continue
                    row['host_id'] = None
                    if previous:
                        row['id'] = previous['id']
                        row['host_id'] = previous['host_id']
                    rid = row['id']; seen.add(rid)
                    oid = ident()
                    observation = dict(id=oid, entity_id=rid, dimension='registration', value=row['registration'],
                                       reason_code='provider_read', source_id=sid, collected_at=iso(result.observed_at),
                                       expires_at=iso(result.observed_at+ttl), evidence_summary='Complete scope enumeration', error_class=None)
                    row['observation_ids'] = [oid]
                    self.store.put('Observation', observation, at=now)
                    checks, row['readiness']=readiness(self.config,row,self.host_results,now)
                    if checks.at is not None:
                        check_id=ident()
                        self.store.put('Observation',dict(id=check_id,entity_id=rid,dimension='readiness',value=row['readiness'],reason_code='fixed_host_probe',source_id=sid,collected_at=iso(checks.at),expires_at=iso(checks.at+self.config['thresholds']['host_stale_seconds']),evidence_summary='; '.join(checks.failed+checks.warned) or 'Fixed disk, service and configured tool checks',error_class=None),at=now)
                        row['observation_ids'].append(check_id)
                    self.store.put('Runner', row, at=now)
                    policy=Policy(inventory_ttl=ttl,host_ttl=self.config['thresholds']['host_stale_seconds'])
                    state = advance(self.store.load_health(rid), Sample(cycle, result.observed_at, row['registration'], row['activity']), now=now, policy=policy, healthy=row['readiness']=='pass')
                    self.store.save_health(rid, state)
                for row in old:
                    if row['scope_id'] != sid or row['id'] in seen:
                        continue
                    state = advance(self.store.load_health(row['id']), Sample(cycle, result.observed_at, None, complete=result.complete, error=result.error), now=now, policy=policy, healthy=False)
                    self.store.save_health(row['id'], state)
                    if result.complete and self._retirable(row, state, listed_at.get(row['id']), now):
                        retire.append(row['id'])
            self._retire(retire, now, listed_at)
            complete=True
            for scope in scopes:
                sid=scope['id']; saved=self.scope_results.get(sid)
                if saved is None:
                    complete=False
                    coverage.append(dict(scope_id=sid,state='unknown',enumerated_count=0,provider_total_count=None,pagination_complete=False,reason_code='deferred'))
                    continue
                coverage.append(deepcopy(saved['coverage']))
                p=deepcopy(saved['provenance'])
                fresh=0<=now-saved['observed_at']<=ttl
                if p['state']=='fresh' and not fresh: p['state']='stale'
                provenance.append(p)
                complete &= saved['complete'] and fresh
                if saved['error']:
                    errors.append(dict(source_id=sid,code=saved['error'],retry_after_seconds=saved.get('retry_after_seconds'),observed_at=iso(saved['attempted_at'])))
            rows = self._runners()
            # An investigation context is not a failure assertion. Persist its
            # identity once so repeated clicks/reloads share the same context,
            # including online or readiness-unverified registrations.
            contexts = {i['entity_id']: i for i in self.store.active('Incident')
                        if i['dimension'] == 'investigation' and not i['resolved_at']}
            for entity_id in [r['id'] for r in rows] + [h['resource_id'] for h in self.config['hosts']]:
                context = contexts.get(entity_id) or dict(id=ident('incident'),
                    entity_id=entity_id, dimension='investigation', opened_at=iso(now),
                    last_seen=iso(now), resolved_at=None, transitions=[])
                context['last_seen'] = iso(now)
                self.store.put('Incident', context, at=now)
            snapshot = dict(at=now, owner=self.owner(), scope_results=deepcopy(self.scope_results),
                            collection=dict(id=cycle,state='complete' if complete else 'partial',target_ids=[]),
                            host_results=deepcopy(self.host_results),
                            next_scope_lane=self.next_scope_lane,
                            job_results={sid:dict(deepcopy(result), rows=[deepcopy(row) for row in result['rows'] if row['repository'] in self.job_repositories[sid]]) for sid,result in self.job_results.items() if self.job_repositories.get(sid)},
                            job_monitoring_scopes=sorted(sid for sid,repos in self.job_repositories.items() if repos),
                            coverage=coverage, provenance=provenance, source_errors=errors,
                            runners=rows, states={r['id']:asdict(self.store.load_health(r['id'])) for r in rows})
            refresh_updates = {}
            for key, targets, created, status in claimed:
                ss, hh=self._targets(json.loads(targets))
                progress=self.refresh_progress[key]
                attempted=ss<=set(progress['scopes']) and hh<=set(progress['hosts'])
                if not attempted:
                    # A missing probe implementation is a failed refresh, not an endless queue.
                    if hh and self.host_probe is None:
                        if getattr(self.store, 'is_aurora', False):
                            refresh_updates[key] = 'partial'
                        else:
                            self.store.connection.execute("UPDATE collector_refresh SET state='partial' WHERE id=?",(key,))
                        self.refresh_progress.pop(key,None)
                    continue
                ok=all(self.scope_results[s]['complete'] for s in ss)
                ok &= all(self.host_results[h]['management']=='reachable' for h in hh)
                state_val = 'complete' if ok else 'partial'
                if getattr(self.store, 'is_aurora', False):
                    refresh_updates[key] = state_val
                else:
                    self.store.connection.execute('UPDATE collector_refresh SET state=? WHERE id=?',(state_val,key))
                self.refresh_progress.pop(key,None)
            snapshot['refresh_progress']=deepcopy(self.refresh_progress)
            if getattr(self.store, 'is_aurora', False):
                # The supported batch contract includes cache, but not refresh
                # state transitions. Never partially commit a requested refresh.
                if refresh_updates:
                    raise RuntimeError('aurora_transaction_refresh_unsupported')
                self.store._tx_cache['snapshot'] = json.dumps(snapshot)
            else:
                self.store.connection.execute('INSERT INTO collector_cache VALUES (?,?) ON CONFLICT(key) DO UPDATE SET payload=excluded.payload', ('snapshot',json.dumps(snapshot)))
                self.store.connection.execute('DELETE FROM collector_request_keys WHERE created < ?', (now-86400,))
                self.store.connection.execute("DELETE FROM collector_refresh WHERE created < ? AND state NOT IN ('pending','running')",(now-86400,))
        return snapshot
