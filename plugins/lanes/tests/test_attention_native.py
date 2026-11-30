"""Native/pre-echo attention regressions, including independent reviewer probes."""
import sqlite3
from contextlib import closing

import pytest
from test_governor_sidebar import board, api, clean, config, view, kb, kbc  # noqa: F401

HR = {'action': 'Reply A or B. Unblock = use the choice; archive = drop it.',
      'why_human': 'Only you can choose', 'interaction': 'reply',
      'scope': 'Fixture choice', 'evidence': 'Two supported alternatives'}


def _ask(conn, owner=None, sync=True):
    if sync:
        from hermes_cli.kanban_db_sync import apply_sync_schema_steps
        apply_sync_schema_steps(conn)
    tid = kb.create_task(conn, title='Choose route', assignee='default', tenant='babybear')
    if owner:
        conn.execute('UPDATE tasks SET created_on=? WHERE id=?', (owner, tid))
    assert kb.block_task(conn, tid, kind='needs_input', reason='Choose route', human_request=HR,
                         expected_run_id=kb.get_task(conn, tid).current_run_id)
    return tid


def test_p1_native_ask_never_stamped_by_service(board, api):
    """A locally created card: created_on is a SERVER column, NULL until the Board echoes it
    (and forever on an install with no Board). This is the pre-PR test body, unedited."""
    config(board)
    kb.create_board('bb')
    with kbc.connect(board='bb') as conn:
        tid = _ask(conn)
        assert conn.execute('SELECT created_on FROM tasks WHERE id=?', (tid,)).fetchone()[0] is None
    body = view(api)
    assert body['attention']['available'], body['attention']
    row, = body['attention']['rows']
    assert row['id'] == tid and row['target']['board'] == 'bb'


def test_p2_one_unstamped_card_hides_other_boards_asks(board, api):
    config(board)
    kb.create_board('bb')
    with kbc.connect(board='bb') as conn:
        stamped = _ask(conn, owner='hub')
    with kbc.connect() as conn:
        fresh = _ask(conn)
    body = view(api)
    assert body['attention']['available'], body['attention']
    assert {r['id'] for r in body['attention']['rows']} == {stamped, fresh}


@pytest.mark.parametrize('local_gateway', [None, 'local-owner'])
def test_p3_sources_pending_local_card_before_echo(api, local_gateway):
    """Primary board, real Sources: a pending local row wins selection and has no created_on yet."""
    sources = pytest.importorskip('hermes_cli.kanban_lanes_sources')
    with closing(sqlite3.connect(':memory:')) as local, closing(sqlite3.connect(':memory:')) as fleet:
        for db in (local, fleet):
            db.row_factory = sqlite3.Row
            db.executescript('''
                CREATE TABLE tasks(id,status,sync_version,created_at,created_on);
                CREATE TABLE kanban_sync_outbox(table_name,row_uid,fields,state);
                CREATE TABLE kanban_sync_tombstones(table_name,row_uid);
                CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,released);
            ''')
        local.execute("INSERT INTO tasks VALUES ('fresh','blocked',NULL,100,NULL)")
        local.execute("INSERT INTO kanban_sync_outbox VALUES ('tasks','fresh','{}','pending')")
        # Pending local wins even against a newer, foreign-owned replica twin.
        fleet.execute("INSERT INTO tasks VALUES ('fresh','blocked',99,100,'foreign-owner')")
        fleet.execute("INSERT INTO tasks VALUES ('old','blocked',3,90,'hub')")
        if local_gateway:
            local.execute('CREATE TABLE kanban_sync_state(gateway_id,board_id)')
            local.execute("INSERT INTO kanban_sync_state VALUES (?,'default')", (local_gateway,))
        selected = sources.Sources(local, fleet)
        cards = [{'id': tid, 'reason': 'you', 'lane': 'work', 'attention': {
            'id': tid, 'status': 'blocked', 'human_request': HR}} for tid in ('old', 'fresh')]
        result = api._attention_module().project(cards, selected, board='default')
    assert result['available'], result
    assert [r['id'] for r in result['rows']] == ['old', 'fresh']
    assert [r['target']['gateway'] for r in result['rows']] == ['hub', local_gateway]
    assert all(r['target']['profile'] == 'default' for r in result['rows'])


def test_p4_real_task_row_has_no_gateway_profile_ownership_columns(board):
    with kbc.connect() as conn:
        from hermes_cli.kanban_db_sync import apply_sync_schema_steps
        apply_sync_schema_steps(conn)
        cols = {r[1] for r in conn.execute('PRAGMA table_info(tasks)')}
    assert 'created_on' in cols
    assert not cols & {'gateway', 'profile', 'ownership_state'}, cols & {'gateway', 'profile', 'ownership_state'}


def test_native_owner_uses_persisted_board_identity_not_chat(board, api):
    config(board)
    with kbc.connect() as conn:
        tid = _ask(conn)
        conn.execute("INSERT INTO kanban_sync_state(board_id,gateway_id,hlc_last,mode) "
                     "VALUES ('fixture-board','native-owner','','primary')")
        conn.execute('INSERT INTO task_chat_links(task_id,chat_gateway,chat_profile,chat_session,kind,released,created_at) '
                     'VALUES (?,?,?,?,?,0,100)', (tid, 'foreign-owner', 'foreign-profile', 'chat', 'created'))
    result = view(api)['attention']
    assert result['available'], result
    row, = result['rows']
    assert row['target'] == {'id': tid, 'gateway': 'native-owner', 'profile': 'default', 'board': 'default'}
    assert any(link['chat_gateway'] == 'foreign-owner' and link['chat_profile'] == 'foreign-profile'
               for link in row['links'])


def test_replica_only_evidence_cannot_borrow_local_identity(api):
    sources = pytest.importorskip('hermes_cli.kanban_lanes_sources')
    with closing(sqlite3.connect(':memory:')) as local, closing(sqlite3.connect(':memory:')) as fleet:
        fleet.row_factory = sqlite3.Row
        fleet.executescript('CREATE TABLE tasks(id,created_on); INSERT INTO tasks VALUES (\'ask\',NULL);')
        fleet.execute('CREATE TABLE task_chat_links(task_id,chat_gateway,chat_profile,chat_session,released)')
        fleet.execute('CREATE TABLE kanban_sync_state(gateway_id)')
        fleet.execute("INSERT INTO kanban_sync_state VALUES ('replica-reader-not-owner')")
        selected = sources.Evidence(fleet, rows=[])
        result = api._attention_module().project([{'id': 'ask', 'reason': 'you', 'lane': 'work',
            'attention': {'id': 'ask', 'status': 'blocked', 'human_request': HR}}],
            selected, board='default', local_connection=local)
    assert result == {'available': False, 'rows': [], 'reason': 'Attention source owner is unavailable'}


def _replica(conn, path):
    """Full-schema separate replica; its sync identity belongs to the reader."""
    conn.commit()
    out = sqlite3.connect(path)
    conn.backup(out)
    out.row_factory = sqlite3.Row
    out.execute('DELETE FROM kanban_sync_state')
    out.execute("INSERT INTO kanban_sync_state(board_id,gateway_id,hlc_last,mode) "
                "VALUES ('default','replica-reader-not-owner','','shadow')")
    out.commit()
    return out


@pytest.mark.parametrize('owner', [None, 'hub'])
def test_real_replica_entry_does_not_borrow_reader(board, api, tmp_path, monkeypatch, owner):
    from hermes_cli import kanban_lanes_cli
    config(board)
    with kbc.connect() as conn:
        tid = _ask(conn)
        fleet = _replica(conn, tmp_path / 'replica.db')
    fleet.execute('UPDATE tasks SET created_on=? WHERE id=?', (owner, tid))
    fleet.commit()
    fleet.close()

    def opened(_conn, local):
        db = sqlite3.connect(tmp_path / 'replica.db')
        db.row_factory = sqlite3.Row
        return db
    monkeypatch.setattr(kanban_lanes_cli, '_fleet', opened)
    result = view(api)['attention']
    if owner:
        assert result['available'], result
        assert [r['target']['gateway'] for r in result['rows']] == ['hub']
    else:
        assert result == {'available': False, 'rows': [], 'reason': 'Attention source owner is unavailable'}


@pytest.mark.parametrize('stamped', [False, True])
def test_unenrolled_native_ask_keeps_serving_local_target(board, api, stamped):
    config(board)
    with kbc.connect() as conn:
        tid = _ask(conn, owner='real-source' if stamped else None)
        # install_or_remove seeds a local: board marker, then ensure_identity
        # replaces BOTH board and gateway after enrolment; never route to its seed.
        conn.execute("INSERT INTO kanban_sync_state(board_id,gateway_id,hlc_last,mode) "
                     "VALUES ('local:fixture','gw_placeholder','','shadow')")
    result = view(api)['attention']
    assert result['available'], result
    row, = result['rows']
    assert row['id'] == tid
    assert row['target']['gateway'] == ('real-source' if stamped else None)


def test_real_primary_entry_keeps_selected_source_owners(board, api, tmp_path, monkeypatch):
    from hermes_cli import kanban_lanes_cli, kanban_db_sync as sync
    config(board)
    with kbc.connect() as conn:
        remote, native = _ask(conn), _ask(conn)
        conn.execute("INSERT INTO kanban_sync_state(board_id,gateway_id,hlc_last,mode) "
                     "VALUES ('default','native-owner','','primary')")
        fleet = _replica(conn, tmp_path / 'replica.db')
        monkeypatch.setattr(sync, '_SYNCED_PATHS', {sync._db_key(conn)})
        assert sync.board_mode(conn) == 'primary'
    fleet.execute('DELETE FROM tasks WHERE id=?', (native,))
    fleet.execute("UPDATE tasks SET created_on='hub',sync_version=9 WHERE id=?", (remote,))
    fleet.commit()
    fleet.close()

    def opened(_conn, local):
        db = sqlite3.connect(tmp_path / 'replica.db')
        db.row_factory = sqlite3.Row
        return db
    monkeypatch.setattr(kanban_lanes_cli, '_fleet', opened)
    result = view(api)['attention']
    assert result['available'], result
    assert {r['id']: r['target']['gateway'] for r in result['rows']} == {remote: 'hub', native: 'native-owner'}
    assert all(r['target']['profile'] == 'default' for r in result['rows'])
