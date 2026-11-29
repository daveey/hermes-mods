"""render_cards shows the live status of a forwarded card's placed copy (fake replica, no hub call)."""
import json
import sqlite3


def _db(tmp_path):
    db = tmp_path / "k.db"
    c = sqlite3.connect(db)
    c.executescript("""create table tasks(id text, title text, status text, assignee text, created_at int, completed_at int, session_id text);
        create table task_events(id integer primary key, task_id text, kind text, payload text);""")
    c.execute("insert into tasks values('t_origin','origin','archived','a',2,null,'chat')")
    c.execute("insert into tasks values('t_plain','plain','running','a',1,null,'chat')")
    for kind, p in [("placement_deferred", {"target": "macbook"}),
                    ("placement_forwarded", {"request_id": "r", "remote_task_id": "t_remote"}),
                    ("placement_archive_forwarded", {"gateway": "macbook", "remote_task_id": "t_remote", "status": "pending"})]:
        c.execute("insert into task_events(task_id, kind, payload) values('t_origin', ?, ?)", (kind, json.dumps(p)))
    c.commit(); c.close()
    return db


def test_archived_origin_keeps_custody_and_published_remote_copy(tmp_path, gate):
    from persisted_fixture import publish_boards
    from test_l1_remote_cards import row
    db = _db(tmp_path)
    remote = row(tid='t_remote', status='scheduled', gateway='macbook')
    publish_boards(gate, 'chat', [db], extra_rows=[remote])
    cards = gate.core.linked_cards('chat')
    def forbidden(gw):
        raise AssertionError('replica status fetch')
    out = gate.core.render_cards(cards, replica=forbidden)
    assert 'default/t_origin [archived]' in out
    assert '-> macbook:t_remote (placement custody;' in out
    assert remote['key'] + ' [scheduled]' in out
    assert 'default/t_plain [running]' in out


def test_missing_owner_publication_retains_placement_not_invented_replica_status(tmp_path, gate):
    from persisted_fixture import publish_boards
    db = _db(tmp_path)
    publish_boards(gate, 'chat', [db])
    out = gate.core.render_cards(gate.core.linked_cards('chat'), replica=lambda gw: (_ for _ in ()).throw(AssertionError()))
    assert '-> macbook:t_remote' in out and 'status only from its owner-qualified SessionState card' in out
    assert 't_remote [scheduled]' not in out
