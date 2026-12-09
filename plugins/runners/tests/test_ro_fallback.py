"""Retired SQLite helpers fail closed: no rw fallback or new local database."""
import sqlite3

import pytest

from plugins.runners import fleet, receipts
from plugins.runners.tests.test_fleet import NOW, MIN, _shadow

OP = '00000000-0000-4000-8000-000000000001'


@pytest.mark.parametrize('mod', [fleet, receipts])
def test_helper_refuses_stale_reads_and_never_creates(mod, tmp_path, monkeypatch):
    path = tmp_path / 'x.db'
    with sqlite3.connect(path) as db:
        db.execute('create table t(x)')
        db.execute('insert into t values (42)')
    before = path.read_bytes()
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: pytest.fail('retired SQLite access'))
    for target in (path, tmp_path / 'missing.db'):
        if mod is fleet:
            with pytest.raises(RuntimeError, match='retired'):
                mod.live_leases(target.parent, NOW)
        else:
            result = mod.verify_receipt(OP, store_path=target, owner_profile='default', subject_names=['runner'])
            assert result == dict(verified=False, reason='receipt_bridge_unavailable', authorized_operations=[])
    assert path.read_bytes() == before
    assert not (tmp_path / 'missing.db').exists()


def test_fleet_live_leases_refuse_local_authority_even_when_ro_fails(tmp_path, monkeypatch):
    _shadow(tmp_path, 'default', [('t_a', 'Card A', 'running', 100, 'hub', NOW + MIN)])
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: pytest.fail('retired SQLite access'))
    with pytest.raises(RuntimeError, match='retired'):
        fleet.live_leases(tmp_path, NOW)


def test_receipts_refuse_without_bridge_and_validate_ids(tmp_path, monkeypatch):
    path = tmp_path / 'actions.sqlite3'
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: pytest.fail('retired SQLite access'))
    assert receipts.verify_receipt(OP, store_path=path, owner_profile='default', subject_names=())['reason'] == 'receipt_bridge_unavailable'
    assert receipts.verify_receipt('op-missing-x', store_path=path, owner_profile='default', subject_names=())['reason'] == 'invalid_operation_id'
    assert not path.exists()
