"""CP event evidence alongside an active spend review (no SQLite fixture)."""
from test_model import NOW, bundle, task


def retained_bundle(api, cp, readers, *, pending=False, newer=False):
    card_id = 'retained-card'
    events = [
        {'id': 'old', 'kind': 'decision_retained', 'created_at': NOW - 8000,
         'payload': {'disposition': {'reason': 'decision_pending' if pending else 'scope_stopped'}}},
        {'id': 'review', 'kind': 'spend_review_escalated', 'created_at': NOW - 7000,
         'payload': {'reason': 'Original acceptance unmet'}},
    ]
    if newer:
        events.append({'id': 'new', 'kind': 'claimed', 'created_at': NOW - 6000, 'payload': {}})
    cp.cards[card_id] = {'card': {'id': card_id, 'title': 'Incomplete work with evidence retained',
                                'status': 'triage', 'lane': 'default', 'created_at': NOW - 9000},
                         'events': events}
    detail = readers._aurora_cp_card_detail(card_id, 'default')['detail']
    assert detail['events'] == events
    row = task(card_id, status='triage', gateway='hub')
    row.pop('wait', None)
    return bundle(row, cards={card_id: {'board': 'default', 'detail': detail}},
                  gateway='hub', profile='default')
