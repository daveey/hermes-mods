"""Workers panel demand is a Board observation, never the mutable origin's ready list."""
import importlib.util
import json
import sqlite3
from pathlib import Path

spec = importlib.util.spec_from_file_location('queue_fleet', Path(__file__).parents[1] / 'fleet.py')
assert spec is not None and spec.loader is not None
fleet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fleet)
NOW = 1_800_000_000_000


def replica(path):
    db = sqlite3.connect(path)
    db.executescript('''
      CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, assignee TEXT, status TEXT,
        lease_holder TEXT, lease_expires INTEGER, runs_on TEXT, created_on TEXT,
        workspace_kind TEXT);
      CREATE TABLE task_links (parent_id TEXT, child_id TEXT);
      CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER);
    ''')
    for tid, status in [('ready', 'ready'), ('running', 'running'), ('done', 'done'),
                        ('parked', 'scheduled'), ('paced', 'ready'), ('refused', 'ready'),
                        ('dependent', 'ready'), ('expired', 'ready'), ('cleared', 'ready'), ('leased', 'ready')]:
        db.execute('INSERT INTO tasks VALUES (?,?,?, ?,NULL,NULL, ?,?,?)',
                   (tid, tid, 'default', status, '["pool:worker"]', 'hub', 'scratch'))
    db.execute("UPDATE tasks SET lease_holder='worker',lease_expires=? WHERE id='leased'", (NOW + 60_000,))
    db.execute("INSERT INTO task_links VALUES ('running','dependent')")
    for tid, kind, payload, at in [
        ('parked', 'scheduled', dict(awaiting=dict(kind='ci', ref='CI run 123')), NOW // 1000 - 10),
        ('paced', 'dispatch_skipped', dict(reason='llm_paced', detail='provider paced'), NOW // 1000 - 10),
        ('refused', 'respawn_guarded', dict(reason='refusal_exhausted'), NOW // 1000 - 10),
        ('expired', 'dispatch_skipped', dict(reason='llm_paced', until=NOW // 1000 - 1), NOW // 1000 - 10),
        ('cleared', 'dispatch_skipped', dict(reason='llm_paced'), NOW // 1000 - 10),
        ('cleared', 'hold_released', {}, NOW // 1000 - 5),
    ]:
        db.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)', (tid, kind, json.dumps(payload), at))
    db.commit()
    db.close()


def test_board_queue_not_local_ready_and_separates_waits(tmp_path):
    shadow = tmp_path / 'replicas'
    shadow.mkdir()
    replica(shadow / 'default.db')
    # Origin says all three are ready; the panel must not read that file.
    local = sqlite3.connect(tmp_path / 'kanban.db')
    local.execute('CREATE TABLE tasks (id TEXT, status TEXT)')
    local.executemany('INSERT INTO tasks VALUES (?,?)', [(t, 'ready') for t in ('ready', 'running', 'done')])
    local.commit()
    local.close()
    cards = fleet.waiting_cards(shadow, lambda p: True, now_ms=NOW)
    registry = dict(me='hub', machines={
        'hub': dict(state='active', last_seen=NOW, labels=['machine:hub']),
        'worker': dict(state='active', last_seen=NOW, labels=['pool:worker'])})
    def eligible(card, name, machines):
        return None if name == 'worker' else 'labels_mismatch'
    view = fleet.gateway_workers(registry, fleet.live_leases(shadow, NOW), NOW, waiting=cards, eligible=eligible)
    assert view['waiting'] == 3  # ready + expired timed hold + cleared hold
    assert {c['task'] for c in cards if c['queue_state'] == 'waiting'} == {'ready', 'expired', 'cleared'}
    worker = next(m for m in view['machines'] if m['name'] == 'worker')
    assert worker['waiting'] == 3 and worker['parked'] == 1 and worker['held'] == 3
    reasons = {c['task']: c['reason'] for c in worker['queue_details']}
    assert reasons['paced'].startswith('llm_paced')
    assert reasons['refused'] == 'refusal_exhausted'
    assert reasons['dependent'] == 'parents_incomplete'
    assert reasons['parked'] == 'CI run 123'
    hub = next(m for m in view['machines'] if m['name'] == 'hub')
    assert hub['waiting'] == 0 and hub['pool_worker'] == 3
    assert not any(c['task'] in {'running', 'done', 'leased'} for c in cards)


def test_missing_parent_is_not_ready_demand(tmp_path):
    replica(tmp_path / 'default.db')
    db = sqlite3.connect(tmp_path / 'default.db')
    db.execute("INSERT INTO task_links VALUES ('missing','ready')")
    db.commit()
    db.close()
    cards = fleet.waiting_cards(tmp_path, lambda p: True, now_ms=NOW)
    assert next(c for c in cards if c['task'] == 'ready')['queue_state'] == 'held'


def test_placement_skip_does_not_erase_worker_hold(tmp_path):
    replica(tmp_path / 'default.db')
    db = sqlite3.connect(tmp_path / 'default.db')
    db.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
               ('paced', 'dispatch_skipped', json.dumps(dict(reason='skipped_ineligible', detail='labels_mismatch')), NOW // 1000))
    db.commit()
    db.close()
    cards = fleet.waiting_cards(tmp_path, lambda p: True, now_ms=NOW)
    paced = next(c for c in cards if c['task'] == 'paced')
    assert paced['queue_state'] == 'held' and paced['reason'].startswith('llm_paced')


def test_expired_pacing_does_not_release_independent_guard(tmp_path):
    replica(tmp_path / 'default.db')
    db = sqlite3.connect(tmp_path / 'default.db')
    db.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
               ('refused', 'dispatch_skipped', json.dumps(dict(reason='llm_paced', until=NOW // 1000 - 1)), NOW // 1000))
    db.commit()
    db.close()
    cards = fleet.waiting_cards(tmp_path, lambda p: True, now_ms=NOW)
    assert next(c for c in cards if c['task'] == 'refused')['reason'] == 'refusal_exhausted'


def test_real_release_events_do_not_resurrect_old_guard(tmp_path):
    replica(tmp_path / 'default.db')
    for kind in ('promoted_manual', 'continuation_woken', 'model_override_set'):
        db = sqlite3.connect(tmp_path / 'default.db')
        db.execute('DELETE FROM task_events WHERE task_id=?', ('refused',))
        db.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
                   ('refused', 'respawn_guarded', '{"reason":"refusal_exhausted"}', NOW // 1000 - 1))
        db.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
                   ('refused', kind, '{}', NOW // 1000))
        db.commit()
        db.close()
        cards = fleet.waiting_cards(tmp_path, lambda p: True, now_ms=NOW)
        assert next(c for c in cards if c['task'] == 'refused')['queue_state'] == 'waiting', kind


def test_freshness_and_complete_board_set_are_required(tmp_path):
    path = tmp_path / 'default.db'
    replica(path)
    collect = lambda: fleet.waiting_cards(tmp_path, lambda p: True, boards={'default'}, now_ms=NOW, require_fresh=True)
    assert collect() is None  # missing head observation, not zero
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE kanban_sync_state (pulled_at REAL)')
    db.execute('INSERT INTO kanban_sync_state VALUES (?)', (NOW / 1000,))
    db.commit()
    assert collect() is not None
    assert fleet.waiting_cards(tmp_path, lambda p: True, boards={'default', 'missing'}, now_ms=NOW, require_fresh=True) is None
    db.execute('UPDATE kanban_sync_state SET pulled_at=?', (NOW / 1000 - fleet.REGISTRY_STALE_S - 1,))
    db.commit()
    assert collect() is None
    db.execute('UPDATE kanban_sync_state SET pulled_at=?', (NOW / 1000,))
    db.execute('DROP TABLE task_events')
    db.commit()
    assert collect() is None  # freshness alone cannot replace missing hold evidence
    db.close()
