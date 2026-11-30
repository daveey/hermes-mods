"""Read-only reuse of canonical release offers by their linked local chats.

This is presentation, not release authorization: the decision still goes to the
original request owner and the existing receiver revalidates its exact snapshot.
Never create a request or infer consent from a chat link.
"""
import json


def recorded_task_requests(core, store, owner, board, task, *, presenter):
    """Historical result discovery only, never a current release offer.

    The existing exact-owner operation/receipt endpoints remain authoritative.
    No localStorage scope or client-supplied request metadata is required.
    """
    if not store.path.exists():
        return []
    ns = core._json([owner['gatewayId'], owner['profile']])
    with store._read() as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'kanban_projections', 'requests', 'revisions'} <= tables:
            return []
        rows = c.execute(
            'SELECT p.*,v.body FROM kanban_projections p JOIN requests r '
            'ON r.namespace=p.namespace AND r.id=p.request_id AND r.session=p.session '
            'JOIN revisions v ON v.namespace=r.namespace AND v.id=r.id AND v.revision=r.revision '
            "WHERE p.namespace=? AND p.board=? AND p.task=? AND r.state IN ('open','resolved') "
            'AND r.resolution IS NOT NULL', (ns, board, task)).fetchall()
    selected = {}
    owners = {}
    for row in rows:
        try:
            frozen, snapshot, body = (json.loads(row[k]) for k in ('request', 'snapshot', 'body'))
            original = frozen['owner']
            if (body != frozen or snapshot.get('remote') or snapshot.get('task') != task
                    or snapshot.get('session') != row['session']
                    or not isinstance(snapshot.get('ask', {}).get('release_target'), dict)
                    or snapshot['ask'].get('interaction') != 'approval'
                    or original['storedSessionId'] != row['session'] or store._ns(original) != ns
                    or frozen['requestId'] != row['request_id']):
                continue
            key = (row['session'], row['request_id'])
            selected[key] = frozen
            owners[row['session']] = original
        except (ValueError, TypeError, KeyError):
            continue
    result = []
    for view in presenter.views(list(owners.values()), include_withdrawn=False) if selected else []:
        frozen = selected.get((view['owner']['storedSessionId'], view['requestId']))
        resolution = view.get('resolution') or {}
        if (frozen is not None and view['state'] in ('open', 'resolved')
                and resolution.get('revision') == frozen['revision']
                and isinstance(resolution.get('operationId'), str) and resolution['operationId']
                and all(view.get(k) == v for k, v in frozen.items() if k != 'state')):
            result.append(view)
    return result


def requests(core, store, home, owners, *, presenter, task_target=None):
    """Reuse existing offers; task_target is a namespace-local visibility lookup.

    In task mode owners supplies the authenticated server namespace (not a chat
    link). It never supplies or changes the canonical request's decision owner.
    """
    out = {o['storedSessionId']: [] for o in owners}
    if not owners or not store.path.exists():
        return out
    def namespace(owner):
        if task_target is not None and owner['storedSessionId'] == '':
            core._string(owner['gatewayId'])
            core._string(owner['profile'])
            return core._json([owner['gatewayId'], owner['profile']])
        return store._ns(owner)
    namespaces = {namespace(o) for o in owners}
    # First capture only immutable candidates. Do not hold the store while
    # reading a board, nor carry a connection across presentation callbacks.
    with store._read() as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'kanban_projections', 'requests', 'revisions'} <= tables:
            return out
        target_sql = ' AND p.board=? AND p.task=?' if task_target is not None else ''
        rows = c.execute(
            'SELECT p.*,v.body FROM kanban_projections p JOIN requests r '
            'ON r.namespace=p.namespace AND r.id=p.request_id AND r.session=p.session '
            'JOIN revisions v ON v.namespace=r.namespace AND v.id=r.id AND v.revision=r.revision '
            "WHERE r.state='open' AND r.resolution IS NULL AND r.namespace IN "
            '(SELECT value FROM json_each(?))' + target_sql,
            (json.dumps(list(namespaces)), *(task_target or ()))).fetchall()
    candidates = []
    for row in rows:
        try:
            snap, frozen, current = (json.loads(row[k]) for k in ('snapshot', 'request', 'body'))
            if (snap.get('remote') or not isinstance(snap.get('ask', {}).get('release_target'), dict)
                    or snap['ask'].get('interaction') != 'approval' or current != frozen):
                continue
            owner = current['owner']
            if task_target is not None and (
                    snap.get('task') != row['task'] or snap.get('session') != row['session']
                    or current.get('requestId') != row['request_id']):
                continue
            if owner['storedSessionId'] != row['session'] or store._ns(owner) != row['namespace']:
                continue
            candidates.append((dict(row), snap, owner))
        except (ValueError, TypeError, KeyError):
            continue  # corrupt optional binding is not authority
    if not candidates:
        return out
    c = core._ro_connect(core._state_db(home), timeout=2)
    try:
        present = {r[0] for r in c.execute('SELECT id FROM sessions WHERE id IN '
                   '(SELECT value FROM json_each(?))',
                   (json.dumps([o['storedSessionId'] for _, _, o in candidates]),))}
    finally:
        c.close()
    candidates = [item for item in candidates if item[2]['storedSessionId'] in present]
    boards = dict(core.kanban_boards(home))
    selected = {}
    for board in {row['board'] for row, _, _ in candidates}:
        if board not in boards:
            continue
        c = core._ro_connect(boards[board], timeout=2)
        try:
            c.execute('BEGIN')
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {'tasks', 'task_events'}
            if task_target is None:
                required.update({'task_chat_links', 'kanban_sync_state'})
            if not required <= tables:
                continue  # legacy unqualified memberships cannot share consent
            # Task details already carries the authenticated selected server's
            # namespace; a local-only board need not pretend to be sync-active.
            # Linked-chat sharing still needs the canonical gateway/link fence.
            gateways = (c.execute('SELECT DISTINCT gateway_id FROM kanban_sync_state').fetchall()
                        if 'kanban_sync_state' in tables else [])
            if 'kanban_sync_state' in tables and (len(gateways) != 1 or not gateways[0][0]):
                continue
            gateway = gateways[0] if gateways else None
            for row, snap, owner in candidates:
                if row['board'] != board:
                    continue
                task = c.execute('SELECT status,human_request FROM tasks WHERE id=?', (row['task'],)).fetchone()
                if not task or task[0] not in ('blocked', 'triage'):
                    continue
                try:
                    ask = json.loads(task[1] or 'null')
                except (TypeError, ValueError):
                    continue
                generation = c.execute(
                    'SELECT MAX(id) FROM task_events WHERE task_id=? AND kind IN '
                    "('created','blocked','block_loop_detected','unblocked','archived','completed')",
                    (row['task'],)).fetchone()[0]
                if ask != snap['ask'] or generation != snap['generation']:
                    continue
                if task_target is not None:
                    key = (row['namespace'], row['session'], row['request_id'])
                    for target in owners:
                        if namespace(target) == row['namespace']:
                            selected.setdefault(target['storedSessionId'], {})[key] = json.loads(row['request'])
                    continue
                assert gateway is not None  # linked mode requires qualified sync state above
                links = c.execute(
                    'SELECT chat_session FROM task_chat_links WHERE task_id=? AND released=0 '
                    "AND kind IN ('created','shepherd') AND chat_gateway=? "
                    "AND COALESCE(NULLIF(chat_profile,''),'default')=?",
                    (row['task'], gateway[0], owner['profile'])).fetchall()
                for link in links:
                    target = next((o for o in owners if o['storedSessionId'] == link[0]
                                   and store._ns(o) == row['namespace']), None)
                    if target:
                        key = (row['namespace'], row['session'], row['request_id'])
                        selected.setdefault(link[0], {})[key] = json.loads(row['request'])
        finally:
            c.close()
    if task_target is not None and any(len(keys) > 1 for keys in selected.values()):
        raise core.ActionError('Ambiguous current task release requests', 409)
    original_owners = {tuple(sorted(owner.items())): owner for _, _, owner in candidates}
    views = presenter.views(list(original_owners.values()), include_withdrawn=False) if selected else []
    for view in views:
        owner = view['owner']
        key = (store._ns(owner), owner['storedSessionId'], view['requestId'])
        if view['state'] != 'open' or view.get('resolution'):
            continue
        for session, keys in selected.items():
            frozen = keys.get(key)
            if frozen is not None and all(view.get(k) == v for k, v in frozen.items()):
                # Read-local evidence, never stored approval or write authority.
                out[session].append(dict(view, release_binding_current=True))
    return out
