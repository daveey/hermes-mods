"""Zero-capacity governance daemons must not appear as compute workers."""
from plugins.runners.tests.test_aurora_fleet import _load_plugin_api, capacity
from plugins.runners import fleet


def test_zero_slot_controller_hidden_but_capacity_totals_preserved(monkeypatch):
    api = _load_plugin_api()
    cp = dict(api._aurora_cp())
    now = '2026-12-08T09:21:00+00:00'
    workers = [dict(worker_id=name, status='online', max_slots=slots,
                    last_seen_at=now, metadata={})
               for name, slots in [('controller', 0), ('local-worker', 2)]]
    cp['config'] = lambda *_a, **_kw: ('http://localhost', 'test')
    snapshot = capacity(workers)
    cp['get'] = lambda _u, _t, path, **_kw: {'workers': workers} if path == '/v1/workers' else snapshot
    cp['list_cards'] = lambda *_a, **_kw: []
    monkeypatch.setattr(api, '_aurora_cp', lambda: cp)
    section = api._aurora_cp_gateway_section(fleet, cp['parse_ts'](now) * 1000)
    assert [m['name'] for m in section['machines']] == ['local-worker']
    assert section['online_worker_slots'] == snapshot['online_worker_slots']
