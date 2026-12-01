"""Registry bloat: a provider that never refreshes ``ok`` must not keep every workload it ever saw.

A real registry.db reached 7.4 MB with 71 rows: one provider (a host down, so every refresh was ``partial``)
carried 6,338 workloads, 4,583 stale (3,466 stopped containers), toward the 10,000 cap past which the cached
row no longer loads; 641 of 1,902 pages were free and never reclaimed.
"""
import sqlite3

from test_ownership import load
from test_inventory import machine, result

PARENT = '["vast","acct","zone","42"]'


def workload(pid, status='running', at='2026-10-09T00:00:00+00:00'):
    return dict(provider='vast', account='acct', provider_id=pid, resource_kind='container',
                display_name=pid, status=status, parent_machine_keys=[PARENT], hardware=None,
                started_at=None, expires_at=None, observed_at=at, state_detail=None)


def collect(workloads, status):
    return dict(result([machine()], status), workloads=workloads)


def test_partial_refresh_drops_finished_and_old_stale_workloads(tmp_path):
    inv = load('inventory')
    service = inv.InventoryService(tmp_path, providers=('vast',))
    service.register_adapter('vast', lambda: collect([
        workload('live'), workload('done', status='stopped'), workload('gone', status='exited'),
        workload('old', at='2026-10-07T00:00:00+00:00')], 'partial'))
    service.inventory()
    # The next partial refresh: only the still-possibly-live, recently seen workload is carried over.
    service.register_adapter('vast', lambda: collect([workload('new', at='2026-10-09T12:00:00+00:00')], 'partial'))
    data = service.inventory()
    assert {w['provider_id']: w['stale'] for w in data['workloads']} == {'live': True, 'new': False}
    # The persisted cache row agrees (it is what the next process loads).
    restarted = inv.InventoryService(tmp_path, providers=('vast',))
    assert sorted(w['provider_id'] for w in restarted.inventory()['workloads']) == ['live', 'new']


def test_ok_refresh_still_replaces_everything(tmp_path):
    service = load('inventory').InventoryService(tmp_path, providers=('vast',))
    service.register_adapter('vast', lambda: collect([workload('a')], 'partial'))
    service.inventory()
    service.register_adapter('vast', lambda: collect([workload('b')], 'ok'))
    assert [w['provider_id'] for w in service.inventory()['workloads']] == ['b']


def test_carryover_is_capped_at_the_cache_load_limit(tmp_path, monkeypatch):
    inv = load('inventory')
    monkeypatch.setattr(inv, 'MAX_WORKLOADS', 3)
    service = inv.InventoryService(tmp_path, providers=('vast',))
    stamps = [f'2026-10-09T0{i}:00:00+00:00' for i in range(5)]
    service.register_adapter('vast', lambda: collect([workload(f'w{i}', at=t) for i, t in enumerate(stamps[:3])], 'partial'))
    service.inventory()
    service.register_adapter('vast', lambda: collect([workload(f'w{i}', at=t) for i, t in enumerate(stamps[3:], 3)], 'partial'))
    assert sorted(w['provider_id'] for w in service.inventory()['workloads']) == ['w2', 'w3', 'w4']  # newest kept


def test_compact_if_sparse_reclaims_free_pages(tmp_path):
    inv = load('inventory')
    path = tmp_path / 'r.db'
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE t (x TEXT)')
    db.executemany('INSERT INTO t VALUES (?)', [('y' * 4000,)] * 600)
    db.commit()
    db.execute('DELETE FROM t')
    db.commit()
    db.close()

    def connect(timeout=30):
        return sqlite3.connect(path, timeout=timeout)
    before = path.stat().st_size
    assert inv.compact_if_sparse(connect) is True
    assert path.stat().st_size < before / 4
    assert inv.compact_if_sparse(connect) is False  # small and dense now: nothing to do
