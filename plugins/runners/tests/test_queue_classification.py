import sqlite3
from plugins.runners import fleet

NOW = 1800000000000

def replica(path, rows, links=()):
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE tasks(id TEXT, assignee TEXT, status TEXT, tenant TEXT)')
        db.executemany('INSERT INTO tasks VALUES (?,?,?,?)', rows)
        db.execute('CREATE TABLE task_links(parent_id TEXT, child_id TEXT)')
        db.executemany('INSERT INTO task_links VALUES (?,?)', links)

def test_parked_held_and_stale_replica(tmp_path):
    replica(tmp_path/'a.db', [
        ('scheduled','default','scheduled','default'),
        ('child','default','ready','default'),
        ('parent','default','running','default'),
        ('paused','default','ready','pause'),
        ('paced','default','ready','default'),
        ('stale','default','ready','default'),
        ('waiting','default','ready','default')], [('parent','child')])
    replica(tmp_path/'b.db', [('stale','default','running','default')])
    out = fleet.classify_queue(tmp_path, lambda p: True, now_ms=NOW,
        paused_lanes={'pause'}, holds={('a','paced'):'llm_paced'})
    assert [r['task'] for r in out['waiting']] == ['waiting']
    assert {r['task'] for r in out['parked']} == {'scheduled','child'}
    assert {r['hold_reason'] for r in out['held']} == {'lane_paused','llm_paced'}
    reg = dict(me='hub', machines={'hub':dict(state='active', labels=[], last_seen=NOW, max_card_runs=4)})
    section = fleet.gateway_workers(reg, [], NOW, waiting=out['waiting'], parked=out['parked'], held=out['held'])
    assert section['waiting'] == 1
    assert section['parked'] == 2 and section['held'] == 2
