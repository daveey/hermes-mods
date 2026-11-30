"""Read-only reuse of canonical release offers by their linked local chats.

This is presentation, not release authorization: the decision still goes to the
original request owner and the existing receiver revalidates its exact snapshot.
Never create a request or infer consent from a chat link.
"""
import json


def requests(core, store, home, owners, *, presenter):
    out = {o['storedSessionId']: [] for o in owners}
    if not owners or not store.path.exists():
        return out
    namespaces = {store._ns(o) for o in owners}
    # First capture only immutable candidates. Do not hold the store while
    # reading a board, nor carry a connection across presentation callbacks.
    with store._read() as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='kanban_projections'").fetchone():
            return out
        rows = c.execute(
            'SELECT p.*,v.body FROM kanban_projections p JOIN requests r '
            'ON r.namespace=p.namespace AND r.id=p.request_id AND r.session=p.session '
            'JOIN revisions v ON v.namespace=r.namespace AND v.id=r.id AND v.revision=r.revision '
            "WHERE r.state='open' AND r.resolution IS NULL AND r.namespace IN "
            '(SELECT value FROM json_each(?))', (json.dumps(list(namespaces)),)).fetchall()
    candidates = []
    for row in rows:
        try:
            snap, frozen, current = (json.loads(row[k]) for k in ('snapshot', 'request', 'body'))
            if (snap.get('remote') or not isinstance(snap.get('ask', {}).get('release_target'), dict)
                    or snap['ask'].get('interaction') != 'approval' or current != frozen):
                continue
            owner = current['owner']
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
            if not {'task_chat_links', 'kanban_sync_state'} <= tables:
                continue  # legacy unqualified memberships cannot share consent
            gateway = c.execute('SELECT gateway_id FROM kanban_sync_state LIMIT 1').fetchone()
            if not gateway or not gateway[0]:
                continue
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
