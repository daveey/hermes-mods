import importlib.util
import json
from pathlib import Path
import socket
import sqlite3

import pytest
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


@pytest.fixture
def queue_context(tmp_path, monkeypatch):
    """Real core policy/readers, fictional replicas only; never contact CP."""
    ksc = pytest.importorskip('hermes_cli.kanban_sync_client')
    kdd = pytest.importorskip('hermes_cli.kanban_db_dispatch')
    kl = pytest.importorskip('hermes_cli.kanban_lanes')
    kg = pytest.importorskip('hermes_cli.kanban_governors')
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    monkeypatch.setattr(socket, 'create_connection', lambda *a, **kw: pytest.fail('network forbidden'))
    spec = importlib.util.spec_from_file_location(
        'queue_test_api', Path(__file__).parents[1] / 'dashboard/plugin_api.py')
    assert spec is not None and spec.loader is not None
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    shadow, live = tmp_path / 'shadow', tmp_path / 'live'
    shadow.mkdir()
    live.mkdir()
    replica(shadow / 'b.db', [('c1', 'example', 'ready', 'x')])
    monkeypatch.setattr(ksc, 'board_paths', lambda: [('b', live / 'b.db')])
    monkeypatch.setattr(kdd, '_profile_exists_fn', lambda: lambda p: True)
    monkeypatch.setattr(kl, 'policy', lambda: None)
    # Freeze core's clock too, so expiry boundary tests are deterministic.
    monkeypatch.setattr(kg.time, 'time', lambda: NOW / 1000)
    return api, kl, kg, shadow, live


@pytest.mark.parametrize('age,status,bound,expected', [
    (10800, 'ready', None, False),
    (0, 'review', None, False),
    (0, None, None, False),
    (0, 'ready', None, True),
    (180, 'ready', None, True),
    (181, 'ready', None, False),
    (240, 'ready', 420, True),
    (601, 'ready', 9000, False),
    (1, 'ready', 'invalid', False),
    (-1, 'ready', None, False),
])
def test_governor_snapshot_freshness_and_status(queue_context, age, status, bound, expected):
    api, kl, kg, shadow, live = queue_context
    doc = dict(version=kg.VERSION, board='b', tick_at=NOW / 1000 - age,
               cards={'c1': dict(governor='llm_pool', status=status)})
    if bound is not None:
        doc['freshness_bound_s'] = bound
    Path(str(live / 'b.db') + kg.SUFFIX).write_text(json.dumps(doc))
    out = api._classify_queue(fleet, shadow, {'b'}, now_ms=NOW, leases=[])
    assert bool(out['held']) is expected
    assert bool(out['waiting']) is (not expected)
    if expected:
        assert out['held'][0]['hold_reason'] == 'llm_paced'


@pytest.mark.parametrize('shadow_mode,tenant,marked,key,expected', [
    (True, 'x', None, None, False),
    (False, 'x', None, None, True),
    (False, 'unknown', None, None, True),
    (False, None, None, None, True),
    (False, 'open', None, None, False),
    (False, 'x', 'urgent', None, False),
    (False, 'x', 'capacity', None, False),
    (False, 'x', 'ordinary', None, True),
    (False, 'x', None, 'worker-claim-watch:test', False),
    (False, 'x', None, 'pickup-stall:test', False),
    (False, 'x', None, 'mods-suite-red:test', False),
    (False, 'x', None, 'not-an-alarm', True),
])
def test_lane_pause_matches_core(queue_context, monkeypatch, shadow_mode, tenant, marked, key, expected):
    api, kl, kg, shadow, live = queue_context
    pol = kl.Policy(lanes={'x': kl.Lane('x', paused=True),
                          'default': kl.Lane('default', paused=True),
                          'open': kl.Lane('open')},
                    default='default', priority_cap=None, shadow=shadow_mode)
    monkeypatch.setattr(kl, 'policy', lambda: pol)
    monkeypatch.setattr(kl, 'safe_policy', lambda: pol)
    with sqlite3.connect(shadow / 'b.db') as db:
        db.execute('ALTER TABLE tasks ADD COLUMN admission_class TEXT')
        db.execute('ALTER TABLE tasks ADD COLUMN idempotency_key TEXT')
        db.execute('UPDATE tasks SET tenant=?, admission_class=?, idempotency_key=?', (tenant, marked, key))
        db.row_factory = sqlite3.Row
        rows = db.execute('SELECT * FROM tasks').fetchall()
        assert (not kl.drop_paused(db, rows)) is expected
    out = api._classify_queue(fleet, shadow, {'b'}, now_ms=NOW, leases=[])
    assert bool(out['held']) is expected
    assert bool(out['waiting']) is (not expected)
    if expected:
        assert out['held'][0]['hold_reason'] == 'lane_paused'
        assert out['held'][0]['lane'] == pol.lane_of(tenant)


def test_governor_status_matches_authoritative_not_replica(tmp_path):
    replica(tmp_path / 'b.db', [('c1', 'example', 'scheduled', 'default')])
    out = fleet.classify_queue(tmp_path, lambda p: True, now_ms=NOW,
        board_statuses={('b', 'c1'): {'status': 'ready'}},
        holds={('b', 'c1'): {'status': 'scheduled', 'governor': 'llm_pool'}})
    assert not out['held'] and not out['parked']
    assert [row['task'] for row in out['waiting']] == ['c1']
