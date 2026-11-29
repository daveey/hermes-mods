#!/usr/bin/env python3
"""Dormant, read-only release supervision. No release, messaging or grant API exists here."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

VERSION = 1
MAX_DECISIONS = 5
MAX_RELEASES = 2  # Executor contract only; this collector cannot release anything.
HARD_HOLDS = frozenset(('approval', 'review', 'safety', 'provider_safety_refusal',
    'containment', 'private_safety', 'needs_david_physically', 'physical', 'credential',
    'permission', 'new_scope', 'explicit_stop', 'card_safety_exclusion'))
TERMINAL = frozenset(('done', 'archived', 'completed'))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def require(ok, message='invalid source contract'):
    if not ok:
        raise ValueError(message)


def text(value):
    return isinstance(value, str) and 0 < len(value) <= 2048


def private_json(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(), 'private file required')
    require(path.stat().st_mode & 0o077 == 0, 'private file permissions required')
    return json.loads(path.read_text())


def atomic_json(path, value):
    """One durable commit for cursors, queue and outbox. Never advance one without the others."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix='.supervisor-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(value, out, sort_keys=True, separators=(',', ':'))
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def lock(root):
    root = Path(root)
    require(not root.is_symlink(), 'symlink state root')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(root.stat().st_mode & 0o077 == 0, 'private state directory required')
    fd = os.open(root / 'collector.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def load_state(root) -> dict:
    path = Path(root) / 'state.json'
    if not path.exists():
        return dict(version=VERSION, sources={}, queue={}, outbox={}, operations={}, audit=[],
                    source_turn=0, queue_turn=0, failures=0, not_before=0)
    state = private_json(path)
    require(state.get('version') == VERSION, 'unsupported state version')
    for key in ('sources', 'queue', 'outbox', 'operations'):
        require(isinstance(state.get(key), dict), 'invalid state')
    require(isinstance(state.get('audit'), list), 'invalid state')
    return state


def config_check(cfg):
    require(cfg.get('version') == VERSION and text(cfg.get('policy_revision')), 'invalid config')
    require(isinstance(cfg.get('sources'), list) and 0 < len(cfg['sources']) <= 128, 'expected source roster required')
    route = cfg.get('route', {})
    require(set(route) == {'gateway', 'profile', 'session_id'} and all(text(v) for v in route.values()), 'exact private wake route required')
    keys = set()
    for source in cfg['sources']:
        key = source_key(source)
        require(key not in keys, 'duplicate canonical home/profile')
        keys.add(key)
        require(isinstance(source.get('argv'), list) and source['argv'] and all(text(v) for v in source['argv']), 'reader argv required')
    # Fixed upper bounds cannot be raised by deployment config.
    require(type(cfg.get('pages', 12)) is int and 1 <= cfg.get('pages', 12) <= 64)
    require(type(cfg.get('page_size', 100)) is int and 1 <= cfg.get('page_size', 100) <= 200)


def source_key(source):
    require(text(source.get('home')) and text(source.get('profile')), 'canonical home/profile required')
    return json.dumps([source['home'], source['profile']], separators=(',', ':'))


class CommandReader:
    """Trusted private read transport, one bounded JSON request per subprocess, no shell."""
    def __call__(self, source, request, timeout):
        require(timeout > 0, 'deadline exhausted')
        # File-backed output keeps a faulty reader from exhausting collector RAM.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(source['argv'], stdin=subprocess.PIPE, stdout=out, stderr=err,
                                    start_new_session=True)
            try:
                proc.communicate(json.dumps(request).encode(), timeout=timeout)
                require(proc.returncode == 0, 'reader unavailable')
                require(out.tell() <= 2 * 1024 * 1024, 'reader response too large')
                out.seek(0)
                return json.load(out)
            finally:
                # Kill surviving transport children too, including after successful parent exit.
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()


def envelope(reply, source):
    require(isinstance(reply, dict) and reply.get('version') == VERSION)
    require(reply.get('home') == source['home'] and reply.get('profile') == source['profile'], 'foreign canonical source')


def classify(facts):
    """Advisory only. Complete fresh HOME facts, not title/body heuristics, are authority inputs."""
    if facts.get('status') in TERMINAL:
        return 'wait', 'terminal'
    if facts.get('status') not in ('triage', 'blocked', 'gave_up', 'todo', 'scheduled', 'review', 'ready', 'running'):
        return 'wait', 'unknown_status'
    holds = facts.get('holds')
    if not isinstance(holds, list) or not all(text(h) for h in holds):
        return 'wait', 'unknown_holds'
    forbidden = sorted(set(holds) & HARD_HOLDS)
    if forbidden:
        return 'human', 'excluded:' + ','.join(forbidden)
    if set(holds) - {'spend', 'reviewer', 'cache', 'run_budget', 'scope'}:
        return 'wait', 'unknown_hold_category'
    if facts.get('owner_decision') in ('stop', 'abandon', 'revoke'):
        return 'human', 'newer_owner_' + facts['owner_decision']
    if facts.get('complete') is not True:
        return 'wait', 'unsupported_or_incomplete_home_evidence'
    required = ('owner_decision', 'dependencies_met', 'current_run', 'stop_kind',
                'recurring_stops_24h', 'same_failure', 'continuation', 'authority')
    if not all(k in facts for k in required):
        return 'wait', 'missing_policy_facts'
    if facts['owner_decision'] != 'continue':
        return 'wait', 'unknown_owner_decision'
    if facts['dependencies_met'] is not True:
        return 'wait', 'dependency'
    if facts['status'] in ('todo', 'scheduled', 'review') or facts['stop_kind'] in ('ci', 'review', 'scheduled', 'dependency'):
        return ('repair', 'wake_condition_met') if facts.get('wake_met') is True and facts['status'] != 'review' else ('wait', 'existing_wait')
    if facts['current_run'] is not None or facts['status'] in ('ready', 'running'):
        return 'repair', 'dispatch_or_claim_not_renewal'
    n = facts['recurring_stops_24h']
    if type(n) is not int or n < 0:
        return 'wait', 'unknown_recurrence'
    if n >= 3:
        return 'human', 'third_recurring_stop'
    if facts['same_failure'] is True:
        return 'repair', 'repeated_identical_failure'
    if facts['same_failure'] is not False:
        return 'wait', 'unknown_failure'
    if facts['stop_kind'] not in ('scope', 'run_budget'):
        return 'wait', 'unsupported_stop'
    if not text(facts['continuation']):
        return 'repair', 'concrete_continuation_required'
    authority = facts['authority']
    # These fields describe a certified deployment contract, not a local budget counter.
    if not isinstance(authority, dict) or any(authority.get(k) is not True for k in
            ('supported', 'session_bound', 'not_revoked', 'fixed_ten', 'third_stop_guard',
             'fleet_20_usd_reserved', 'pricing_known')):
        return 'wait', 'standing_authority_unavailable'
    if any(h in holds for h in ('spend', 'reviewer', 'cache')) and authority.get('exact_hold_covered') is not True:
        return 'wait', 'exact_private_hold_not_covered'
    return 'release', 'dry_run_ten_runs_only'


def candidate_key(source, board, row, policy):
    require(all(text(row.get(k)) for k in ('task', 'episode', 'revision')), 'candidate identity missing')
    return digest([source['home'], source['profile'], board, row['task'], row['episode'], row['revision'], policy])


def audit(state, now, kind, key):
    state['audit'].append({'at': now, 'kind': kind, 'key': key})
    state['audit'] = state['audit'][-128:]


def queue_wake(state, route, keys, now):
    """Immutable delivery identity; a delivered/uncertain identity is never reopened."""
    if keys:
        keys = sorted(keys)
        oid = digest([route, keys])
        state['outbox'].setdefault(oid, dict(state='pending', keys=keys, route=route,
            created_at=now, deadline=now+600))


def retire_candidate(state, key, now):
    del state['queue'][key]
    for wake in list(state['outbox'].values()):
        if key in wake['keys'] and wake['state'] == 'pending':
            wake['state'] = 'superseded'
            # Split only an unsent batch. Its surviving obligations need a new,
            # immutable identity, not another classification or a rewritten send.
            survivors = [k for k in wake['keys'] if k in state['queue']]
            queue_wake(state, wake['route'], survivors, now)


def ingest(state, source, stream, rows, policy, now):
    require(isinstance(rows, list) and len(rows) <= 200)
    for row in rows:
        require(isinstance(row, dict))
        if stream['kind'] == 'sessions':
            require(text(row.get('id')), 'invalid session row')
            continue  # Coverage only; no transcript reads or invented task-to-chat authority.
        require(text(row.get('task')))
        identity = [source['home'], source['profile'], stream['board'], row['task']]
        if row.get('terminal') is True:
            for old_key, old in list(state['queue'].items()):
                if old['identity'] == identity:
                    retire_candidate(state, old_key, now)
                    audit(state, now, 'candidate_terminal', old_key)
            continue
        key = candidate_key(source, stream['board'], row, policy)
        if key in state['queue']:
            continue
        # A new episode/revision supersedes queued advice and unsent wake, never uncertain actions.
        for old_key, old in list(state['queue'].items()):
            if old['identity'] == identity:
                retire_candidate(state, old_key, now)
        state['queue'][key] = dict(identity=identity, summary=row, phase='pending', detected_at=now,
                                   policy_revision=policy, source=source_key(source))
        audit(state, now, 'candidate_changed', key)


def read_page(state, cfg, source, read, deadline, now):
    sid = source_key(source)
    s = state['sources'].setdefault(sid, dict(catalog_cursor=None, catalog_due=0, streams={}, turn=0,
                                            coverage='unknown', catalog_complete=False))
    for k, v in dict(catalog_cursor=None, catalog_due=0, streams={}, turn=0, catalog_complete=False).items():
        s.setdefault(k, v)
    def call(request):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError('tick deadline')
        reply = read(source, dict(version=VERSION, **request), min(left, 5))
        envelope(reply, source)
        return reply
    if not s['catalog_complete'] or now >= s['catalog_due']:
        p = call(dict(op='catalog', cursor=s['catalog_cursor'], limit=cfg.get('page_size', 100)))
        require(isinstance(p.get('streams'), list) and len(p['streams']) <= 200)
        require(type(p.get('more')) is bool)
        require(isinstance(p.get('gaps', []), list) and all(text(g) for g in p.get('gaps', [])))
        if s['catalog_cursor'] is None:
            s['catalog_gaps'] = []
        s['catalog_gaps'] = sorted(set(s.get('catalog_gaps', []) + p.get('gaps', [])))
        s['gaps'] = sorted(set(s.get('gaps', []) + s['catalog_gaps']))
        require(not p['more'] or p.get('next') is not None and p['next'] != s['catalog_cursor'], 'stalled catalog cursor')
        for stream in p['streams']:
            require(isinstance(stream, dict) and stream.get('kind') in ('tasks', 'sessions') and text(stream.get('board')))
            sk = json.dumps([stream['board'], stream['kind']])
            s['streams'].setdefault(sk, dict(board=stream['board'], kind=stream['kind'], cursor=None,
                                            coverage='unknown', scanned_at=None))
        s['catalog_cursor'] = p.get('next') if p['more'] else None
        s['catalog_complete'] = not p['more']
        s['coverage'] = 'partial'
        if not p['more']:
            s['gaps'] = s['catalog_gaps']
            s['catalog_due'] = now + 3600
        return
    streams = sorted(s['streams'])
    require(streams, 'empty catalog cannot establish coverage')
    sk = streams[s['turn'] % len(streams)]
    s['turn'] += 1
    stream = s['streams'][sk]
    if stream['kind'] == 'sessions' and stream['coverage'] == 'complete' and now < stream['scanned_at'] + 3600:
        return
    if stream['kind'] == 'sessions' and stream['coverage'] == 'complete':
        stream['cursor'] = None
    p = call(dict(op='page', board=stream['board'], kind=stream['kind'], cursor=stream['cursor'],
                  limit=cfg.get('page_size', 100)))
    require(p.get('board') == stream['board'] and p.get('kind') == stream['kind'])
    require(type(p.get('more')) is bool and 'next' in p)
    require(not p['more'] or p['next'] is not None and p['next'] != stream['cursor'], 'stalled page cursor')
    # Validate on a scratch state first: malformed pages never partly advance or partly enqueue.
    ingest(state, source, stream, p.get('rows'), cfg['policy_revision'], now)
    stream.update(cursor=p['next'], coverage='partial' if p['more'] else 'complete', scanned_at=now)
    s['coverage'] = 'complete' if not s.get('gaps') and all(v['coverage'] == 'complete' for v in s['streams'].values()) else 'partial'


def reconcile_operations(state, cfg, read, deadline, now, limit=MAX_DECISIONS):
    """Imported executor records are receipt-only. No not-found/timeout ever permits resend."""
    sources = {source_key(s): s for s in cfg['sources']}
    count = 0
    operations = sorted(state['operations'])
    offset = state.get('operation_turn', 0) % max(1, len(operations))
    for oid in operations[offset:] + operations[:offset]:
        operation = state['operations'][oid]
        if count >= limit or time.monotonic() >= deadline:
            break
        if operation.get('execution_state') == 'completed':
            continue  # Keep native custody, but settled execution has no polling obligation.
        if operation['state'] not in ('in_flight', 'uncertain', 'receipt_verified') or operation.get('next_check', 0) > now:
            continue
        count += 1
        state['operation_turn'] = state.get('operation_turn', 0) + 1
        if operation['state'] == 'in_flight':
            operation['state'] = 'uncertain'
        operation['next_check'] = now + 600
        try:
            source = sources[operation['source']]
            reply = read(source, {'version': VERSION, 'op': 'receipt', 'operation_id': oid}, min(5, deadline-time.monotonic()))
            envelope(reply, source)
            require(reply.get('operation_id') == oid)
            if reply.get('outcome') == 'applied' and text(reply.get('receipt')):
                operation.update(state='receipt_verified', receipt=reply['receipt'])
                execution = reply.get('execution_state')
                if execution in ('released', 'queued', 'started', 'progress', 'completed') and text(reply.get('execution_receipt')):
                    operation.update(execution_state=execution, execution_receipt=reply['execution_receipt'])
                audit(state, now, 'operation_verified', oid)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
    return count


def tick(root, cfg, read=None, *, now=None, pressure=False, wall_budget=25):
    config_check(cfg)
    require(0 < wall_budget <= 25, 'wall budget exceeds safety reserve')
    started, cpu = time.monotonic(), time.process_time()
    deadline = started + wall_budget
    now = time.time() if now is None else now
    read = read or CommandReader()
    with lock(root) as acquired:
        if not acquired:
            return dict(result='locked', wakes=[], external_writes=0, model_calls=0)
        state = load_state(root)
        before = digest(state)
        if state.get('policy_revision') != cfg['policy_revision']:
            state['policy_revision'] = cfg['policy_revision']
            rekeyed = {}
            for item in state['queue'].values():
                item['phase'] = 'pending'
                item['policy_revision'] = cfg['policy_revision']
                home, profile, board, task = item['identity']
                key = candidate_key(dict(home=home, profile=profile), board, item['summary'], cfg['policy_revision'])
                rekeyed[key] = item
            state['queue'] = rekeyed
            for source_state in state['sources'].values():
                source_state['catalog_due'] = 0
            for wake in state['outbox'].values():
                if wake['state'] == 'pending':
                    wake['state'] = 'superseded'
        if now < state['not_before']:
            return dict(result='backoff', wakes=[], external_writes=0, model_calls=0)
        # State capacity refusal retains every cursor; no evict-and-forget dedupe.
        if len(state['queue']) >= 10000 or len(state['outbox']) >= 10000:
            pressure = True
        if pressure:
            state['failures'] += 1
            state['not_before'] = now + 1800
            audit(state, now, 'pressure_backoff', '')
        else:
            failures = 0
            for _ in range(cfg.get('pages', 12)):
                if time.monotonic() >= deadline:
                    failures += 1
                    break
                idx = state['source_turn'] % len(cfg['sources'])
                state['source_turn'] += 1
                source = cfg['sources'][idx]
                # Roll back a whole malformed/failed page, including partial row validation.
                backup = json.loads(json.dumps(state))
                try:
                    read_page(state, cfg, source, read, deadline, now)
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                    # Roll back page data, NOT scheduling custody: a failed stream must not
                    # be retried forever ahead of every healthy stream on the same home.
                    sid = source_key(source)
                    advanced_turn = state['sources'].get(sid, {}).get('turn', 0)
                    state = backup
                    s = state['sources'].setdefault(sid, {})
                    s['turn'] = advanced_turn
                    s['coverage'] = 'unknown'
                    for stream in s.get('streams', {}).values():
                        stream['coverage'] = 'unknown'
                    failures += 1
            # Both work classes must progress. Reserve a candidate slot whenever
            # pending work exists; unused receipt capacity flows to candidates.
            has_pending = any(v['phase'] == 'pending' for v in state['queue'].values())
            used = reconcile_operations(state, cfg, read, deadline, now,
                MAX_DECISIONS-1 if has_pending else MAX_DECISIONS)
            sources = {source_key(s): s for s in cfg['sources']}
            pending = [k for k, v in state['queue'].items() if v['phase'] == 'pending']
            # Insertion order is durable JSON order only for the current tick; explicit cursor is fair across restarts.
            pending.sort()
            offset = state['queue_turn'] % max(1, len(pending))
            pending = pending[offset:] + pending[:offset]
            actionable = []
            for key in pending[:max(0, MAX_DECISIONS-used)]:
                if time.monotonic() >= deadline:
                    failures += 1
                    break
                state['queue_turn'] += 1
                item = state['queue'][key]
                source = sources.get(item['source'])
                if source is None:
                    continue
                try:
                    reply = read(source, dict(version=VERSION, op='detail', board=item['identity'][2],
                                 task=item['identity'][3]), min(5, deadline-time.monotonic()))
                    envelope(reply, source)
                    require(reply.get('board') == item['identity'][2] and reply.get('task') == item['identity'][3])
                    require(text(reply.get('episode')) and text(reply.get('revision')))
                    facts = reply['facts']
                    require(isinstance(facts, dict))
                    if item['summary'].get('invalidation') is True:
                        # Re-key an event hint with the actual HOME episode before publishing advice.
                        row = dict(task=item['identity'][3], episode=reply['episode'],
                                   revision=digest([reply['revision'], item['summary']['revision']]),
                                   native_revision=reply['revision'])
                        ingest(state, source, dict(kind='tasks', board=item['identity'][2]), [row], cfg['policy_revision'], now)
                        continue
                    expected_revision = item['summary'].get('native_revision', item['summary']['revision'])
                    if (reply['episode'], reply['revision']) != (item['summary']['episode'], expected_revision):
                        # Reobserve before judging; old advice can never become an action intent.
                        ingest(state, source, dict(kind='tasks', board=item['identity'][2]),
                               [dict(task=item['identity'][3], episode=reply['episode'], revision=reply['revision'])], cfg['policy_revision'], now)
                        continue
                    cls, reason = classify(facts)
                    item.update(phase='decided', classification=cls, reason=reason, decided_at=now,
                                verification_deadline=now+1800, evidence_revision=reply['revision'])
                    audit(state, now, 'dry_run_' + cls, key)
                    if cls in ('release', 'repair', 'human'):
                        actionable.append(key)
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                    failures += 1  # Leave pending: disconnection is not a negative disposition.
            if actionable:
                queue_wake(state, cfg['route'], actionable, now)
            state['failures'] = state['failures']+1 if failures else 0
            state['not_before'] = now + min(1800, 600 * 2**min(state['failures']-1, 2)) if failures else 0
        # Overdue verification is a new bounded wake, not another renewal.
        for oid, operation in state['operations'].items():
            if operation.get('execution_state') in ('started', 'progress', 'completed'):
                wake = state['outbox'].get('verify:' + oid)
                if wake and wake['state'] == 'pending':
                    wake['state'] = 'superseded'
            if operation.get('execution_state') not in ('started', 'progress', 'completed') and operation.get('verification_deadline', float('inf')) <= now:
                key = 'verify:' + oid
                state['outbox'].setdefault(key, dict(state='pending', keys=[], operation_id=oid,
                    route=cfg['route'], created_at=now, deadline=now+600, reason='overdue_verification_no_renewal'))
        # Pending outbox is returned, not sent. Consumer must use native dedupe_key and reconcile uncertainty.
        wakes = [dict(id=k, **v) for k, v in state['outbox'].items() if v['state'] == 'pending'][:5]
        if digest(state) != before:
            atomic_json(Path(root)/'state.json', state)
        coverage = {k: v.get('coverage', 'unknown') for k, v in state['sources'].items()}
        return dict(result='dry_run', wakes=wakes, coverage=coverage, candidates=len(state['queue']),
                    external_writes=0, model_calls=0, wall_s=time.monotonic()-started,
                    cpu_s=time.process_time()-cpu, not_before=state['not_before'])


def acknowledge_wake(root, wake_id, *, receipt=None, uncertain=False):
    """Later sender's local receipt commit. Uncertain delivery must not become pending again."""
    with lock(root) as acquired:
        require(acquired, 'collector busy')
        state = load_state(root)
        wake = state['outbox'][wake_id]
        require(wake['state'] in ('pending', 'uncertain', 'delivered'), 'superseded wake')
        require(uncertain or text(receipt), 'native delivery receipt required')
        if wake['state'] == 'delivered':
            require(receipt == wake['receipt'], 'conflicting delivery receipt')
            return
        wake.update(state='uncertain' if uncertain else 'delivered', receipt=receipt)
        atomic_json(Path(root)/'state.json', state)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--pressure', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = tick(args.state_dir, private_json(args.config), pressure=args.pressure)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Do not print private paths, source output, credentials or arbitrary exception text.
        print(json.dumps(dict(result='unavailable', error=type(exc).__name__, external_writes=0, model_calls=0)))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
