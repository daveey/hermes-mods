"""Historical local event evidence alongside the active spend review."""
from hermes_cli import kanban_db
from test_model import NOW, bundle, task


def retained_bundle(api, conn, readers, *, pending=False, newer=False):
    title = 'Incomplete work with evidence retained'
    card_id = kanban_db.create_task(conn, title=title, initial_status='running')
    conn.execute("UPDATE tasks SET status='triage',created_at=? WHERE id=?", (NOW - 9000, card_id))
    retained = {'disposition': {'reason': 'decision_pending' if pending else 'scope_stopped'}}
    conn.execute('INSERT INTO task_events(task_id,kind,created_at,payload) VALUES (?,?,?,?)',
                 (card_id, 'decision_retained', NOW - 8000, api.json.dumps(retained)))
    escalation = {'reason': 'Original acceptance unmet'}
    conn.execute('INSERT INTO task_events(task_id,kind,created_at,payload) VALUES (?,?,?,?)',
                 (card_id, 'spend_review_escalated', NOW - 7000, api.json.dumps(escalation)))
    if newer:
        conn.execute('INSERT INTO task_events(task_id,kind,created_at,payload) VALUES (?,?,?,?)',
                     (card_id, 'claimed', NOW - 6000, '{}'))
    conn.commit()
    detail = readers._detail(conn, card_id, 'default', False)
    row = task(card_id, status='triage', gateway='hub')
    row.pop('wait', None)
    return bundle(row, cards={card_id: {'board': 'default', 'detail': detail}},
                  gateway='hub', profile='default')
