"""CP event evidence alongside an active spend review (no SQLite fixture)."""
from test_model import NOW, bundle, task


def retained_bundle(api, cp, readers, *, pending=False, newer=False, normal_reader=False, wire_dates=False):
    card_id = 'retained-card'
    events = [
        {'id': 'old', 'kind': 'decision_retained', 'created_at': NOW - 8000,
         'payload': {'disposition': {'reason': 'decision_pending' if pending else 'scope_stopped'}}},
        {'id': 'review', 'kind': 'spend_review_escalated', 'created_at': NOW - 7000,
         'payload': {'reason': 'Original acceptance unmet'}},
    ]
    if newer:
        events.append({'id': 'new', 'kind': 'claimed', 'created_at': NOW - 6000, 'payload': {}})
    import copy
    from datetime import datetime, timezone
    wire_events = copy.deepcopy(events)
    if wire_dates:
        for event in wire_events:
            event['created_at'] = datetime.fromtimestamp(event['created_at'], timezone.utc).isoformat()
    cp.cards[card_id] = {'card': {'id': card_id, 'title': 'Incomplete work with evidence retained',
                                'status': 'triage', 'lane': 'default', 'created_at': NOW - 9000},
                         'events': wire_events}
    read = readers.card if normal_reader else readers._aurora_cp_card_detail
    detail = read(card_id, 'default')['detail']
    assert detail['events'] == events
    # Neither translator may manufacture the full-history retained_stop receipt
    # from these old events, even though spend-review evidence must survive.
    assert not detail['task'].get('retained_stop')
    gateway = detail['task'].get('home_gateway') or detail['task'].get('gateway') or 'hub'
    row = task(card_id, status='triage', gateway=gateway)
    row.pop('wait', None)
    return bundle(row, cards={card_id: {'board': 'default', 'detail': detail}},
                  gateway=gateway, profile='default')
