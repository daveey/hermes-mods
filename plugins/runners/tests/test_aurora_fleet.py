"""Regression tests for Aurora CP gateway worker fleet projection."""
import importlib.util
from pathlib import Path

from plugins.runners import fleet as fleet_mod


def _load_plugin_api():
    path = Path(__file__).resolve().parents[1] / 'dashboard' / 'plugin_api.py'
    spec = importlib.util.spec_from_file_location('_test_runners_plugin_api', path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def capacity(workers):
    return dict(schema_version='fleet-capacity/v1', complete=True,
                snapshot_at='2026-12-08T09:21:00+00:00', snapshot_age_seconds=0,
                unmatched_ready_cards=1, unmatched_ready_by_reason={'lane_policy': 1},
                online_worker_slots=sum(w.get('max_slots', 0) for w in workers if w.get('status') == 'online'),
                total_busy_slots=9, total_schedulable_slots=4, total_free_schedulable_slots=1,
                workers=[dict(worker_id=w['worker_id'], status=w['status'], max_slots=w.get('max_slots', 0),
                              busy_slots=3 if w['worker_id'] == 'worker-a3' else 0,
                              free_schedulable_slots=0 if w.get('draining') else w.get('max_slots', 0),
                              waiting_ready_cards=7, schedulable_slots=0 if w.get('draining') else w.get('max_slots', 0),
                              trouble_reason='draining' if w.get('draining') else None) for w in workers])


def test_aurora_offline_workers_hidden_unless_holding_running_cards(monkeypatch):
    api = _load_plugin_api()
    real_cp = api._aurora_cp()
    now_ms = real_cp['parse_ts']('2026-12-08T09:21:00+00:00') * 1000
    workers = [dict(worker_id=name, status=status, max_slots=4,
                    last_seen_at='2026-12-08T08:00:00+00:00' if status == 'offline'
                    else '2026-12-08T09:20:55+00:00', metadata={})
               for name, status in [('worker-a1', 'online'), ('worker-a2', 'offline'),
                                    ('worker-a3', 'offline')]]
    running = [dict(id='t_example', title='Still running', lane='default',
                    status='running', lease_owner='worker-a3')]
    fake_cp = dict(real_cp)
    fake_cp['config'] = lambda *_a, **_kw: ('http://127.0.0.1:8780', 'tok')
    fake_cp['get'] = lambda _u, _t, path, **_kw: {'workers': workers} if path == '/v1/workers' else capacity(workers)
    fake_cp['list_cards'] = lambda *_a, status=None, **_kw: running if status == 'running' else []
    monkeypatch.setattr(api, '_aurora_cp', lambda: fake_cp)
    monkeypatch.setattr(api, '_local_cap', lambda: None)

    section = api._aurora_cp_gateway_section(fleet_mod, now_ms)
    by_name = {m['name']: m for m in section['machines']}
    assert set(by_name) == {'worker-a1', 'worker-a3'}
    assert by_name['worker-a1']['state'] == 'active'
    assert by_name['worker-a3']['state'] == 'lost'
    assert [r['task'] for r in by_name['worker-a3']['running']] == ['t_example']


def test_aurora_cp_gateway_section_reads_lease_owner_and_iso_metrics(monkeypatch):
    api = _load_plugin_api()
    real_cp = api._aurora_cp()

    now_iso = '2026-12-08T09:21:00+00:00'
    now_ms = real_cp['parse_ts'](now_iso) * 1000.0

    workers_payload = {
        'workers': [
            {
                'worker_id': 'worker-a1',
                'host_type': 'ec2-asg',
                'capabilities': ['linux', 'pool:worker'],
                'max_slots': 16,
                'active_slots': 2,
                'status': 'online',
                'draining': False,
                'drain_reason': None,
                'last_seen_at': '2026-12-08T09:20:55+00:00',
                'metadata': {
                    'metrics': {
                        'at': '2026-12-08T09:20:32.214007Z',
                        'cpus': 16,
                        'cpu_load1': 7.95,
                        'mem_used_pct': 19.9,
                        'disk_free_gb': 147.0,
                        'disk_total_gb': 289.6,
                    },
                },
            },
            {
                'worker_id': 'macbook',
                'host_type': 'mac',
                'capabilities': ['macos'],
                'max_slots': 1,
                'active_slots': 0,
                'status': 'online',
                'draining': True,
                'drain_reason': 'manual drain',
                'drain_owner': 'david',
                'drain_requested_at': '2026-12-08T09:00:00+00:00',
                'last_seen_at': '2026-12-08T09:20:40+00:00',
                'metadata': {},
            },
        ],
    }

    running_cards = [
        {
            'id': 't_unregistered',
            'title': 'Old lease after worker removal',
            'lane': 'default',
            'status': 'running',
            'lease_owner': 'unregistered-worker',
        },
        {
            'id': 't_aaa',
            'title': 'Fix fleet panel',
            'lane': 'hermes',
            'status': 'running',
            'lease_owner': 'worker-a1',
            'current_run_started_at': '2026-12-08T09:10:00+00:00',
            'started_at': '2026-12-08T08:00:00+00:00',
        },
        {
            'id': 't_bbb',
            'title': 'Coglet deadline work',
            'lane': 'coglet',
            'status': 'running',
            'lease_owner': 'worker-a1',
            'started_at': '2026-12-08T09:15:00+00:00',
        },
    ]

    fake_cp = dict(real_cp)
    fake_cp['config'] = lambda *_a, **_kw: ('http://127.0.0.1:8780', 'tok')
    fake_cp['get'] = lambda _url, _tok, path, **_kw: workers_payload if path == '/v1/workers' else capacity(workers_payload['workers'])
    def list_cards(_url, _tok, status=None, **_kw):
        assert status == 'running', 'ready placement belongs to CP'
        return running_cards
    fake_cp['list_cards'] = list_cards
    monkeypatch.setattr(api, '_aurora_cp', lambda: fake_cp)
    monkeypatch.setattr(api, '_local_cap', lambda: None)

    section = api._aurora_cp_gateway_section(fleet_mod, now_ms)
    assert section is not None
    assert section['state'] == 'ready'
    assert section.get('waiting') is None, 'canonical view has no global matched distinct-card count'
    assert section['unmatched_ready_by_reason'] == {'lane_policy': 1}
    assert all(m['waiting'] == 7 for m in section['machines'])

    by_name = {m['name']: m for m in section['machines']}
    assert set(by_name) == {'worker-a1', 'macbook'}
    w1 = by_name['worker-a1']
    assert w1['state'] == 'active'
    assert w1['slots'] == 16
    assert len(w1['running']) == 2
    assert w1['busy_slots'] == 0, 'card-list details must not become canonical occupancy'
    assert w1['free_schedulable_slots'] == 16
    assert section['total_busy_slots'] == 9
    assert section['total_free_schedulable_slots'] == 1
    assert {r['task'] for r in w1['running']} == {'t_aaa', 't_bbb'}
    assert {r['board'] for r in w1['running']} == {'hermes', 'coglet'}
    assert w1['load'] is not None
    assert w1['load']['stale'] is False
    assert w1['load']['cpu_load1'] == 7.95
    assert w1['load']['mem_used_pct'] == 19.9
    assert w1['load']['disk_free_gb'] == 147.0

    mbp = by_name['macbook']
    assert mbp['state'] == 'draining'
    assert mbp['hold_reason'] == 'manual drain'
    assert mbp['hold_owner'] == 'david'
    assert mbp['hold_at'] == real_cp['parse_ts']('2026-12-08T09:00:00+00:00') * 1000.0


def test_cp_fleet_timeline_does_not_invent_unregistered_machines(monkeypatch):
    api = _load_plugin_api()
    events = [dict(worker='new-worker', kind='launched', at=100, instance=None),
              dict(worker='registered', kind='launched', at=90, instance=None)]
    machines = [dict(name='registered', state='draining', slots=3, running=[],
                     hold_reason='worker-scaler: enrolling node')]
    section = dict(state='ready', machines=machines)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setattr(api, '_fleet', lambda: fleet_mod)
    monkeypatch.setattr(api, '_aurora_cp_gateway_section', lambda *_a: section)
    monkeypatch.setattr(fleet_mod, 'worker_events', lambda *_a: events)

    result = api._gateway_section()
    assert [m['name'] for m in result['machines']] == ['registered']
    assert result['machines'][0]['slots'] == 3
    assert result['machines'][0]['launched_at'] == 90
    assert result['events'] == events
    assert machines == [dict(name='registered', state='draining', slots=3, running=[],
                             hold_reason='worker-scaler: enrolling node')]
    # Legacy consumers still show booting machines before registration.
    legacy = fleet_mod.with_worker_events(section, 'unused', 200)
    assert {m['name'] for m in legacy['machines']} == {'registered', 'new-worker'}


def test_diagnostic_workers_hidden_as_probes_and_fetch_errors_logged(monkeypatch, caplog):
    api = _load_plugin_api()
    real_cp = api._aurora_cp()
    now_ms = real_cp['parse_ts']('2026-12-08T09:21:00+00:00') * 1000.0

    assert fleet_mod.is_probe('diagnostic-noop-release-91deaed9c9') is True

    fake_cp = dict(real_cp)
    fake_cp['config'] = lambda *_a, **_kw: ('http://127.0.0.1:8780', 'tok')
    payload = {
        'workers': [
            {
                'worker_id': 'diagnostic-noop-release-91deaed9c9',
                'host_type': 'ec2-asg',
                'max_slots': 1,
                'status': 'online',
                'draining': False,
                'last_seen_at': '2026-12-08T04:02:32+00:00',
                'metadata': {},
            },
            {
                'worker_id': 'worker-a1',
                'host_type': 'ec2-asg',
                'max_slots': 16,
                'status': 'online',
                'draining': False,
                'last_seen_at': '2026-12-08T09:20:55+00:00',
                'metadata': {},
            },
        ],
    }

    fake_cp['get'] = lambda _u, _t, path, **_kw: payload if path == '/v1/workers' else capacity(payload['workers'])

    def _boom(*_a, **_kw):
        raise RuntimeError('cp timeout')

    fake_cp['list_cards'] = lambda *_a, **_kw: []
    monkeypatch.setattr(api, '_aurora_cp', lambda: fake_cp)
    monkeypatch.setattr(api, '_local_cap', lambda: None)

    with caplog.at_level('WARNING'):
        section = api._aurora_cp_gateway_section(fleet_mod, now_ms)
        visible = fleet_mod.visible_gateways(section, now_ms)

    assert [m['name'] for m in visible['machines']] == ['worker-a1']
    assert visible['hidden_probes'] == 1
    monkeypatch.setitem(fake_cp, 'list_cards', _boom)
    section = api._aurora_cp_gateway_section(fleet_mod, now_ms)
    assert section['state'] == 'ready'
    assert section['machines'][0]['busy_slots'] == 0


def test_canonical_busy_offline_worker_survives_missing_details_and_registry(monkeypatch):
    api = _load_plugin_api()
    cp = dict(api._aurora_cp())
    now_ms = cp['parse_ts']('2026-12-08T09:21:00+00:00') * 1000
    payload = capacity([dict(worker_id='worker-a3', status='offline', max_slots=4)])
    cp['config'] = lambda *_a, **_kw: ('fixture', 'tok')
    def get(_url, _token, path, **_kw):
        if path == '/v1/workers':
            raise OSError('metadata unavailable')
        return payload
    cp['get'] = get
    def cards(*_a, **_kw):
        raise OSError('details unavailable')
    cp['list_cards'] = cards
    monkeypatch.setattr(api, '_aurora_cp', lambda: cp)
    section = api._aurora_cp_gateway_section(fleet_mod, now_ms)
    assert section['state'] == 'ready'
    assert len(section['machines']) == 1
    row = section['machines'][0]
    assert row['name'] == 'worker-a3'
    assert row['state'] == 'lost'
    assert row['busy_slots'] == 3
    assert row['running'] == []


def test_aurora_terminated_and_retired_workers_hidden_unless_holding_running_cards(monkeypatch):
    api = _load_plugin_api()
    real_cp = api._aurora_cp()
    now_ms = real_cp['parse_ts']('2026-12-08T09:21:00+00:00') * 1000
    workers = [
        dict(worker_id='worker-a1', status='online', max_slots=16, last_seen_at='2026-12-08T09:20:55+00:00', metadata={}),
        dict(worker_id='worker-a5', status='terminated', max_slots=25, last_seen_at='2026-12-08T08:00:00+00:00', metadata={}),
        dict(worker_id='daveey-mini-0', status='retired', max_slots=1, last_seen_at='2026-12-08T08:00:00+00:00', metadata={}),
        dict(worker_id='worker-a3', status='terminated', max_slots=16, last_seen_at='2026-12-08T08:00:00+00:00', metadata={}),
    ]
    running = [dict(id='t_still_running', title='Leased on terminated', lane='default',
                    status='running', lease_owner='worker-a3')]
    fake_cp = dict(real_cp)
    fake_cp['config'] = lambda *_a, **_kw: ('http://127.0.0.1:8780', 'tok')
    fake_cp['get'] = lambda _u, _t, path, **_kw: {'workers': workers} if path == '/v1/workers' else capacity(workers)
    fake_cp['list_cards'] = lambda *_a, status=None, **_kw: running if status == 'running' else []
    monkeypatch.setattr(api, '_aurora_cp', lambda: fake_cp)
    monkeypatch.setattr(api, '_local_cap', lambda: None)

    section = api._aurora_cp_gateway_section(fleet_mod, now_ms)
    by_name = {m['name']: m for m in section['machines']}
    assert set(by_name) == {'worker-a1', 'worker-a3'}


def test_native_scaler_limits_and_caps_read_and_write_via_aurora_cp(monkeypatch):
    api = _load_plugin_api()
    real_cp = api._aurora_cp()
    state = {
        'mode': 'on', 'min_workers': 3, 'max_workers': 5, 'slots_per_worker': 16,
        'rotate_interval_s': 3600, 'max_scaleups_per_day': 36, 'drain_max_s': 7200,
        'idle_s': 1800, 'updated_at': '2026-12-15T16:47:35+00:00',
    }
    slots = [
        {'slot': 'worker-a1', 'step': 'ACTIVE'},
        {'slot': 'worker-a2', 'step': 'ACTIVE'},
        {'slot': 'worker-a3', 'step': 'ACTIVE'},
        {'slot': 'worker-a4', 'step': 'ACTIVE'},
        {'slot': 'worker-a5', 'step': 'FREE'},
        {'slot': 'worker-a6', 'step': 'ACTIVE'},
    ]
    puts = []
    fake_cp = dict(real_cp)
    fake_cp['config'] = lambda *_a, **_kw: ('http://127.0.0.1:8780', 'tok')
    fake_cp['get'] = lambda _u, _t, path, **_kw: {'config': dict(state), 'slots': slots} if path == '/v1/workers/scaler/status' else {}

    def fake_request(_u, _t, method, path, *, body=None, **_kw):
        assert method == 'PUT' and path == '/v1/workers/scaler/config'
        assert 'updated_at' not in body
        puts.append(dict(body))
        state.update(body)
        return {'config': dict(state)}

    fake_cp['request_json'] = fake_request
    monkeypatch.setattr(api, '_aurora_cp', lambda: fake_cp)

    assert api.scaler_limits() == dict(contract_version=1, ok=True, min=3, max=5, active=5, asg_max=6)
    assert api.set_scaler_limits({'min': 4, 'max': 6}) == dict(contract_version=1, ok=True, min=4, max=6, active=5, asg_max=6)
    assert puts[-1]['min_workers'] == 4 and puts[-1]['max_workers'] == 6

    caps = api.scaler_caps()
    assert caps['ok'] is True and caps['default'] == 16 and caps['overrides'] == {}
    assert {s['slot']: s['delivery'] for s in caps['slots']}['worker-a1'] == 'delivered'
    assert {s['slot']: s['delivery'] for s in caps['slots']}['worker-a5'] == 'not_live'

    saved = api.set_scaler_caps({'all': 20})
    assert saved['ok'] is True and saved['default'] == 20 and puts[-1]['slots_per_worker'] == 20
