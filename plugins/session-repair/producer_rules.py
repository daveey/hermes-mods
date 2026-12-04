"""Finite read-only producer diagnoses. Deliberately not wired into the scanner.

Contracts audited against CP aef6f070535aea72c87715452c3e673248015596
and public core 1e58fa714a3e636bf6188e84c94cccf7ef845865. No external
polling client, shell evaluator, receipt writer or mutation interface lives here.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import importlib.util
from pathlib import Path
import sys
from types import MappingProxyType

RULE = 'BS-long-wait'
EXTERNAL = frozenset({'ci', 'deploy', 'github_run', 'github_pr_checks',
                      'merge_queue', 'release_sha', 'git_ancestor', 'named_probe'})
STATUSES = frozenset({'triage','todo','scheduled','ready','running','blocked','review',
                      'done','archived','cancelled'})
TARGETS = ('target_card_id','repo','pr_number','git_sha','gh_run_id','probe_name')
RETIRED_EVENTS = frozenset({'external_watch','wake_check_alive','wake_check_broken',
    'wake_check_lost','wake_check_stale','condition_met','ci_wait_widened'})


def _cap(status, reason):
    return MappingProxyType({'status':status, 'reason':reason})


CAPABILITIES = MappingProxyType({RULE: MappingProxyType({
    'coverage':'partial',
    'status':'partial',
    'reason':'typed backstop and card-condition observations only; external liveness and exact external completion unavailable',
    'contracts':MappingProxyType({
        'healthy_future_park':_cap('retired','legacy park/health receipt writer absent at audited pins; retained receipts have no authority'),
        '_healthy_park_receipt':_cap('retired','legacy shell/alive/external_watch receipt writer absent; retained receipts have no authority'),
        'healthy_widened_ci_wait':_cap('retired','ci_wait_widened aggregate writer absent; component success has no authority over aggregate completion'),
        'healthy_live_producer.external_watch':_cap('retired','legacy GitHub/shell health receipt writer absent; stored compatibility metadata has no authority'),
        'terminal_run_reservation':_cap('retired','kanban_continuation/_reserved_for producer absent; affinity and saved reservation have no authority'),
        'healthy_producer_card':_cap('partial','exact current target run custody or typed future clock pacing; not external health'),
        'healthy_live_producer.card':_cap('partial','source-qualified independent card read, exact predicate, lease and activity fences'),
        'bounded_rollout_observation':_cap('partial','typed deploy deadline provides pacing only; legacy batch/deploy_window annotations unavailable'),
        'bounded_local_ci_observation':_cap('partial','typed CI deadline provides pacing only; local job execution is unobserved'),
        'rule_long_wait':_cap('partial','manual typed backstop or independently observed card predicate, commands empty'),
        'card_predicate':_cap('supported','current until/from/default level predicate; no automatic satisfy or wake'),
        'external_completion':_cap('unavailable','no qualified independent external condition observation in canonical card GET'),
        'polled_predicate':_cap('unavailable','opaque wake_check/named arguments are never executed or interpreted'),
    })})})


def _current():
    # Import only on an actual diagnosis; current_scan may itself import us in
    # the integrator. Use its canonical module identity and no scan.py import.
    name = '_session_repair_current_scan'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name('current_scan.py'))
        if spec is None or spec.loader is None:
            raise RuntimeError('current rule helpers unavailable')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def _metadata(e, w, c):
    """Only the exact structural_state._project_wait_metadata projection.

    Validate before removing projection-only keys from the immutable view handed
    to the shared guard; authority keys are never removed or allowlisted.
    """
    meta=e.card['metadata']
    allowed={'aurora_native','scheduled_until','schedule_reason','wait'}
    if w['kind'] in ('card','card_state'): allowed.add('wake_on_card')
    if set(meta)-allowed or meta.get('aurora_native',True) is not True:
        return False
    if 'scheduled_until' in meta and (w['wake_deadline_at'] is None or
            c.stamp(meta['scheduled_until']) != c.stamp(w['wake_deadline_at'])):
        return False
    if 'schedule_reason' in meta and meta['schedule_reason'] != w['note']:
        return False
    expected={'kind':w['kind']}
    if w['target']: expected['target']=w['target']
    if 'wait' in meta and meta['wait'] != expected:
        return False
    if 'wake_on_card' in meta and meta['wake_on_card'] != w['predicate']:
        return False
    return True


def _guard(e, now, c, w=None, *, running=False):
    if w is None:
        return c.refusal(e, now, running=running)
    if not _metadata(e,w,c):
        return 'metadata_uninterpreted'
    view=replace(e,card=MappingProxyType({**e.card,'metadata':MappingProxyType({'aurora_native':True})}))
    return c.refusal(view,now,running=running)


def _wait(e, now, c):
    if len(e.waits)!=1:
        raise c.EvidenceUnavailable('one exact current producer wait required')
    w=e.waits[0]
    required={'id','card_id','state','kind','target','predicate','note',
              'wake_deadline_at','created_at',*TARGETS}
    if not required<=set(w):
        raise c.EvidenceUnavailable('incomplete current producer wait')
    if (not isinstance(w['id'],str) or not w['id'] or w['card_id']!=e.card['id']
            or w['state']!='waiting' or w['kind'] not in EXTERNAL|{'card','card_state'}
            or (w['target'] is not None and (not isinstance(w['target'],str) or not w['target'].strip()))
            or (w['kind'] in ('ci','deploy') and not w['target'])
            or not isinstance(w['predicate'],Mapping)
            or (w['note'] is not None and not isinstance(w['note'],str))
            or any(w.get(k) is not None for k in ('satisfied_at','satisfied_by','satisfied_reason'))):
        raise c.EvidenceUnavailable('uninterpreted or satisfied producer wait')
    created=c.stamp(w['created_at'])
    due=c.stamp(w['wake_deadline_at']) if w['wake_deadline_at'] is not None else None
    if created>now or (due is not None and due<created):
        raise c.EvidenceUnavailable('producer chronology unavailable')
    events=[ev for ev in e.events if ev['kind']=='card.wait_created' and ev['payload'].get('wait_id')==w['id']]
    if len(events)!=1:
        raise c.EvidenceUnavailable('exact producer wait event unavailable')
    ev=events[0]; p=ev['payload']
    if (p.get('kind')!=w['kind'] or p.get('card_status')!='scheduled'
            or 'wake_deadline_at' not in p
            or ((p['wake_deadline_at'] is None) != (w['wake_deadline_at'] is None))
            or (due is not None and c.stamp(p['wake_deadline_at'])!=due)
            or any(k not in p or p[k]!=w[k] for k in TARGETS)):
        raise c.EvidenceUnavailable('producer event disagrees with current wait')
    if any(c.stamp(r['started_at'])>c.stamp(ev['created_at']) for r in e.runs):
        raise c.EvidenceUnavailable('new admission after producer wait')
    if any(x['kind']=='lease.claimed' and x['id']>ev['id'] for x in e.events):
        raise c.EvidenceUnavailable('new lease after producer wait')
    # Historical receipts are neither schema nor a waiver for the current
    # episode. Refuse rather than report a negative from unsupported semantics.
    if any(x['kind'] in RETIRED_EVENTS and x['id']>ev['id'] for x in e.events):
        raise c.EvidenceUnavailable('retired receipt has no current observation authority')
    return w,due


def _external_shape(w,c):
    kind=w['kind']
    allowed={
        'ci':{'repo','pr_number','git_sha','gh_run_id'},'deploy':{'repo','git_sha'},
        'github_pr_checks':{'repo','pr_number','git_sha'},'github_run':{'repo','gh_run_id','git_sha'},
        'merge_queue':{'repo','pr_number','git_sha'},'release_sha':{'repo','git_sha'},
        'git_ancestor':{'repo','git_sha'},'named_probe':{'repo','probe_name'}}[kind]
    if any(w[k] is not None for k in set(TARGETS)-allowed):
        raise c.EvidenceUnavailable('foreign producer targeting')
    for k in allowed:
        v=w[k]
        if v is None: continue
        if k in ('pr_number','gh_run_id'):
            if type(v) is not int or v<1:
                raise c.EvidenceUnavailable('invalid numeric producer identity')
        elif not isinstance(v,str) or not v.strip():
            raise c.EvidenceUnavailable('invalid producer identity')
    required={'github_pr_checks':('repo','pr_number'),'github_run':('gh_run_id',),
        'merge_queue':('repo',),'release_sha':('git_sha',),'git_ancestor':('repo','git_sha'),
        'named_probe':('probe_name',)}.get(kind,())
    if any(w[k] is None for k in required):
        raise c.EvidenceUnavailable('missing typed producer identity')
    # branch is an actual GitAncestorWaitSpec target refinement, not a poll.
    # Preserve it as unobserved targeting; no ancestry evaluation is implied.
    if (kind=='git_ancestor' and set(w['predicate'])=={'branch'}
            and isinstance(w['predicate']['branch'],str)
            and w['predicate']['branch'].strip()):
        return
    if w['predicate']:
        raise c.EvidenceUnavailable('rich producer predicate observation unavailable')


def _card_predicate(w,c):
    pred=w['predicate']; target=w['target_card_id']
    if (target==w['card_id'] or not isinstance(target,str)
            or not target or any(w[k] is not None for k in TARGETS if k!='target_card_id')
            or set(pred)-{'card_id','until_statuses','from_statuses'} or pred.get('card_id')!=target):
        raise c.EvidenceUnavailable('uninterpreted card predicate')
    for key in ('until_statuses','from_statuses'):
        values=pred.get(key)
        if values is not None and (not isinstance(values,tuple) or len(set(values))!=len(values)
                or any(not isinstance(s,str) or s not in STATUSES for s in values)):
            raise c.EvidenceUnavailable('malformed card status predicate')
    until=pred.get('until_statuses'); before=pred.get('from_statuses')
    # Exact CP precedence: nonempty until wins; from tests current exclusion,
    # not a transition or a historical previous-state claim.
    return (lambda status: status in until) if until else (
        (lambda status: status not in before) if before else lambda status: status in c.TERMINAL)


def _target_running(target,now,c):
    why=_guard(target,now,c,running=True)
    if why: return why
    live=[r for r in target.runs if r.get('status')=='running']
    if len(live)!=1: return 'producer_current_run_unavailable'
    r=live[0]
    if (r['id']!=target.card.get('current_run_id') or r.get('ended_at') is not None
            or not isinstance(r.get('worker_id'),str) or not r['worker_id']
            or r['worker_id']!=target.card.get('lease_owner')):
        return 'producer_run_custody_mismatch'
    if (c.stamp(r['lease_expires_at'])!=c.stamp(target.card.get('lease_expires_at'))
            or c.stamp(r['lease_expires_at'])<=now
            or c.stamp(r['last_heartbeat_at'])!=c.stamp(target.card.get('last_heartbeat_at'))
            or not 0<=now-c.stamp(r['last_heartbeat_at'])<=300):
        return 'producer_liveness_unavailable'
    return None


def diagnose(e, source, wanted, now, *, clock=None):
    """Return existing finding dictionaries plus explicit refusal, never writes.

    source must be a qualified, still-open CanonicalSources acquisition. Caller
    MUST discard all candidates if any later acquisition fails, exactly as the
    current scanner does. This API does not establish an atomic CP snapshot.
    """
    if RULE not in wanted: return [],None
    c=_current()
    try:
        if e is None or not source.complete or source.errors:
            return [],'source_unavailable'
        if e.card['status']!='scheduled': return [],None
        # Qualify all history before any branch. Actual canonical acquisition
        # also checks ordered IDs and unconditional run heartbeat/lease fields.
        last=c.chronology(e,now)
        w,due=_wait(e,now,c)
        why=_guard(e,now,c,w)
        if why: return [],why
        if e.card.get('lease_expires_at') is not None or any(r.get('status')=='running' for r in e.runs):
            return [],'history_execution_owned'
        if w['kind'] in EXTERNAL:
            _external_shape(w,c)
            if due is None: return [],'producer_deadline_unavailable'
            if now-due<1800 or now-last<2700: return [],None
            return [c.finding(e,RULE,'producer_backstop_overdue',
                'typed producer backstop passed; producer state remains unobserved',
                {'wait_id':w['id'],'wait_kind':w['kind'],'target':w['target'],
                 'deadline_at':w['wake_deadline_at'],'overdue_s':now-due,'quiet_s':now-last,
                 'producer_state':'unobserved','predicate':dict(w['predicate']),
                 'typed_target':{k:w[k] for k in TARGETS}})],None
        matches=_card_predicate(w,c)
        target=source.detail(w['target_card_id'])
        if target is None: return [],'target_source_unavailable'
        now=clock() if clock is not None else now
        if not source.complete or source.errors: return [],'source_unavailable'
        why=_guard(e,now,c,w)
        if why: return [],'waiter_'+why
        target_last=c.chronology(target,now)
        if target.card['status']=='running':
            why=_target_running(target,now,c)
            if why: return [],why
            # A live target is a qualified negative only when its exact status
            # does not match. Matching running conditions remain execution-owned.
            return [],'producer_condition_execution_owned' if matches('running') else None
        if target.card['status']=='blocked' and target.card.get('block_kind')!='dependency':
            return [],'producer_block_owned_or_uninterpreted'
        why=_guard(target,now,c)
        if why: return [],'producer_'+why
        if target.card.get('lease_expires_at') is not None or any(r.get('status')=='running' for r in target.runs):
            return [],'producer_execution_owned'
        if target.waits:
            # Current future clock park is pacing, never producer health.
            tw,tdue=c.clock_wait(target,now)
            if matches(target.card['status']): return [],'producer_condition_wait_owned'
            if target.card['status']=='scheduled' and tdue>now: return [],None
            return [],'producer_wait_unobserved'
        if not matches(target.card['status']): return [],None
        anchor=max(last,target_last,c.stamp(w['created_at']))
        if target.card['status'] in c.TERMINAL:
            completed=c.stamp(target.card.get('completed_at'))
            if completed>now: return [],'producer_completion_future'
            anchor=max(anchor,completed)
        if now-anchor<600: return [],None
        return [c.finding(e,RULE,'card_condition_observed',
            'typed card predicate is observed but its exact wait remains pending; investigate manually',
            {'wait_id':w['id'],'wait_kind':w['kind'],'target':w['target_card_id'],
             'target_status':target.card['status'],'target_version':target.card['version'],
             'producer_state':'condition_observed','since_observed_activity_s':now-anchor})],None
    except (c.EvidenceUnavailable, KeyError, TypeError, ValueError) as exc:
        return [],'producer_evidence_unavailable: '+str(exc)
