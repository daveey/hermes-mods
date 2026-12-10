"""Owner-qualified hydrated cards, dependency traversal and request matching."""
from __future__ import annotations

from _panel_model_common import (
    TERMINAL,
    flat,
    key,
    obj,
    re,
    text,
)


def structural_dependency(row):
    """Aurora's typed dependency block: unmet parents, not a prose or human hold."""
    if row.get('block_kind') != 'dependency' or row.get('status') not in ('blocked', 'todo'):
        return False
    unmet = row.get('unmet_dependencies')
    return not (isinstance(unmet, int) and not isinstance(unmet, bool) and unmet <= 0)


def listed_task(ref, bundle):
    """Same-bundle listed row for an owner-compatible parent reference; never a new read."""
    cid = text(ref.get('id'))
    for task in bundle.get('tasks') or []:
        if not isinstance(task, dict) or task.get('id') != cid:
            continue
        for a, b in (((ref.get('home_gateway') or ref.get('gateway')), (task.get('home_gateway') or task.get('gateway'))),
                     (ref.get('profile'), task.get('profile')), (ref.get('board'), task.get('board'))):
            if a and b and a != b:
                return {}
        return {k: v for k, v in task.items() if not k.startswith('_')}
    return {}


def wait_target(row, bundle, detail):
    """Resolve the named dependency from already-hydrated evidence, never a new read."""
    if row.get('status') not in ('scheduled', 'todo', 'blocked', 'triage'):
        return None
    on = text(obj(row.get('wait')).get('waiting_on'))
    graph_refs = [obj(row.get(k)) for k in ('blocked_upstream', 'upstream') if obj(row.get(k)).get('id')]
    # A structural dependency block (Aurora `block_kind=dependency` with unmet
    # parents) is authoritative: a free-text block note in `waiting_on` never
    # replaces the graph edge. A canonical clock/CI/deploy wait still wins.
    canonical = re.match(r'(?:the clock until|ci\b|deploy\b|pr\b|pull request\b)', on, re.I)
    if structural_dependency(row) and graph_refs and not canonical:
        named = []
    else:
        # A clock, CI, deploy or release-authority annotation is not a parent wait.
        if on and not (re.match(r'(?:producer\s+)?card\b', on, re.I) or
                       re.match(r'external\b', on, re.I) or 'did not publish' in on):
            return None
        named = re.findall(r'\bt_[0-9a-f]+\b', on)
        if not named and on and not ('did not publish' in on or
                                     re.fullmatch(r'(?:producer\s+)?card(?:\s+parent)?', on, re.I)):
            # Only absent/unpublished or explicitly parent-only waits use ancestry.
            return None
    if named:
        # The published park owns its primary identity, including self-probes.
        # Graph ancestry is independent of that park and must never replace it.
        if named[0] == row.get('id'):
            return None
        refs = [next((ref for ref in graph_refs if ref.get('id') == named[0]), {'id': named[0]})]
    else:
        refs = graph_refs
    for ref in refs[:1]:
        cid = text(ref.get('id'))
        if not cid or cid == row.get('id'):
            continue
        linked = next((t for t in detail.get('link_tasks') or [] if isinstance(t, dict) and t.get('id') == cid), {})
        rec = owned_card({**linked, **ref}, bundle)
        hydration = obj(rec.get('detail'))
        task = obj(hydration.get('task'))
        # The owner-compatible listed row in this same bundle carries the card's
        # canonical wait and Aurora upstream edge; hydration (whose Aurora detail
        # task omits both) only overrides the fields it actually has.
        listed = listed_task(ref, bundle)
        dep = {**listed, **linked, **task, **ref}
        if hydration.get('source') and not dep.get('source'):
            dep['source'] = hydration['source']
        if not dep.get('title'):
            continue
        dep['board'] = dep.get('board') or rec.get('board') or row.get('board') or 'default'
        owner = hydration.get('owner')
        dep['gateway'] = (dep.get('home_gateway') or dep.get('gateway') or
                          (owner if isinstance(owner, str) else None) or
                          (bundle.get('gateway') if own_store(hydration) else None))
        dep['profile'] = dep.get('profile') or rec.get('profile') or row.get('profile') or bundle.get('profile')
        if dep.get('gateway') and dep.get('profile'):
            return dep
    return None


def wait_parents(dep, bundle, *, primary=True):
    """Hydrated next hops shared by the wait label and outline; no source reads."""
    # Reducer rows already crossed the listed-coordinate boundary. Rechecking
    # their presentation defaults would discard accepted legacy dependencies.
    hydration = obj(dep['_accepted_detail'] if '_accepted_detail' in dep else
                    owned_card(dep, bundle).get('detail'))
    if primary and text(obj(dep.get('wait')).get('waiting_on')):
        primary = wait_target(dep, bundle, hydration)
        return [primary] if primary else []
    parents = obj(hydration.get('links')).get('parents') or []
    if not parents:
        primary = wait_target(dep, bundle, hydration)
        return [primary] if primary else []
    linked = {t.get('id'): t for t in hydration.get('link_tasks') or [] if isinstance(t, dict)}
    result = []
    for pid in parents:
        rec = owned_card({'id': pid, **obj(linked.get(pid))}, bundle)
        detail = obj(rec.get('detail'))
        # A parent only listed in this bundle (no link_tasks, no hydration) still
        # carries its title, status, wait and upstream edge: keep walking it.
        # The listed row must agree with every owner coordinate hydration knows.
        hyd = obj(detail.get('task'))
        owner = detail.get('owner')
        fence = {'id': pid, **obj(linked.get(pid))}
        for coord, value in (('gateway', hyd.get('home_gateway') or hyd.get('gateway') or
                              (owner if isinstance(owner, str) else None)),
                             ('profile', hyd.get('profile') or rec.get('profile')),
                             ('board', hyd.get('board') or rec.get('board'))):
            if value:
                fence[coord] = value
                if coord == 'gateway':
                    fence['home_gateway'] = value
        listed = listed_task(fence, bundle)
        task = {**listed, **obj(linked.get(pid)), **hyd}
        if detail.get('source') and not task.get('source'):
            task['source'] = detail['source']
        if not task.get('title') or task.get('status') in TERMINAL:
            continue
        owner = detail.get('owner')
        task.update(id=pid, board=task.get('board') or rec.get('board') or dep.get('board'),
                    gateway=task.get('home_gateway') or task.get('gateway') or
                    (owner if isinstance(owner, str) else None) or
                    (bundle.get('gateway') if own_store(detail) else None),
                    profile=task.get('profile') or rec.get('profile') or dep.get('profile'))
        if task.get('gateway') and task.get('profile'):
            result.append(task)
    return sorted(result, key=key)


def wait_leaf(dependency, bundle):
    """Deepest unfinished hydrated parent; bounded, cycle-safe, and deterministic on ties."""
    best, best_depth = dependency, 0
    pending = [(dependency, 0, frozenset())]
    for _ in range(80):
        if not pending:
            break
        dep, depth, visited = pending.pop(0)
        identity = (dep.get('gateway'), dep.get('profile'), dep.get('board'), dep.get('id'))
        if identity in visited or dep.get('status') in TERMINAL:
            continue
        if depth > best_depth:
            best, best_depth = dep, depth
        pending.extend((task, depth + 1, visited | {identity}) for task in wait_parents(dep, bundle))
    return best


def own_store(detail):
    """Hydration read from the serving gateway's own authoritative board.

    `live` is its local SQLite board; `aurora` is its Aurora-primary board (the
    adapter's card detail carries no owner and no `link_tasks`). A replica or a
    remote detail is never equated to the serving gateway.
    """
    return obj(detail).get('source') in ('live', 'aurora')


def owned_card(row, bundle):
    """Reject contradictory owner coordinates before using id-keyed hydration.

    Older snapshots omit coordinates; keep that compatibility, but never let a
    known foreign gateway/board/profile lend its wait or event history to a row.
    """
    rec = obj(obj(bundle.get('cards')).get(str(row.get('id'))))
    detail = obj(rec.get('detail'))
    task = obj(detail.get('task'))
    owner = detail.get('owner')
    owner_gw = owner if isinstance(owner, str) else None
    gateway = (task.get('home_gateway') or task.get('gateway') or owner_gw or
               rec.get('gateway') or
               (bundle.get('gateway') if own_store(detail) else None))
    aliases = {bundle.get('gateway'), *(bundle.get('gateway_aliases') or [])} - {None, ''}
    actual_gw = row.get('gateway')
    if actual_gw:
        for candidate_gw in (task.get('home_gateway'), task.get('gateway'), owner_gw, rec.get('gateway')):
            if candidate_gw and candidate_gw != actual_gw and not (actual_gw in aliases and candidate_gw in aliases):
                return {}
    coordinates = {'gateway': gateway, 'board': task.get('board') or rec.get('board'),
                   'profile': task.get('profile') or rec.get('profile') or bundle.get('profile')}
    for field, value in coordinates.items():
        actual = row.get(field)
        if actual and value and actual != value:
            if field == 'gateway' and actual in aliases and value in aliases:
                continue
            return {}
    return rec


def card_events(row, bundle):
    """Listed/accepted history survives presentation-only serving defaults."""
    if 'events' in row:
        return row['events'] or []
    return obj(owned_card(row, bundle).get('detail')).get('events') or []


def wait_reason(row, bundle):
    """Only the current wait's owner text, never an older ask on running work."""
    if row.get('status') not in ('scheduled', 'blocked', 'triage', 'todo'):
        return ''
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        kind, payload = event.get('kind'), obj(event.get('payload'))
        if kind == 'decision_retained':
            disposition = obj(payload.get('disposition'))
            return flat(obj(payload.get('next_action')).get('instruction') or disposition.get('next_step') or disposition.get('summary'))
        if kind == 'spend_budget_triaged':
            return flat(payload.get('reason')) or 'the stage allowance needs review'
        if kind == 'decision_requested':
            return 'asks origin: ' + flat(payload.get('why') or payload.get('reason'))
        if kind in ('scheduled', 'continued', 'blocked'):
            awaiting = obj(payload.get('awaiting'))
            reason = flat(awaiting.get('why') or payload.get('reason') or payload.get('checkpoint'))
            return ('asks origin: ' if awaiting.get('kind') == 'chat' else '') + reason
        if kind in ('claimed', 'unblocked', 'completed', 'archived'):
            break
    return flat(row.get('block_reason')) if row.get('status') in ('blocked', 'triage') else ''


def _aliases(request):
    return [a for a in [*(request.get('aliases') or []), *(obj(request.get('scope')).get('sourceRefs') or [])]
            if isinstance(a, dict) and a.get('type') == 'kanban']


def _matches(row, alias, same_gateway=()):
    """`same_gateway`: other names of the serving gateway (its `install:<id>` owner id). Local card
    refs may stamp the install id while board rows carry the hub gateway name; without this the card
    and its own mirrored request both show as separate asks."""
    if row.get('source') == 'local-board' or str(alias.get('id')) != str(row.get('id')):
        return False
    if row.get('source') == 'aurora' or alias.get('source') == 'aurora' or alias.get('target') == 'aurora':
        # Aurora card IDs are globally unique across lanes; match regardless of lane vs 'default'
        # or 'aurora' gateway label vs local hub gateway name.
        return bool(row.get('id'))
    def gw(value):
        return 'self' if value and value in same_gateway else value
    def board_matches(row_board, alias_board):
        if row_board == alias_board:
            return True
        # Aurora cards carry their lane (e.g. 'babybear') as board while mirrored refs may stamp
        # local kanban sourceRefs with board='default'. Aurora card IDs are globally unique across
        # lanes, so equate lane <-> 'default' on the same gateway/profile.
        if row.get('source') == 'aurora' and alias_board == 'default' and row_board:
            return True
        return False
    return (
        str(alias.get('id')) == str(row.get('id'))
        and bool(row.get('gateway')) and gw(row['gateway']) == gw(alias.get('gatewayId'))
        and bool(row.get('profile')) and row['profile'] == alias.get('profile')
        and bool(row.get('board')) and board_matches(row['board'], alias.get('board'))
    )


def _parked(row, on):
    state = row.get('status')
    up = obj(row.get('upstream'))
    unpublished = not on or 'did not publish' in on
    if not unpublished:
        return on
    if up.get('id'):
        return 'waiting on parent card'
    return f'{state or "status unknown"} · execution reason unknown'


