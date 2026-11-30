"""Same-snapshot card coverage including automation asks with no chat link."""
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
import test_api as fixtures

api = fixtures.api


def evidence(db, **rows):
    return SimpleNamespace(connection=lambda _: db, row=lambda tid: rows.get(tid, {
        'id': tid, 'created_on': 'source-owner'}))


@pytest.mark.parametrize('owner,board', [
    ('source-a', 'default'), ('source-b', 'default'), ('source-a', 'other')])
def test_attention_target_uses_selected_card_owner_not_linked_chat(api, owner, board):
    hr = {'action': 'Choose', 'why_human': 'Only you', 'interaction': 'reply',
          'scope': 'This card', 'evidence': 'Choice needed'}
    raw = {'id': 'same-id', 'status': 'blocked', 'human_request': hr,
           'gateway': 'stale-owner', 'profile': 'foreign-profile'}
    with closing(sqlite3.connect(':memory:')) as db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,released)')
        db.execute('INSERT INTO task_chat_links VALUES (?,?,?,?,?)',
                   ('same-id', 'linked-chat-host', 'chat-profile', 'chat', 0))
        selected = {'id': 'same-id', 'created_on': owner}
        result = api._attention_module().project(
            [{'id': 'same-id', 'reason': 'you', 'attention': raw, 'lane': 'work'}],
            evidence(db, **{'same-id': selected}), board=board)
    assert result['available']
    row, = result['rows']
    assert row['target'] == {'id': 'same-id', 'gateway': owner, 'profile': 'default', 'board': board}
    assert row['key'] == f'{owner}:default:{board}:same-id'
    assert row['links'][0]['chat_gateway'] == 'linked-chat-host'
    assert raw == {'id': 'same-id', 'status': 'blocked', 'human_request': hr,
                   'gateway': 'stale-owner', 'profile': 'foreign-profile'}


def test_unknown_replica_owner_never_inherits_chat_or_other_card(api):
    hr = {'action': 'Choose', 'why_human': 'Only you', 'interaction': 'reply',
          'scope': 'This card', 'evidence': 'Choice needed'}
    with closing(sqlite3.connect(':memory:')) as db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,released)')
        db.execute('INSERT INTO task_chat_links VALUES (?,?,?,?,?)', ('ask', 'chat-host', 'default', 'chat', 0))
        selected = evidence(db, ask={'id': 'ask', 'created_on': None})
        selected.local = object()  # Selected connection is the fleet, not local.
        result = api._attention_module().project(
            [{'id': 'ask', 'reason': 'you', 'attention': {
                'id': 'ask', 'status': 'blocked', 'human_request': hr}, 'lane': 'work'}],
            selected, board='default')
    assert not result['available'] and result['rows'] == []


def test_mixed_source_attention_uses_selected_owner(api):
    sources = pytest.importorskip('hermes_cli.kanban_lanes_sources')
    hr = {'action': 'Choose', 'why_human': 'Only you', 'interaction': 'reply',
          'scope': 'This card', 'evidence': 'Choice needed'}
    with closing(sqlite3.connect(':memory:')) as local, closing(sqlite3.connect(':memory:')) as fleet:
        for db in (local, fleet):
            db.row_factory = sqlite3.Row
            db.executescript('''
                CREATE TABLE tasks(id,status,sync_version,created_at,created_on);
                CREATE TABLE kanban_sync_outbox(table_name,row_uid,fields,state);
                CREATE TABLE kanban_sync_tombstones(table_name,row_uid);
                CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,released);
            ''')
        for db, revisions in ((local, (3, 1)), (fleet, (1, 3))):
            for tid, revision in zip(('local-card', 'fleet-card'), revisions):
                owner = tid + '-owner' if revision == 3 else 'losing-owner'
                db.execute('INSERT INTO tasks VALUES (?,?,?,?,?)', (tid, 'blocked', revision, 100, owner))
                db.execute('INSERT INTO task_chat_links VALUES (?,?,?,?,?)',
                           (tid, 'foreign-chat', 'chat-profile', 'chat', 0))
        selected = sources.Sources(local, fleet)
        cards = [{'id': tid, 'reason': 'you', 'lane': 'work', 'attention': {
            'id': tid, 'status': 'blocked', 'human_request': hr}} for tid in ('local-card', 'fleet-card')]
        result = api._attention_module().project(cards, selected, board='research-board')
    assert result['available']
    assert [row['target'] for row in result['rows']] == [
        {'id': tid, 'gateway': tid + '-owner', 'profile': 'default', 'board': 'research-board'}
        for tid in ('local-card', 'fleet-card')]
    assert all(row['links'][0]['chat_gateway'] == 'foreign-chat' for row in result['rows'])


def test_red_card_partition_matches_lane_total(api):
    asks = pytest.importorskip('hermes_cli.kanban_open_asks')
    if not hasattr(asks, 'needs_you'):
        pytest.skip('requires companion shared attention core')
    from hermes_cli.kanban_lanes_flow import classify_reason, classify_step
    hr = {'action': 'Choose the route', 'why_human': 'Only you know', 'interaction': 'reply', 'scope': 'This card', 'evidence': 'Choice needed'}
    cards = [{'id': name, 'title': name, 'status': status, 'human_request': hr if human else None,
              'block_kind': 'capability', 'lane': 'work'}
             for name, status, human in [('linked', 'blocked', True), ('headless', 'blocked', True),
                                         ('released', 'blocked', True), ('stale-kind', 'scheduled', False)]]
    raw = [{**card, 'reason': classify_reason(card, classify_step(card)), 'attention': card} for card in cards]
    with closing(sqlite3.connect(':memory:')) as db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,released)')
        db.executemany('INSERT INTO task_chat_links VALUES (?,?,?,?,?)',
                       [('linked', 'edge', 'default', 'chat', 0), ('released', 'edge', 'default', 'old', 1)])
        attention = api._attention_module().project(raw, evidence(db))
    assert attention['available']
    rows = attention['rows']
    assert {row['id'] for row in rows} == {'linked', 'headless', 'released'}
    assert {row['id'] for row in rows if row['unlinked']} == {'headless', 'released'}
    snap = {'lanes': {'work': {}}}
    for expanded in (False, True):
        view = api._view_module().project(snap, {'cards': raw, 'attention': attention}, expanded)
        assert view['status']['you'] == len(view['attention']['rows']) == 3
        assert sum(bool(r['links']) for r in rows) + sum(r['unlinked'] for r in rows) == 3


def test_board_and_owner_identity_survive_attention_projection(api):
    hr = {'action': 'Choose', 'why_human': 'Only you', 'interaction': 'reply',
          'scope': 'This card', 'evidence': 'Choice needed'}
    with closing(sqlite3.connect(':memory:')) as db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,released)')
        db.executemany('INSERT INTO task_chat_links VALUES (?,?,?,?,?)',
                       [('ask', 'edge-a', None, 'kanban_owner_terminal', 0),
                        ('ask', 'edge-b', None, 'kanban_owner_terminal', 0)])
        result = api._attention_module().project(
            [{'id': 'ask', 'reason': 'you', 'attention': {
                'id': 'ask', 'status': 'blocked', 'human_request': hr}, 'lane': 'work'}],
            evidence(db), board='bb')
    row, = result['rows']
    assert row['target']['board'] == 'bb'
    assert row['key'] == 'source-owner:default:bb:ask'
    assert [link['chat_gateway'] for link in row['links']] == ['edge-a', 'edge-b']
    assert all(link['chat_session'] == 'kanban_owner_terminal' for link in row['links'])


def test_created_and_shepherd_links_to_one_chat_render_once(api):
    hr = {'action': 'Choose', 'why_human': 'Only you', 'interaction': 'reply',
          'scope': 'This card', 'evidence': 'Choice needed'}
    with closing(sqlite3.connect(':memory:')) as db:
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,kind,released)')
        db.executemany('INSERT INTO task_chat_links VALUES (?,?,?,?,?,?)',
                       [('ask', 'edge', 'default', 'chat', 'created', 0),
                        ('ask', 'edge', 'default', 'chat', 'shepherd', 0),
                        ('ask', 'edge', 'default', 'other', 'shepherd', 0)])
        result = api._attention_module().project(
            [{'id': 'ask', 'reason': 'you', 'attention': {
                'id': 'ask', 'status': 'blocked', 'human_request': hr}, 'lane': 'work'}],
            evidence(db))
    row, = result['rows']
    assert [link['chat_session'] for link in row['links']] == ['chat', 'other']


def test_missing_membership_never_invents_unlinked_rows(api):
    with closing(sqlite3.connect(':memory:')) as db:
        row = {'id': 'ask', 'status': 'blocked', 'human_request': {
            'action': 'Choose', 'why_human': 'Only you', 'interaction': 'reply', 'scope': 'This card', 'evidence': 'Choice needed'}}
        result = api._attention_module().project(
            [{'id': 'ask', 'reason': 'you', 'attention': row, 'lane': 'work'}],
            evidence(db))
    assert not result['available'] and result['rows'] == []
