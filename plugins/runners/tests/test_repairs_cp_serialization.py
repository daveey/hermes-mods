"""Control-plane mode of the repair domain keeps cross-process read-modify-write serialization.

Fake control plane only (no network, no credentials). The control plane has no compare-and-swap for
repair payloads, so sqlite's BEGIN IMMEDIATE is replaced by a host-level flock that fails closed.
"""
import copy
import json

import pytest

from plugins.runners import repairs as R
from plugins.runners.tests.test_repairs import env, core_types, F, PRINCIPAL  # noqa: F401  (fixtures)


class FakeCP:
    """In-memory stand-in for the /v1/stores/runners/repairs/* endpoints (no CAS, like the real one)."""

    def __init__(self, store, namespace='fake'):
        self.store, self.namespace = store, namespace

    def request(self, method, endpoint, *, payload=None, params=None, timeout=None):
        self.store['calls'].append((method, endpoint))
        if endpoint.endswith('/repairs/init'):
            return {}
        if method == 'GET' and '/repairs/records/' in endpoint:
            return {'row': self.store['rows'].get(endpoint.rsplit('/', 1)[1])}
        if endpoint.endswith('/repairs/records/update'):
            row = self.store['rows'][payload['repair_id']]
            if payload.get('payload') is not None:
                row['payload'] = payload['payload']
            self.store['updates'].append(payload)
            return {'ok': True}
        if endpoint.endswith('/repairs/verification/request'):
            self.store['verify_requests'].append(payload)
            return {'status': 'created'}
        raise AssertionError('unexpected control plane call %s %s' % (method, endpoint))


@pytest.fixture
def cp(env, monkeypatch):
    store = dict(rows={}, calls=[], updates=[], verify_requests=[])
    monkeypatch.setattr(R, 'aurora_runners_config', lambda path: ('http://fake.invalid', 'tok', 'fake'))
    monkeypatch.setattr(R, 'RunnersCPClient', lambda *a: FakeCP(store))
    monkeypatch.setattr(R, 'CP_LOCK_WAIT_SECONDS', 0.2, raising=False)
    first = R.RepairService(env.service, core_factory=lambda profile: env.core)
    second = R.RepairService(env.service, core_factory=lambda profile: env.core)  # "another process"
    assert first._cp is not None and second._cp is not None
    repair = copy.deepcopy(F['Repair'])
    repair['owner'] = first._owner()
    store['rows'][repair['id']] = dict(id=repair['id'], principal=PRINCIPAL, owner=R._dump(first._owner()),
                                       payload=R._dump(repair), brief='{}', active=1, attempted=0, absent_since=None)
    return type('CP', (), dict(a=first, b=second, store=store, repair=repair, env=env))


def test_second_writer_cannot_enter_a_cp_transaction_until_first_commits(cp):
    with cp.a._db(transaction=True):
        with pytest.raises(RuntimeError, match='repair_serialization_timeout'):
            with cp.b._db(transaction=True):
                pytest.fail('two writers inside the read-modify-write section')
        with cp.b._db():  # plain reads are never blocked
            pass
    with cp.b._db(transaction=True):  # released on exit
        pass


def test_cp_transaction_is_reentrant_for_the_same_thread(cp):
    with cp.a._db(transaction=True):
        with cp.a._db(transaction=True):
            pass
        with pytest.raises(RuntimeError, match='repair_serialization_timeout'):
            with cp.b._db(transaction=True):
                pass  # still held by the outer block
    with cp.b._db(transaction=True):
        pass


def test_rmw_state_write_is_refused_not_interleaved_while_another_writer_holds_the_lock(cp):
    with cp.a._db(transaction=True):
        with pytest.raises(RuntimeError, match='repair_serialization_timeout'):
            cp.b._unknown(cp.repair['id'], PRINCIPAL)
    assert cp.store['updates'] == []
    assert cp.b._unknown(cp.repair['id'], PRINCIPAL)['state'] == 'unknown_outcome'
    assert len(cp.store['updates']) == 1
    assert json.loads(cp.store['rows'][cp.repair['id']]['payload'])['state'] == 'unknown_outcome'


def test_verify_reads_and_derives_repair_payload_under_the_lock(cp):
    request = dict(repair_id=cp.repair['id'], expected_owner=cp.a._owner(), idempotency_key=cp.repair['idempotency_key'])
    with cp.a._db(transaction=True):
        with pytest.raises(RuntimeError, match='repair_serialization_timeout'):
            cp.b.verify(request, principal=PRINCIPAL)
    assert cp.store['verify_requests'] == []  # no stale 'verifying' payload was written


def test_fails_closed_when_the_lock_cannot_be_created(cp, tmp_path):
    blocker = tmp_path / 'not-a-directory'
    blocker.write_text('x')
    cp.b.path = blocker / 'state.sqlite'
    with pytest.raises(RuntimeError, match='repair_serialization_unavailable'):
        cp.b._unknown(cp.repair['id'], PRINCIPAL)
    assert cp.store['updates'] == []
