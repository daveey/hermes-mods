"""The console's user-facing census is selected before the hard cap."""
import json
import sqlite3

import pytest


def test_orchestrator_projection_filters_execution_sources_before_limit(api_client):
    client, _, state = api_client
    with sqlite3.connect(state / 'hub.db') as db:
        db.execute("DELETE FROM published WHERE coll='sessions'")
        db.execute("DELETE FROM replica WHERE coll='sessions'")
        sources = [('kanban', {}), ('cron', {}), ('subagent', {}),
                   ('oneshot', {'automated': True}), ('unknown', {'is_internal_child': True}),
                   ('desktop', {}), ('unknown', {})]
        for i, (source, flags) in enumerate(sources):
            raw = {'id': str(i), 'source': source, 'profile': 'default',
                   'title': 'kanban is only a title', 'activity': 1700000000 - i, **flags}
            db.execute('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
                       ('mini', 'sessions', 'default/' + str(i), 1, i + 1, json.dumps(raw), 1700000000000))
    full = client.get('/sessions?limit=1').json()
    assert full['sessions'][0]['id'] == '0'
    selected = client.get('/sessions?projection=orchestrator&limit=1').json()
    assert selected['inventory_scope'] == 'user-facing'
    assert selected['total'] == 2 and selected['has_more'] is True
    assert [r['id'] for r in selected['sessions']] == ['5']
    complete = client.get('/sessions?projection=orchestrator&limit=5000').json()
    assert complete['total'] == 2 and complete['has_more'] is False
    assert [r['id'] for r in complete['sessions']] == ['5', '6']
    assert 'title' in complete['sessions'][0]  # canonical status/full fields not stripped
    excluded = client.get('/sessions?projection=orchestrator&exclude=mini').json()
    assert excluded['total'] == 0 and excluded['sessions'] == []


@pytest.mark.parametrize('count', [5000, 5001])
def test_orchestrator_projection_reports_actual_truncation(api_client, count):
    client, _, state = api_client
    with sqlite3.connect(state / 'hub.db') as db:
        db.execute("DELETE FROM published WHERE coll='sessions'")
        db.execute("DELETE FROM replica WHERE coll='sessions'")
        db.executemany('INSERT INTO replica VALUES (?,?,?,?,?,?,?)',
            [('mini', 'sessions', str(i), 1, i + 1, json.dumps({'id': str(i), 'profile': 'default'}),
              1700000000000) for i in range(count)])
    data = client.get('/sessions?projection=orchestrator&limit=20000').json()
    assert len(data['sessions']) == 5000 and data['total'] == count
    assert data['has_more'] is (count > 5000)
