"""Display-only blocker projection over accepted card snapshots."""
from __future__ import annotations

from _panel_model_attention import (
    _cp_panel_bucket,
    agent_hold,
    human_owned,
    triage_entry,
)
from _panel_model_cards import (
    _aliases,
    _matches,
    owned_card,
    wait_leaf,
    wait_parents,
    wait_reason,
    wait_target,
)
from _panel_model_common import (
    clean,
    key,
    datetime,
    model_text,
    number,
    obj,
    re,
    relative,
    seconds,
    short_dur,
    target,
    text,
    where_text,
)
from _panel_model_waits import (
    DEFERRED_ANCESTOR_S,
    _HASHY,
    _URL,
    _deploy_target,
    _pr_number,
    wait_info,
)


def stuck_waiting_roots(rows, bundle):
    """Snapshot-scoped blast radius; CP alone decides whether a wait is stuck.

    Resolve roots only over accepted owner-qualified dependency snapshots. Missing
    hydration/cycles stay unknown, never infer a stuck root from a blocked status.
    Counts are distinct waiting cards in this panel snapshot, not global totals.
    """
    roots_by_card, dependents = {}, {}
    aliases = frozenset(g for g in [bundle.get('gateway'), *(bundle.get('gateway_aliases') or [])] if g)
    for row in rows:
        if (row.get('source') != 'aurora' or _cp_panel_bucket(row) != 'waiting'
                or row.get('transitively_stuck') is not True or row.get('effectively_deferred') is True):
            continue
        pending = list(wait_parents(row, bundle, primary=False))
        visited, roots = {key(row)}, {}
        for _ in range(80):
            if not pending:
                break
            parent = pending.pop(0)
            identity = key(parent)
            if (parent.get('stale') or parent.get('partial_source_unknown')
                    or any(parent.get(coord) != row.get(coord) for coord in ('profile', 'board'))
                    or (parent.get('gateway') != row.get('gateway')
                        and not {parent.get('gateway'), row.get('gateway')} <= aliases)):
                continue
            if identity in visited:
                continue
            visited.add(identity)
            if parent.get('source') == 'aurora' and parent.get('panel_bucket') in ('stuck', 'needs_you', 'failed_done'):
                roots[identity] = {**target(parent), 'title': clean(parent.get('title'))}
                dependents.setdefault(identity, set()).add(key(row))
            else:
                pending.extend(wait_parents(parent, bundle, primary=False))
        roots_by_card[key(row)] = roots
    return {card: [{**root, 'waiting_count': len(dependents[identity]),
                    'count_scope': 'panel_snapshot'}
                   for identity, root in sorted(roots.items())]
            for card, roots in roots_by_card.items()}


def waiting_blocker(row, view, bundle, now, *, wire=False, chain=True, requests=None):
    """Display-only projection of accepted snapshots, after classification. Never reads a source."""
    wait = obj(row.get('wait'))
    external = obj(wait.get('external'))
    wi = wait_info(row, now, wire=wire)
    on = text(wait.get('waiting_on'))
    requests = requests if requests is not None else bundle.get('requests') or []
    aliases = frozenset(g for g in [bundle.get('gateway'), *(bundle.get('gateway_aliases') or [])] if g)
    matched = [r for r in requests if any(_matches(row, a, aliases) for a in _aliases(r))]
    current_human = human_owned(row) and (not matched or any(
        r.get('state') in ('open', 'needs_context') and not r.get('resolution') for r in matched))

    def known_time(value):
        # Unknown ages stay unknown; creation/read time is never a wait clock.
        at = seconds(value) if not isinstance(value, bool) else 0
        return at if 0 < at <= now else None

    since = known_time(wait.get('waiting_since'))
    status: dict = {'word': 'waiting'}
    if since is not None:
        status['since'] = since
    result = {'kind': 'UNKNOWN', 'target': {'label': 'unpublished blocker'}, 'status': status,
              'last_known': bool(row.get('stale') or row.get('partial_source_unknown')
                                 or view.get('last_wait_kind')
                                 or (view.get('evidence_state') == 'unknown' and not view.get('parked'))
                                 or any(isinstance(d, str) and d.startswith('Historical board status:')
                                        for d in view.get('details') or []))}
    detail = obj(row.get('_accepted_detail')) or obj(owned_card(row, bundle).get('detail'))
    dependency = wait_target(row, bundle, detail) if chain else None
    if (chain and not dependency and not on and obj(detail.get('links')).get('parents')
            and row.get('status') not in ('running', 'review') and row.get('kind') not in ('subagent', 'process')):
        parents = wait_parents(row, bundle)
        dependency = parents[0] if parents else None
    if dependency:
        result.update(kind='CARD', target={'label': clean(dependency.get('title')),
                      'card': {**target(dependency), 'title': clean(dependency.get('title'))}})
        status['word'] = text(dependency.get('status')) or 'unknown'
        status.pop('since', None)  # the dependent's park is not the parent's status clock
        leaf = wait_leaf(dependency, bundle)
        leaf_view = {'parked': True}
        projected, _ = waiting_blocker(leaf, leaf_view, bundle, now, wire=wire, chain=False, requests=requests)
        if projected['kind'] != 'UNKNOWN':
            result['then'] = {'kind': projected['kind'], 'label': projected['target']['label'],
                              'status': projected['status']}
            due = number(projected['status'].get('since'))
            if projected['kind'] == 'TIMER' and projected['status'].get('word') == 'left' and due - now > DEFERRED_ANCESTOR_S:
                # An intentional future clock at the root defers the whole chain; it is not a stall.
                result['effectively_deferred'] = True
        elif leaf is not dependency and clean(leaf.get('title')):
            # The root's own wait is not published here; still name the root card.
            result['then'] = {'kind': 'CARD', 'label': clean(leaf.get('title')),
                              'status': {'word': text(leaf.get('status')) or 'unknown'}}
        result['last_known'] |= projected['last_known']
    elif wi.get('kind') == 'clock':
        result.update(kind='TIMER', target={'label': wi.get('prerequisite') or 'scheduled check'})
        match = re.match(r'the clock until (\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC\b', on)
        assert match is not None  # wait_info validated this same canonical clock
        due = datetime.fromisoformat(f'{match[1]}T{match[2]}:00+00:00').timestamp()
        status['word'] = 'left' if due >= now else 'overdue'
        status['since'] = due  # TIMER's status clock is its deadline, not the park's start
        status['text'] = ((relative(due, 'remaining') if wire else short_dur(due - now)) + ' left'
                          if due >= now else 'overdue by ' +
                          (relative(due, 'elapsed') if wire else short_dur(now - due)))
    elif wi.get('kind') in ('ci', 'deploy') or re.match(r'(?:pr|pull request)(?![-\w])', on, re.I):
        kind = wi.get('kind', 'pr').upper()
        urls = [text(external.get('url')), *wi['urls'], text(row.get('pr_url'))]
        url = next((u for u in urls if re.match(r'^https?://', u)), '')
        pr = _pr_number(row, urls, on)
        repo_match = next((m for u in urls if (m := re.search(r'github\.com/([^/\s]+/[^/\s]+)', u))), None)
        repo = repo_match[1] if repo_match else ''
        run = next((m[1] for u in urls if (m := re.search(r'/actions/runs/(\d+)', u))), '')
        label = (f'{repo + " " if repo else ""}PR #{pr}' if pr else
                 f'{repo + " " if repo else ""}run #{run}' if run else repo or kind)
        if kind == 'DEPLOY':
            label = _deploy_target(row, urls, on).removeprefix(' · ') or 'deployment'
        result.update(kind=kind, target={'label': label})
        for field, value in (('repo', repo), ('number', int(pr) if pr else None),
                             ('run_id', run), ('sha', text(external.get('sha')))):
            if value:
                result['target'][field] = value
        if url:
            result['url'] = url
        status['word'] = text(external.get('job')) or 'waiting'
        # A poll observation is not a job transition. Older adapters publish no
        # status clock; never label time since last poll as time spent running.
        status.pop('since', None)
        transitioned = known_time(external.get('state_since'))
        if transitioned is not None:
            status['since'] = transitioned
        checks = obj(external.get('checks'))
        if all(type(checks.get(k)) is int and checks[k] >= 0 for k in ('passed', 'failed', 'running', 'total')):
            result['checks'] = {k: checks[k] for k in ('passed', 'failed', 'running', 'total')}
    elif view.get('retained_disposition'):
        result.update(kind='UNKNOWN', target={'label': view['retained_disposition']['text']})
        status['word'] = 'stopped'
        status.pop('since', None)
    elif view.get('kind') == 'decision':
        result.update(kind='AGENT', target={'label': 'decision delivery'})
        status['word'] = 'pending'
    elif current_human:
        result.update(kind='YOU', target={'label': 'your decision'})
        status['word'] = 'pending'
    elif row.get('status') in ('running', 'review') or row.get('kind') in ('subagent', 'process'):
        result.update(kind='RUNNING', target={'label': where_text(row) or model_text(row) or 'worker'})
        status['word'] = 'review' if row.get('status') == 'review' else 'running'
        started = known_time(row.get('current_run_started_at')) or known_time(row.get('started_at'))
        status.pop('since', None)
        if started is not None:
            status['since'] = started
        if row.get('current_run_id'):
            result['target']['run_id'] = str(row['current_run_id'])
    elif agent_hold(row, bundle) or view.get('wait_kind') == 'agent' or view.get('last_wait_kind') == 'agent' or matched or re.match(r'owning chat\b', on, re.I):
        reason = re.sub(r'^asks origin:\s*', '', wait_reason(row, bundle))
        result.update(kind='AGENT', target={'label': ('this chat decides: ' + reason[:160]) if reason and not matched else 'agent continuation' if matched else clean(view.get('detail')) or 'agent decision'})
        status['word'] = 'deciding' if reason and not matched else 'pending'
        entered = known_time(triage_entry(row, bundle))
        if entered is not None:
            status['since'] = entered
    if result['kind'] == 'UNKNOWN' and not view.get('retained_disposition'):
        status['word'] = 'unknown'
        if on and 'did not publish' not in on and 'untyped block' not in on:
            # A published wait names its target even when no richer kind applies.
            result['target'] = {'label': clean(_HASHY.sub('', _URL.sub('', on)))[:160] or 'published wait'}
            status['word'] = 'waiting'
    return result, since


