"""One poll of every configured repo: ONE batched GraphQL query, then conditional (ETag) REST only where needed.

GraphQL (one POST for all repos, aliases ``r<i>`` / ``m<i>``):
  * ``mergeQueue(branch)`` entries with their head commit's check rollup (native merge queues),
  * open PRs into the branch with their latest commit's rollup (merge trains and PR queues),
  * merged PRs since the last fetch (search; the first fetch covers 7 days) for throughput / cycle time.
REST (``If-None-Match``, 304s are free) only for repos with queued items or a ``main_health_workflow``:
  * active (queued + in_progress) workflow runs, and the jobs of at most ``MAX_JOB_RUNS`` of them (entry runs first),
  * the jobs of runs seen active last poll that have since completed (at most ``MAX_DONE_RUNS``, once each),
  * the latest runs of the main-health workflow on the branch.
Never one call per PR: per-run job reads are bounded per repo and poll.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

try:  # package-relative inside the plugin; flat when tests import modules directly
    from .bottlenecks import detect, runner_pool
    from .github import GitHubError
    from . import train_backlog
except ImportError:  # pragma: no cover
    from bottlenecks import detect, runner_pool  # type: ignore
    from github import GitHubError  # type: ignore
    import train_backlog

MAX_ENTRIES = 50
MAX_OPEN = 20
MAX_CONTEXTS = 100
MAX_JOB_RUNS = 8
MAX_DONE_RUNS = 4
MERGED_WINDOW_S = 7 * 86400
MERGED_OVERLAP_S = 3600
STALL_S = 600
RATE_SLOW, RATE_SLOWER = 1000, 300
INTERVAL_SLOW_S, INTERVAL_SLOWER_S = 180, 300

FAILED = {'FAILURE', 'TIMED_OUT', 'STARTUP_FAILURE', 'ACTION_REQUIRED', 'ERROR'}
STATES = ('MERGEABLE', 'AWAITING_CHECKS', 'AWAITING_REVIEW', 'QUEUED', 'UNMERGEABLE', 'LOCKED')
JOB_URL = re.compile(r'/actions/runs/(\d+)/job/(\d+)')
PR_REF = re.compile(r'#(\d{1,7})\b')
_HOLD_BODY_RE = re.compile(r'\bDO NOT MERGE\b', re.IGNORECASE)
_REVISE_RE = re.compile(r'(?:\bVERDICT\s*:\s*REVISE\b|\bREQUEST[_ ]CHANGES\b)', re.IGNORECASE)
_APPROVE_RE = re.compile(r'(?:\bVERDICT\s*:\s*APPROVE\b|\bAPPROVED\b)', re.IGNORECASE)

CTX = '''fragment Ctx on StatusCheckRollupContext { __typename
  ... on CheckRun { name status conclusion startedAt completedAt detailsUrl
    checkSuite { workflowRun { databaseId workflow { name } } } }
  ... on StatusContext { context state createdAt targetUrl } }'''


def parse_ts(v) -> Optional[float]:
    if not v or not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _q(s: str) -> str:
    return json.dumps(s)  # a JSON string literal is a valid GraphQL string literal


def build_query(repos, merged_since: Dict[str, float]) -> str:
    parts = ['rateLimit { remaining resetAt cost }']
    for i, r in enumerate(repos):
        fields = ['nameWithOwner url']
        if r.mode in ('auto', 'native_mq'):
            fields.append(
                f'mergeQueue(branch: {_q(r.branch)}) {{ url configuration {{ mergingStrategy mergeMethod maximumEntriesToMerge }} '
                f'entries(first: {MAX_ENTRIES}) {{ totalCount nodes {{ position state enqueuedAt '
                f'headCommit {{ oid statusCheckRollup {{ state contexts(last: {MAX_CONTEXTS}) {{ nodes {{ ...Ctx }} }} }} }} '
                f'pullRequest {{ number title url headRefName }} }} }} }}')
        # StatusContext nodes sit at the tail of statusCheckRollup.contexts after CheckRun nodes;
        # requesting the last MAX_CONTEXTS keeps required status checks visible even on large CI matrices.
        rollup = ('statusCheckRollup { state }' if r.mode == 'native_mq' else
                  f'statusCheckRollup {{ state contexts(last: {MAX_CONTEXTS}) {{ nodes {{ ...Ctx }} }} }}')
        if r.mode in ('auto', 'pr_queue'):
            extra_pr = (
                ' body mergeable mergeStateStatus reviewDecision'
                ' reviews(last: 5) { nodes { state body submittedAt commit { oid } } }'
                ' comments(last: 5) { nodes { body createdAt } }'
            )
        elif r.mode == 'merge_train':
            extra_pr = ' body'
        else:
            extra_pr = ''
        # Train PRs are the newest open PRs; pr_queue uses recently updated PRs so active ones aren't hidden by >MAX_OPEN stale PRs.
        order_by = '{field: CREATED_AT, direction: DESC}' if r.mode in ('auto', 'merge_train') else '{field: UPDATED_AT, direction: DESC}'
        fields.append(
            f'open: pullRequests(states: OPEN, baseRefName: {_q(r.branch)}, first: {MAX_OPEN}, '
            f'orderBy: {order_by}) {{ totalCount nodes {{ number title url isDraft headRefName '
            f'createdAt{extra_pr} autoMergeRequest {{ enabledAt }} commits(last: 1) {{ nodes {{ commit {{ oid committedDate {rollup} }} }} }} }} }}')
        parts.append(f'r{i}: repository(owner: {_q(r.owner)}, name: {_q(r.name)}) {{ {" ".join(fields)} }}')
        since = iso(merged_since.get(r.repo, 0) or 0)
        q = f'repo:{r.repo} is:pr is:merged base:{r.branch} merged:>={since}'
        parts.append(f'm{i}: search(query: {_q(q)}, type: ISSUE, first: 100) {{ issueCount nodes {{ '
                     f'... on PullRequest {{ number title createdAt mergedAt headRefName }} }} }}')
    return 'query MergeQueues {\n  ' + '\n  '.join(parts) + '\n}\n' + CTX


def parse_checks(rollup) -> Dict:
    """Normalized checks of one commit: ``{state, total, passed, failed[], running[], pending[], all[]}``."""
    rollup = rollup or {}
    nodes = ((rollup.get('contexts') or {}).get('nodes')) or []
    out: Dict[str, Any] = dict(state=rollup.get('state'), total=0, passed=0, failed=[], running=[], pending=[], all=[])
    for n in nodes:
        if not isinstance(n, dict):
            continue
        if n.get('__typename') == 'StatusContext' or 'context' in n:
            st = (n.get('state') or '').upper()
            c = dict(name=n.get('context') or '?', workflow=None, status='completed' if st not in ('PENDING', 'EXPECTED') else 'queued',
                     conclusion=st if st not in ('PENDING', 'EXPECTED') else None, started_at=parse_ts(n.get('createdAt')),
                     completed_at=None, url=n.get('targetUrl'), run_id=None, job_id=None)
        else:
            run = ((n.get('checkSuite') or {}).get('workflowRun')) or {}
            m = JOB_URL.search(n.get('detailsUrl') or '')
            c = dict(name=n.get('name') or '?', workflow=((run.get('workflow') or {}).get('name')),
                     status=(n.get('status') or '').lower(), conclusion=(n.get('conclusion') or None),
                     started_at=parse_ts(n.get('startedAt')), completed_at=parse_ts(n.get('completedAt')),
                     url=n.get('detailsUrl'), run_id=run.get('databaseId') or (int(m.group(1)) if m else None),
                     job_id=int(m.group(2)) if m else None)
        out['total'] += 1
        out['all'].append(c)
        concl = (c['conclusion'] or '').upper()
        if c['status'] == 'completed':
            if concl in FAILED:
                out['failed'].append(c)
            elif concl in ('SUCCESS', 'NEUTRAL', 'SKIPPED'):
                out['passed'] += 1
        elif c['status'] == 'in_progress':
            out['running'].append(c)
        else:
            out['pending'].append(c)
    return out


def rollup_state(checks: Dict) -> str:
    if checks['failed'] or (checks.get('state') or '').upper() in ('FAILURE', 'ERROR'):
        return 'UNMERGEABLE'
    st = (checks.get('state') or '').upper()
    if st == 'SUCCESS':
        return 'MERGEABLE'
    if st in ('PENDING', 'EXPECTED') or checks['running'] or checks['pending']:
        return 'AWAITING_CHECKS'
    return 'QUEUED'


def _check_name(c):
    return f'{c["workflow"]} / {c["name"]}' if c.get('workflow') and c['workflow'] != c['name'] else c['name']


def _entry(number, title, url, head_ref, head_sha, state, enqueued_at, checks, now, *, position, alarm=True):
    wait = max(0, int(now - enqueued_at)) if enqueued_at else None
    return dict(position=position, number=number, title=(title or '')[:200], url=url, head_ref=head_ref,
                head_sha=head_sha, state=state if state in STATES else 'QUEUED', enqueued_at=enqueued_at, wait_s=wait,
                alarm=alarm, checks=checks, slowest=None, segments=None, stalled=False, candidates=[])


def resolve_mode(r, node) -> str:
    if r.mode != 'auto':
        return r.mode
    if (node or {}).get('mergeQueue'):
        return 'native_mq'
    heads = [n.get('headRefName') or '' for n in (((node or {}).get('open') or {}).get('nodes') or [])]
    if any(h.startswith(r.train_branch_prefix) for h in heads):
        return 'merge_train'
    return 'pr_queue'


def _pr_head(pr):
    commits = ((pr.get('commits') or {}).get('nodes')) or []
    commit = (commits[-1] or {}).get('commit') if commits else None
    commit = commit or {}
    return commit.get('oid'), parse_ts(commit.get('committedDate')), parse_checks(commit.get('statusCheckRollup'))


def _latest_review_signal(pr, head_sha: Optional[str], committed_at: Optional[float]):
    """Return ('revise'|'approve'|'stale_revise'|None, reason) from reviews and PR comments."""
    short = (head_sha or '')[:7]
    items = []
    for rev in ((pr.get('reviews') or {}).get('nodes') or []):
        if not isinstance(rev, dict):
            continue
        ts = parse_ts(rev.get('submittedAt')) or 0.0
        rev_oid = (rev.get('commit') or {}).get('oid')
        is_current = (
            (head_sha and rev_oid == head_sha)
            or (not rev_oid and committed_at is not None and ts >= committed_at)
        )
        items.append((ts, is_current, (rev.get('state') or '').upper(), rev.get('body') or ''))
    for c in ((pr.get('comments') or {}).get('nodes') or []):
        if not isinstance(c, dict):
            continue
        cbody = c.get('body') or ''
        if '<!-- hermes-review-reply -->' in cbody or '<!-- hermes-ci-review-bot -->' in cbody:
            continue
        ts = parse_ts(c.get('createdAt')) or 0.0
        is_current = bool(short and short in cbody) or (committed_at is not None and ts >= committed_at)
        items.append((ts, is_current, '', cbody))
    current_events = []
    stale_revise = False
    for ts, is_current, rstate, body in items:
        if rstate == 'CHANGES_REQUESTED' or _REVISE_RE.search(body):
            if is_current:
                current_events.append((ts, 'revise'))
            elif head_sha:
                stale_revise = True
        elif (rstate == 'APPROVED' or _APPROVE_RE.search(body)) and is_current:
            current_events.append((ts, 'approve'))
    if current_events:
        current_events.sort(key=lambda x: x[0])
        if current_events[-1][1] == 'revise':
            return 'revise', f'changes requested on {short}' if short else 'changes requested'
        return 'approve', None
    if stale_revise:
        return 'stale_revise', f'awaiting re-review on {short}' if short else 'awaiting re-review'
    return None, None


def _pr_queue_gate(pr, head_sha: Optional[str], committed_at: Optional[float], checks: Dict,
                   required_contexts: tuple) -> tuple[str, Optional[str]]:
    """Combine CI rollup with mergeability, explicit holds, review verdicts, and required contexts."""
    base = rollup_state(checks)
    if base == 'UNMERGEABLE':
        return 'UNMERGEABLE', None
    mergeable = (pr.get('mergeable') or '').upper()
    merge_state = (pr.get('mergeStateStatus') or '').upper()
    if mergeable == 'CONFLICTING' or merge_state == 'DIRTY':
        return 'UNMERGEABLE', 'merge conflict'
    if (pr.get('reviewDecision') or '').upper() == 'CHANGES_REQUESTED':
        return 'UNMERGEABLE', 'changes requested'
    if _HOLD_BODY_RE.search(pr.get('body') or ''):
        return 'UNMERGEABLE', 'PR marked DO NOT MERGE'
    sig, sig_reason = _latest_review_signal(pr, head_sha, committed_at)
    if sig == 'revise':
        return 'UNMERGEABLE', sig_reason
    if base == 'AWAITING_CHECKS':
        return 'AWAITING_CHECKS', None
    ctx_map = {c.get('name'): c for c in (checks.get('all') or []) if c.get('name')}
    missing_or_pending = None
    for req in required_contexts:
        c = ctx_map.get(req)
        if not c:
            missing_or_pending = missing_or_pending or f'needs {req}'
            continue
        concl = (c.get('conclusion') or '').upper()
        if c.get('status') != 'completed' or concl in ('PENDING', 'EXPECTED', ''):
            missing_or_pending = missing_or_pending or f'pending {req}'
            continue
        if concl in FAILED:
            return 'UNMERGEABLE', f'{req} failed'
    if sig == 'stale_revise':
        return 'AWAITING_REVIEW', sig_reason
    if missing_or_pending:
        return 'AWAITING_REVIEW', missing_or_pending
    if (pr.get('reviewDecision') or '').upper() == 'REVIEW_REQUIRED':
        return 'AWAITING_REVIEW', 'review required'
    if base != 'MERGEABLE':
        return base, None
    if merge_state == 'BEHIND':
        return 'QUEUED', 'branch behind base'
    if merge_state == 'BLOCKED':
        return 'UNMERGEABLE', 'blocked by branch protection'
    return 'MERGEABLE', None


def entries_for(r, mode, node, now) -> List[Dict]:
    node = node or {}
    out = []
    if mode == 'native_mq':
        for e in (((node.get('mergeQueue') or {}).get('entries') or {}).get('nodes')) or []:
            pr = e.get('pullRequest') or {}
            head = e.get('headCommit') or {}
            checks = parse_checks(head.get('statusCheckRollup'))
            out.append(_entry(pr.get('number'), pr.get('title'), pr.get('url'), pr.get('headRefName'), head.get('oid'),
                              e.get('state'), parse_ts(e.get('enqueuedAt')), checks, now,
                              position=e.get('position')))
        out.sort(key=lambda x: x['position'] or 0)
        return out
    prs = [p for p in (((node.get('open') or {}).get('nodes')) or []) if isinstance(p, dict)]
    if mode == 'merge_train':
        trains = [p for p in prs if (p.get('headRefName') or '').startswith(r.train_branch_prefix)]
        for i, p in enumerate(sorted(trains, key=lambda p: p.get('createdAt') or '')):
            sha, _, checks = _pr_head(p)
            e = _entry(p.get('number'), p.get('title'), p.get('url'), p.get('headRefName'), sha, rollup_state(checks),
                       parse_ts(p.get('createdAt')), checks, now, position=i + 1)
            e['candidates'] = sorted({int(x) for x in PR_REF.findall(p.get('body') or '')} - {p.get('number')})[:20]
            out.append(e)
        return out
    # pr_queue: ready PRs; auto-merge ones (or young ones) are queued and alarm on long waits
    max_age = r.pr_queue_max_age_hours * 3600
    for p in prs:
        if p.get('isDraft') or (p.get('headRefName') or '').startswith(r.train_branch_prefix):
            continue
        auto = (p.get('autoMergeRequest') or {}).get('enabledAt')
        created = parse_ts(p.get('createdAt'))
        if not auto and (created is None or now - created > max_age):
            continue
        sha, committed_at, checks = _pr_head(p)
        state, hold_reason = _pr_queue_gate(p, sha, committed_at, checks, r.required_contexts)
        e = _entry(p.get('number'), p.get('title'), p.get('url'), p.get('headRefName'), sha, state,
                   parse_ts(auto) or created, checks, now, position=0, alarm=bool(auto))
        if hold_reason:
            e['hold_reason'] = hold_reason
        out.append(e)
    out.sort(key=lambda e: e['enqueued_at'] or now)
    for i, e in enumerate(out):
        e['position'] = i + 1
    return out


def backlog_entries(r, prs, now):
    out = []
    for p, status, first in train_backlog.statuses(r, prs):
        state = str(status.get('state') or '')
        held = bool(status.get('hold_kind')) or state.startswith('held')
        testing = state.startswith('in line candidate') or bool(status.get('train'))
        word = 'held' if held else 'testing' if testing else 'queued'
        position_text = str(status.get('position') or '')
        match = re.search(r'\bposition\s+(\d+)\b', position_text)
        position = int(match.group(1)) if match else None
        e = _entry(p['number'], p.get('title'), p.get('url'), p.get('headRefName'), status.get('head'),
                   'UNMERGEABLE' if held else 'AWAITING_CHECKS' if testing else 'QUEUED',
                   parse_ts(first), parse_checks(None), now, position=position, alarm=not held)
        reason = str(status.get('reason') or status.get('message') or state).splitlines()
        e.update(train_state=word, lane=status.get('lane'), lane_position=position,
                 position_text=position_text, hold_reason=reason[0][:300] if held and reason else None)
        out.append(e)
    out.sort(key=lambda e: (e['lane'] or '', e['lane_position'] if e['lane_position'] is not None else
                            (-1 if e['train_state'] == 'testing' else 10**9), e['enqueued_at'] or now, e['number']))
    return out


def _job(j, now) -> Dict:
    created, started, completed = (parse_ts(j.get('created_at')), parse_ts(j.get('started_at')),
                                   parse_ts(j.get('completed_at')))
    status = (j.get('status') or '').lower()
    queued = status in ('queued', 'waiting', 'pending', 'requested')
    if queued:
        queue_s = max(0, int(now - created)) if created else None
        run_s = None
    else:
        queue_s = max(0, int(started - created)) if created and started else None
        end = completed if status == 'completed' and completed else now
        run_s = max(0, int(end - started)) if started else None
    step = None
    for s in j.get('steps') or []:
        st = (s.get('status') or '').lower()
        if st == 'in_progress' or (s.get('conclusion') or '').lower() == 'failure':
            step = s.get('name')
            break
    labels = [str(x) for x in (j.get('labels') or [])][:8]
    return dict(job_id=j.get('id'), run_id=j.get('run_id'), name=j.get('name'), workflow=j.get('workflow_name'),
                status=status, conclusion=(j.get('conclusion') or None), created_at=created, started_at=started,
                completed_at=completed, runner_name=j.get('runner_name'), labels=labels,
                pool=runner_pool(labels, j.get('runner_name')), queue_s=queue_s, run_s=run_s, step=step,
                url=j.get('html_url'))


class Collector:
    """Holds the GitHub client and the little cross-poll state (merged cursor, runs seen active)."""

    def __init__(self, gh, clock=time.time):
        self.gh, self.clock = gh, clock
        self.merged_since: Dict[str, float] = {}
        self.active_runs: Dict[str, Dict[int, str]] = {}
        self.done_runs: Dict[str, set] = {}

    def _fetch_graphql(self, repos, since):
        # One credential per request: never send a mixed-org batch with a PAT.
        groups = [[(i, r) for i, r in enumerate(repos)
                   if (r.owner.casefold() == 'softmax-universe') == org] for org in (True, False)]
        groups = [g for g in groups if g]
        if len(groups) <= 1:
            return self._fetch_graphql_group(repos, since)
        data, errors = {}, []
        for group in groups:
            d, errs = self._fetch_graphql_group([r for _, r in group], since)
            aliases = {f'{prefix}{j}': f'{prefix}{i}' for j, (i, _) in enumerate(group) for prefix in ('r', 'm')}
            data.update({aliases.get(k, k): v for k, v in d.items()})
            for err in errs:
                path = list(err.get('path') or [])
                if path:
                    path[0] = aliases.get(path[0], path[0])
                    err = dict(err, path=path)
                errors.append(err)
        return data, errors

    def _fetch_graphql_group(self, repos, since):
        try:
            return self.gh.graphql(build_query(repos, since), owner=repos[0].owner if repos else '')
        except GitHubError as e:
            if e.status not in (502, 504) or len(repos) <= 1:
                raise
        data, errors = {}, []
        for i, r in enumerate(repos):
            try:
                d, errs = self.gh.graphql(build_query([r], since), owner=r.owner)
                if 'r0' in d:
                    data[f'r{i}'] = d['r0']
                if 'm0' in d:
                    data[f'm{i}'] = d['m0']
                for err in errs:
                    path = list(err.get('path') or [])
                    if path and path[0] in ('r0', 'm0'):
                        path[0] = f'{path[0][0]}{i}'
                        err = dict(err, path=path)
                    errors.append(err)
            except GitHubError as err:
                errors.append({'path': [f'r{i}'], 'type': str(err)[:160], 'message': str(err)[:160]})
        return data, errors

    def collect(self, cfg) -> Dict:
        now = self.clock()
        since = {r.repo: max(now - MERGED_WINDOW_S, self.merged_since.get(r.repo, 0) - MERGED_OVERLAP_S)
                 for r in cfg.repos}
        data, errors = self._fetch_graphql(cfg.repos, since)
        errs_by_alias = {}
        for e in errors:
            path = e.get('path') or []
            if path:
                errs_by_alias.setdefault(str(path[0]), str(e.get('type') or e.get('message') or 'error')[:160])
        repos, merged, jobs_done = [], [], []
        for i, r in enumerate(cfg.repos):
            node = data.get(f'r{i}')
            mode = resolve_mode(r, node)
            out = dict(repo=r.repo, branch=r.branch, mode=mode, configured_mode=r.mode,
                       url=(node or {}).get('url') or f'https://github.com/{r.repo}',
                       queue_url=((node or {}).get('mergeQueue') or {}).get('url'),
                       strategy=(((node or {}).get('mergeQueue') or {}).get('configuration') or {}).get('mergingStrategy'),
                       merge_method=(((node or {}).get('mergeQueue') or {}).get('configuration') or {}).get('mergeMethod'),
                       entries=[], depth=0, oldest_wait_s=None, open_prs=(((node or {}).get('open') or {}).get('totalCount')),
                       main_health=None, runner_wait={}, error=None)
            if node is None:
                out['error'] = errs_by_alias.get(f'r{i}', 'repository unavailable')
                repos.append(out)
                continue
            out['entries'] = entries_for(r, mode, node, now)
            if mode == 'merge_train' and r.train_comment_marker:
                out['train_candidates'] = out['entries']
                # On incomplete inventory, fail this poll so Service retains its last good
                # snapshot and reports stale/error instead of publishing a false zero depth.
                prs = train_backlog.read_prs(self.gh, r)
                # Keep known candidate check rollups, but discover candidates beyond MAX_OPEN too.
                known = {p['number']: p for p in (node.get('open') or {}).get('nodes') or []}
                full_node = dict(node, open={'nodes': [known.get(p['number'], p) for p in prs]})
                out['train_candidates'] = entries_for(r, mode, full_node, now)
                out['entries'] = backlog_entries(r, prs, now)
            search = data.get(f'm{i}') or {}
            if f'm{i}' not in errs_by_alias:
                self.merged_since[r.repo] = now
            for p in search.get('nodes') or []:
                if not isinstance(p, dict) or not p.get('mergedAt'):
                    continue
                merged.append(dict(repo=r.repo, number=p.get('number'), title=(p.get('title') or '')[:200],
                                   created_at=parse_ts(p.get('createdAt')), merged_at=parse_ts(p.get('mergedAt')),
                                   head_ref=p.get('headRefName'),
                                   train=(p.get('headRefName') or '').startswith(r.train_branch_prefix)))
            try:
                jobs_done += self._enrich(r, out, now)
            except GitHubError as e:
                out['error'] = f'actions: {e}'[:160]
            out['depth'] = len(out['entries'])
            waits = [e['wait_s'] for e in out['entries'] if e['wait_s'] is not None]
            out['oldest_wait_s'] = max(waits) if waits else None
            repos.append(out)
        bottlenecks = detect(repos, warn_wait_s=cfg.warn_wait_minutes * 60, crit_wait_s=cfg.crit_wait_minutes * 60)
        return dict(generated_at=now, repos=repos, bottlenecks=bottlenecks, merged=merged, jobs_done=jobs_done,
                    rate_limit=self.gh.rate.as_dict(), calls=dict(self.gh.calls))

    # -- REST enrichment ---------------------------------------------------------------------------------------
    def _enrich(self, r, out, now) -> List[Dict]:
        base = f'/repos/{r.repo}'
        done: List[Dict] = []
        rate = self.gh.rate_for(r.owner)
        rem = rate.remaining
        if rem is not None and rem < 200 and (rate.reset_at is None or now <= rate.reset_at):
            for e in out['entries'] + out.get('train_candidates', []):
                enrich_entry(e, {}, now)
            return done
        if r.main_health_workflow:
            body, _ = self.gh.rest(f'{base}/actions/workflows/{r.main_health_workflow}/runs',
                                   {'branch': r.branch, 'per_page': 5, 'exclude_pull_requests': 'true'})
            runs = (body or {}).get('workflow_runs') or []
            last = next((x for x in runs if x.get('status') == 'completed'), None)
            running = next((x for x in runs if x.get('status') != 'completed'), None)
            if last:
                ok = (last.get('conclusion') or '') in ('success', 'skipped', 'neutral')
                out['main_health'] = dict(state='success' if ok else 'failure', conclusion=last.get('conclusion'),
                                          url=last.get('html_url'), workflow=last.get('name') or r.main_health_workflow,
                                          completed_at=parse_ts(last.get('updated_at')),
                                          running=bool(running))
        action_entries = out['entries'] + out.get('train_candidates', [])
        active_prev = self.active_runs.get(r.repo, {})
        if out.get('mode') == 'pr_queue' and not active_prev and not any(e.get('alarm', True) for e in out['entries']):
            for e in action_entries:
                enrich_entry(e, {}, now)
            return done
        if not out['entries'] and not active_prev:
            return done
        runs = []
        if out['entries']:
            for status in ('in_progress', 'queued'):
                body, _ = self.gh.rest(f'{base}/actions/runs', {'status': status, 'per_page': 50})
                runs += [x for x in (body or {}).get('workflow_runs') or [] if isinstance(x, dict) and x.get('id')]
        # The entries' own unfinished or failed runs first (the runs list can lag behind them), then other active
        # runs (runner starvation), at most MAX_JOB_RUNS per repo.
        wanted: Dict[int, str] = {}
        for e in action_entries:
            for c in e['checks']['failed'] + e['checks']['running'] + e['checks']['pending']:
                if c.get('run_id'):
                    wanted.setdefault(c['run_id'], c.get('workflow') or '')
        heads = {e['head_sha'] for e in action_entries if e.get('head_sha')}
        runs.sort(key=lambda x: (x.get('head_sha') not in heads, x.get('created_at') or ''))
        for x in runs:
            wanted.setdefault(x['id'], x.get('name') or '')
        picked = dict(list(wanted.items())[:MAX_JOB_RUNS])
        jobs: Dict[int, Dict] = {}
        by_run: Dict[int, List[Dict]] = {}

        def read_jobs(rid):
            body, _ = self.gh.rest(f'{base}/actions/runs/{rid}/jobs', {'per_page': 100, 'filter': 'latest'})
            got = [_job(j, now) for j in (body or {}).get('jobs') or [] if isinstance(j, dict)]
            by_run[rid] = got
            return got

        for rid in picked:
            for jj in read_jobs(rid):
                if jj['job_id']:
                    jobs[jj['job_id']] = jj
        active_now = {rid: name for rid, name in picked.items()
                      if any(j['status'] != 'completed' for j in by_run.get(rid, []))}
        # Runs seen active last poll that are no longer active have completed: record their job timings once
        # (already read above when still picked, else one bounded read each).
        done_set = self.done_runs.setdefault(r.repo, set())
        finished = [rid for rid in active_prev if rid not in active_now and rid not in done_set]
        extra = 0
        for rid in finished:
            if rid not in by_run:
                if extra >= MAX_DONE_RUNS:
                    active_now.setdefault(rid, active_prev[rid])  # try again next poll
                    continue
                extra += 1
                read_jobs(rid)
            for jj in by_run[rid]:
                if jj['status'] == 'completed' and jj['run_s'] is not None:
                    done.append(dict(repo=r.repo, job_id=jj['job_id'], run_id=rid, workflow=jj['workflow'] or active_prev[rid],
                                     name=jj['name'], pool=jj['pool'], queue_s=jj['queue_s'], run_s=jj['run_s'],
                                     conclusion=jj['conclusion'], completed_at=jj['completed_at'] or now))
            done_set.add(rid)
        if len(done_set) > 500:
            self.done_runs[r.repo] = set(sorted(done_set)[-250:])
        self.active_runs[r.repo] = active_now
        out['runner_wait'] = runner_wait(jobs.values())
        for e in action_entries:
            enrich_entry(e, jobs, now)
        return done


def runner_wait(jobs) -> Dict[str, Dict]:
    pools: Dict[str, Dict] = {}
    for j in jobs:
        if j['status'] == 'completed':
            continue
        p = pools.setdefault(j['pool'], dict(queued=0, in_progress=0, max_wait_s=0, waits=[], url=None))
        if j['status'] == 'in_progress':
            p['in_progress'] += 1
            if j['queue_s'] is not None:
                p['waits'].append(j['queue_s'])
        else:
            p['queued'] += 1
            if j['queue_s'] is not None:
                p['waits'].append(j['queue_s'])
                if j['queue_s'] >= p['max_wait_s']:
                    p['max_wait_s'], p['url'] = j['queue_s'], j.get('url')
    for p in pools.values():
        w = sorted(p.pop('waits'))
        p['median_wait_s'] = w[len(w) // 2] if w else None
        if not p['queued']:
            p['max_wait_s'] = max(w) if w else 0
    return pools


def enrich_entry(e, jobs, now):
    """Pick the entry's failed / slowest running / longest-queued check and its timing segments."""
    if e.get('train_state') and not e['checks']['total']:
        return  # waiting for admission is not a stalled CI check
    best, phase = None, None
    for c in e['checks']['all']:
        j = jobs.get(c.get('job_id')) if c.get('job_id') else None
        concl = (c.get('conclusion') or '').upper()
        if c['status'] == 'completed' and concl in FAILED:
            ph = 'failed'
            elapsed = (j['run_s'] if j else None) or (int((c['completed_at'] or now) - c['started_at']) if c['started_at'] else 0)
        elif c['status'] == 'in_progress':
            ph = 'running'
            elapsed = (j['run_s'] if j else None) or (int(now - c['started_at']) if c['started_at'] else 0)
        elif c['status'] != 'completed':
            ph = 'queued'
            elapsed = (j['queue_s'] if j else None) or 0
        else:
            continue
        rank = {'failed': 3, 'running': 2, 'queued': 1}[ph]
        key = (rank, elapsed)
        if best is None or key > best[0]:
            best = (key, c, j, elapsed)
            phase = ph
    if best is None:
        if e['state'] in ('AWAITING_CHECKS', 'QUEUED') and (e['wait_s'] or 0) >= STALL_S and not e['checks']['total']:
            e['stalled'] = True
        return
    _, c, j, elapsed = best
    label = None
    if j:
        label = j['runner_name'] or (j['labels'][0] if j['labels'] else None)
    e['slowest'] = dict(name=_check_name(c) if not j or not j.get('workflow') else f'{j["workflow"]} / {j["name"]}',
                        phase=phase, elapsed_s=int(elapsed or 0), url=(j or {}).get('url') or c.get('url'),
                        runner=label, pool=(j or {}).get('pool'), step=(j or {}).get('step'))
    queue_s = (j or {}).get('queue_s') or 0
    run_s = 0 if phase == 'queued' else int(elapsed or 0)
    e['segments'] = dict(wait_s=int(queue_s), run_s=run_s, failed=phase == 'failed')
    if phase == 'queued' and (queue_s or 0) >= STALL_S:
        e['stalled'] = True


def next_interval(cfg, *, active: bool, remaining: Optional[int]) -> int:
    base = cfg.poll_interval_active_s if active else cfg.poll_interval_idle_s
    if remaining is not None:
        if remaining < RATE_SLOWER:
            return max(base, INTERVAL_SLOWER_S)
        if remaining < RATE_SLOW:
            return max(base, INTERVAL_SLOW_S)
    return base
