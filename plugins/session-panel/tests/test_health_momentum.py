from pathlib import Path
import importlib.util
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('sp_model_health_test', ROOT / 'model.py')
model = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = model
spec.loader.exec_module(model)

NOW = 1800000000


def _bundle(tasks, *, done=None, cards=None):
    return {
        'session': 'local-health-test',
        'gateway': 'local',
        'profile': 'default',
        'computed_at': NOW,
        'tasks': tasks,
        'done': done or [],
        'cards': cards or {},
    }


def test_looping_and_recent_events_from_failures():
    cid = 't_loop1'
    b = _bundle(
        [{
            'id': cid,
            'title': 'bb-sim 3/4 live mode',
            'status': 'scheduled',
            'failed_runs': 3,
            'wait': {
                'wait_state': 'external',
                'waiting_on': 'PR #1304',
                'waiting_since': NOW - 7200,
                'external': {'kind': 'ci', 'status': 'running', 'url': 'https://github.com/org/repo/pull/1304'},
            },
        }],
        done=[{'id': 't_done1', 'title': 'Bootstrap', 'status': 'done', 'completed_at': NOW - 900}],
        cards={
            cid: {
                'board': 'default',
                'detail': {
                    'task': {'id': cid, 'status': 'scheduled'},
                    'events': [
                        {'kind': 'heartbeat', 'created_at': NOW - 10, 'payload': {}},
                        {'kind': 'run_failed', 'created_at': NOW - 1200, 'payload': {'error': 'exit 1: test_guard'}},
                        {'kind': 'claimed', 'created_at': NOW - 600, 'payload': {}},
                        {'kind': 'run_failed', 'created_at': NOW - 300, 'payload': {'error': 'exit 1: test_guard again'}},
                        {'kind': 'scheduled', 'created_at': NOW - 100, 'payload': {'reason': 'waiting on PR #1304'}},
                    ],
                },
            }
        },
    )
    m = model.reduce_panel(b, now=NOW, wire=True)
    row = m['sections']['waiting'][0]
    # PanelModel v1 wire shape stays untouched (sidecar health lives in panel_health)
    assert 'health' not in row
    assert 'momentum' not in m['header']
    ph = model.panel_health(b, m)
    h = ph['rows'][row['key']]
    assert h['state'] == 'looping'
    assert '3 failed' in h['label']
    assert h['failed_runs'] == 3
    assert len(h['attempts']) >= 3
    assert 'fail' in h['attempts']
    assert len(h['recent_events']) == 3
    # Newest first, heartbeat skipped
    assert h['recent_events'][0]['at'] == NOW - 100
    assert all('heartbeat' not in e['summary'].lower() for e in h['recent_events'])
    mom = ph['momentum']
    assert mom['done'] == 1
    assert mom['open'] == 1
    assert mom['total'] == 2
    assert mom['looping'] == 1
    assert mom['last_progress_at'] == NOW - 900


def test_ci_cycles_trigger_looping():
    cid = 't_cycle1'
    b = _bundle(
        [{
            'id': cid,
            'title': 'CI ping-pong card',
            'status': 'scheduled',
            'wait': {
                'wait_state': 'external',
                'waiting_on': 'CI',
                'waiting_since': NOW - 600,
                'external': {'kind': 'ci', 'status': 'running', 'url': 'https://github.com/org/repo/actions/runs/1'},
            },
        }],
        cards={
            cid: {
                'board': 'default',
                'detail': {
                    'task': {'id': cid, 'status': 'scheduled'},
                    'events': [
                        {'kind': 'scheduled', 'created_at': NOW - 3600, 'payload': {}},
                        {'kind': 'scheduled', 'created_at': NOW - 2400, 'payload': {}},
                        {'kind': 'scheduled', 'created_at': NOW - 1200, 'payload': {}},
                    ],
                },
            }
        },
    )
    m = model.reduce_panel(b, now=NOW, wire=True)
    row = m['sections']['waiting'][0]
    h = model.panel_health(b, m)['rows'][row['key']]
    assert h['state'] == 'looping'
    assert h['ci_cycles'] == 3
    assert '3 cycles' in h['label']


def test_probe_unknown_and_revision_stability():
    cid = 't_unk1'
    b = _bundle([{
        'id': cid,
        'title': 'Drive bb-sim live-mode card',
        'status': 'scheduled',
        'wait': {
            'wait_state': 'external',
            'waiting_on': 'CI run #47016461084',
            'waiting_since': NOW - 120,
            'external': {'kind': 'ci', 'job': 'unknown', 'url': 'https://github.com/org/repo/actions/runs/47016461084'},
        },
    }])
    m1 = model.reduce_panel(b, now=NOW, wire=True)
    m2 = model.reduce_panel(b, now=NOW + 15, wire=True)
    row = m1['sections']['waiting'][0]
    ph = model.panel_health(b, m1)
    # An unread external job state is a live structural wait, not a stall.
    assert ph['rows'][row['key']]['state'] == 'ok'
    assert ph['rows'][row['key']]['label'] is None
    assert ph['momentum']['stalled'] == 0
    assert m1['revision'] == m2['revision']


def test_wait_summary_picks_shortest_non_deferred_root_and_formats_context():
    b = _bundle([
        {
            'id': 't_pr',
            'title': 'Land PR #755 retention',
            'status': 'scheduled',
            'wait': {
                'wait_state': 'external',
                'waiting_on': 'PR #755',
                'waiting_since': NOW - 180,
                'expected_s': 1200,  # ~17m left
                'external': {'kind': 'ci', 'job': 'running', 'url': 'https://github.com/org/repo/pull/755'},
            },
        },
        {
            'id': 't_backstop',
            'title': 'Backstop reassess Dec 5',
            'status': 'scheduled',
            'wait': {
                'wait_state': 'clock',
                'waiting_on': 'timer',
                'waiting_since': NOW - 60,
                'until': NOW + 72 * 3600,  # >48h deferred
            },
        },
        {
            'id': 't_deploy',
            'title': 'Deploy retention to hub',
            'status': 'scheduled',
            'wait': {
                'wait_state': 'external',
                'waiting_on': 'deploy hub',
                'waiting_since': NOW - 60,
                'expected_s': 300,  # ~4m left — shortest!
                'external': {'kind': 'deploy', 'job': 'running'},
            },
        },
    ])
    m = model.reduce_panel(b, now=NOW, wire=True)
    ws = model.panel_health(b, m)['wait_summary']
    assert ws is not None
    assert ws['kind'] == 'DEPLOY'
    assert 'deploy' in ws['label'].lower()
    assert ws['eta_at'] == NOW - 60 + 300
    assert ws['eta_exact'] is False
    assert ws['more_count'] == 2


def test_wait_summary_ready_worker_queue_and_pr_url():
    b = _bundle([{
        'id': 't_r1',
        'title': 'Deploy 3-day retention + fleet verification',
        'status': 'todo',
        'ready_since': NOW - 360,
    }])
    m = model.reduce_panel(b, now=NOW, wire=True)
    ws = model.panel_health(b, m)['wait_summary']
    assert ws is not None
    assert ws['kind'] == 'READY'
    assert 'free worker' in ws['label']
    assert ws['waiting_since'] == NOW - 360
    assert ws['eta_at'] is None


def test_wait_summary_real_timer_deferred_last_known_leaf_and_root_collapse():
    # 1) Real >48h TIMER (from ref_now) is excluded in favor of an active READY card (even with eta_at=None)
    sections = {s: [] for s in model.SECTIONS}
    sections['waiting'] = [
        {
            'key': 'k_far_timer',
            'title': 'Backstop reassess Dec 5',
            'waiting_since': None,
            'blocker': {'kind': 'TIMER', 'target': {'label': 'timer'}, 'status': {'word': 'left', 'since': NOW + 72 * 3600}, 'last_known': False},
        },
        # Child whose parent is in sections['ready'] must be excluded from roots
        {
            'key': 'k_child',
            'parent': 'k_ready',
            'title': 'Downstream child',
            'waiting_since': NOW - 60,
            'blocker': {'kind': 'CARD', 'target': {'label': 'Deploy'}, 'status': {'word': 'todo'}, 'last_known': False},
        },
    ]
    sections['ready'] = [{'key': 'k_ready', 'title': 'Deploy 3-day retention'}]
    ws = model.session_wait_summary(sections, {'k_ready': {'ready_since': NOW - 300}}, ref_now=NOW)
    assert ws['kind'] == 'READY'
    assert 'Deploy 3-day retention' in ws['label']
    assert ws['more_count'] == 1  # only k_far_timer; k_child was collapsed

    # 2) A timer parked >48h ago that is now 10m from firing is NOT deferred (eta_exact=True)
    sections2 = {s: [] for s in model.SECTIONS}
    sections2['waiting'] = [{
        'key': 'k_due_soon',
        'title': 'Retention soak check',
        'waiting_since': NOW - 72 * 3600,
        'blocker': {'kind': 'TIMER', 'target': {'label': 'timer'}, 'status': {'word': 'left', 'since': NOW + 600}, 'last_known': False},
    }]
    ws2 = model.session_wait_summary(sections2, {}, ref_now=NOW)
    assert ws2['kind'] == 'TIMER'
    assert ws2['eta_at'] == NOW + 600
    assert ws2['eta_exact'] is True

    # 3) last_known=True never resurrects withdrawn ETA from raw src_wait, and CARD->then unwraps leaf
    sections3 = {s: [] for s in model.SECTIONS}
    sections3['waiting'] = [{
        'key': 'k_stale',
        'title': 'Stale CI wait',
        'waiting_since': NOW - 120,
        'blocker': {
            'kind': 'CARD',
            'target': {'label': 'Upstream card'},
            'status': {'word': 'scheduled'},
            'then': {'kind': 'PR', 'label': 'PR #755', 'status': {'word': 'running'}},
            'last_known': True,
        },
    }]
    ws3 = model.session_wait_summary(sections3, {'k_stale': {'wait': {'waited_since': NOW - 120, 'expected_s': 600}}}, ref_now=NOW)
    assert ws3['kind'] == 'PR'
    assert ws3['label'] == 'PR #755'
    assert ws3['eta_at'] is None


def test_cross_session_dependency_progress_updates_momentum_last_progress_at():
    b = _bundle(
        [{
            'id': 't_child_wait',
            'title': 'Roll pinned daemon',
            'status': 'blocked',
            'block_kind': 'dependency',
            'unmet_dependencies': 1,
            'blocked_at': NOW - 12600,
        }],
        done=[{'id': 't_done_old', 'title': 'Older step', 'status': 'done', 'completed_at': NOW - 10800}],
        cards={
            't_child_wait': {
                'board': 'default',
                'detail': {
                    'source': 'aurora',
                    'task': {'id': 't_child_wait', 'status': 'blocked', 'block_kind': 'dependency'},
                    'links': {'parents': ['t_dep_run'], 'children': []},
                    'events': [],
                },
            },
            't_dep_run': {
                'board': 'default',
                'detail': {
                    'source': 'aurora',
                    'task': {
                        'id': 't_dep_run',
                        'title': 'worker-scaler: breaker open',
                        'status': 'running',
                        'current_run_started_at': NOW - 90,
                        'activity_at': NOW - 30,
                    },
                    'links': {'parents': [], 'children': ['t_child_wait']},
                    'runs': [{'id': 'r1', 'started_at': NOW - 600, 'ended_at': NOW - 400}],
                    'events': [],
                },
            },
        },
    )
    m = model.reduce_panel(b, now=NOW, wire=True)
    ph = model.panel_health(b, m)
    assert ph['momentum']['last_progress_at'] == NOW - 30

    # When upstream dependency escalates to human (red=True), blocked_at becomes the latest progress
    b['cards']['t_dep_run']['detail']['task'] = {
        'id': 't_dep_run',
        'title': 'worker-scaler: breaker open',
        'status': 'blocked',
        'block_kind': 'human',
        'red': True,
        'blocked_at': NOW - 15,
    }
    m2 = model.reduce_panel(b, now=NOW, wire=True)
    ph2 = model.panel_health(b, m2)
    assert ph2['momentum']['last_progress_at'] == NOW - 15


def test_cross_session_dependency_iso_timestamps_and_coordinate_isolation():
    from datetime import datetime, timezone
    iso_run = datetime.fromtimestamp(NOW - 20, tz=timezone.utc).isoformat()
    iso_old_done = datetime.fromtimestamp(NOW - 500, tz=timezone.utc).isoformat()
    b = _bundle(
        [{
            'id': 't_child_iso',
            'title': 'Waiting on ISO dep',
            'status': 'blocked',
            'block_kind': 'dependency',
            'blocked_at': NOW - 7200,
        }],
        done=[{'id': 't_done_old', 'title': 'Old', 'status': 'done', 'completed_at': NOW - 3600}],
        cards={
            't_child_iso': {
                'board': 'default',
                'detail': {
                    'source': 'aurora',
                    'task': {'id': 't_child_iso', 'status': 'blocked', 'block_kind': 'dependency'},
                    'links': {'parents': ['t_dep_iso'], 'children': []},
                    'events': [],
                },
            },
            't_dep_iso': {
                'board': 'default',
                'detail': {
                    'source': 'aurora',
                    'task': {
                        'id': 't_dep_iso',
                        'title': 'Upstream ISO task',
                        'status': 'running',
                        'activity_at': 'not-a-timestamp',
                        'current_run_started_at': iso_run,
                    },
                    'links': {'parents': [], 'children': ['t_child_iso']},
                    'runs': [{'id': 'r_iso', 'ended_at': iso_old_done}],
                    'events': [],
                },
            },
        },
    )
    m = model.reduce_panel(b, now=NOW, wire=True)
    ph = model.panel_health(b, m)
    assert ph['momentum']['last_progress_at'] == NOW - 20

    # Foreign board record on same gateway must not leak timestamps into momentum
    b['cards']['t_dep_iso']['board'] = 'other-board'
    b['cards']['t_dep_iso']['detail']['task']['board'] = 'other-board'
    b['cards']['t_child_iso']['detail']['link_tasks'] = [
        {'id': 't_dep_iso', 'title': 'Listed dep', 'status': 'running', 'board': 'default', 'profile': 'default'},
    ]
    m_foreign = model.reduce_panel(b, now=NOW, wire=True)
    ph_foreign = model.panel_health(b, m_foreign)
    assert ph_foreign['momentum']['last_progress_at'] == NOW - 3600


def test_unified_epoch_and_numeric_parsing_rejects_bool_nan_inf_and_parses_iso():
    from datetime import datetime, timezone

    assert model.number(True) == 0
    assert model.number(False) == 0
    assert model.number(float('inf')) == 0
    assert model.number(float('nan')) == 0
    assert model.number('nan') == 0
    assert model.number('inf') == 0
    assert model.number('42.5') == 42.5

    for bad in (True, False, None, '', '   ', -5, 0, float('nan'), float('inf'), 'nan', 'inf', 'not-a-ts'):
        assert model.parse_epoch(bad) is None
        assert model._epoch(bad) is None
        assert model.seconds(bad) == 0
        assert model._first_epoch(bad) == 0

    ms = int(NOW * 1000)
    assert model.parse_epoch(ms) == NOW
    assert model.seconds(ms) == NOW
    assert model._epoch(ms) == NOW
    assert model._first_epoch(None, ms) == NOW

    iso = datetime.fromtimestamp(NOW, timezone.utc).isoformat().replace('+00:00', 'Z')
    assert model.parse_epoch(iso) == NOW
    assert model.seconds(iso) == NOW
    assert model._epoch(iso) == NOW
    assert model.seconds(str(int(NOW))) == NOW
