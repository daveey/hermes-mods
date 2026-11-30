"""Share detached store views, never admission custody or mutable payloads."""
from dataclasses import replace
from dataclasses import fields, is_dataclass
from collections.abc import Mapping
import pytest
from test_snapshot_store import load_snapshot


def content(value):
    if is_dataclass(value):
        return tuple((f.name, content(getattr(value, f.name))) for f in fields(value))
    if isinstance(value, Mapping):
        return {content(k): content(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return tuple(content(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(content(v) for v in value)
    return value


def populated(count=64):
    m = load_snapshot()
    store = m.SnapshotStore()
    source = m.SourceKey('gateway', 'default', 'default', 'local', '/example/board.db')
    chats = [m.ChatKey('gateway', 'default', str(i)) for i in range(count)]
    store.add_source(source)
    store.register([m.Watch(c, '', (c.session_id,), 0) for c in chats])
    return m, store, source, chats


def test_64_pins_construct_one_snapshot_without_reusing_admissions(monkeypatch):
    m, store, source, chats = populated()
    original = m.Snapshot.__post_init__
    calls = []
    def count(value):
        calls.append(value)
        return original(value)
    monkeypatch.setattr(m.Snapshot, '__post_init__', count)
    pins = [store.pin(c) for c in chats]
    assert len(calls) == 1, 'unchanged per-chat pins recopied the whole population'
    assert all(s is pins[0][0] for s, _ in pins)
    assert {a.chat for _, a in pins} == set(chats)
    assert len({a.id for _, a in pins}) == 64
    snapshot, admission = pins[0]
    assert store.acknowledge(admission)
    again, repeat = store.pin(chats[0])
    assert again is snapshot
    # Served vector: a repeat pin opens no new episode and stays current.
    assert repeat.id == admission.id and store.served(admission)
    with pytest.raises(TypeError):
        snapshot.watches[chats[0]] = None


@pytest.mark.parametrize('operation', ['source', 'watch', 'lineage', 'refs', 'error', 'reset', 'forget', 'accept'])
def test_store_mutations_replace_view_without_changing_old_snapshot(operation):
    m, store, source, chats = populated(2)
    chat = chats[0]
    before, old_admission = store.pin(chat)
    before_value = content(before)
    if operation == 'source':
        store.add_source(replace(source, producer='remote'))
    elif operation == 'watch':
        added = replace(chat, session_id='new')
        store.register([m.Watch(added, '', ('new',), 0)])
    elif operation == 'lineage':
        store.register([m.Watch(chat, '', ('parent', chat.session_id), 0)])
    elif operation == 'refs':
        store.require(chat, [m.CardKey('gateway', 'default', 'default', 'task')])
    elif operation == 'error':
        store.fail(source, 0, 'failed', [store.demand(source, chat).id])
    elif operation == 'reset':
        store.reset(source)
    elif operation == 'forget':
        assert store.forget(chat, before.watches[chat].opaque_watch_token)
        chat = chats[1]
    else:
        demands = store.demands(source)
        prior = store.version(source)
        receipt = m.Receipt(source, replace(prior, source_revision=1), None, None, None,
                            m.Coverage('capture', demands, frozenset(demands), frozenset()),
                            1, 1, 1, 2, store.owner_token(source))
        store.accept_local(m.SourcePart(receipt), prior)
    after, _ = store.pin(chat)
    assert after is not before
    assert content(before) == before_value
    assert store.pin(chat)[0] is after
    if operation not in ('watch',):
        assert not store.current(old_admission)


def test_transfer_rebuilds_independent_view_and_closed_store_rejects_pin():
    m, store, _, chats = populated(2)
    snapshot, _ = store.pin(chats[0])
    assert store.close(store.epoch)
    with pytest.raises(m.StaleCapture):
        store.pin(chats[0])
    with pytest.raises(m.StaleCapture):
        store.export_resume()
    resumed = m.SnapshotStore.transfer(store)
    after, _ = resumed.pin(chats[0])
    assert after == snapshot and after is not snapshot
    resumed.require(chats[0], [m.CardKey('gateway', 'default', 'default', 'new')])
    assert not snapshot.reverse_refs


def test_closed_export_is_rejected_without_a_warmed_cache():
    m, store, _, _ = populated(2)
    store.close(store.epoch)
    with pytest.raises(m.StaleCapture):
        store.export_resume()


def test_shared_payload_is_detached_through_failure_recovery_and_old_publication():
    m, store, source, chats = populated(2)
    key = m.CardKey('gateway', 'default', 'default', 'task')
    payload = {'task': {'id': 'task', 'nested': {'items': [1, 2]}}}
    def capture():
        demands = store.demands(source)
        prior = store.version(source)
        receipt = m.Receipt(source, replace(prior, source_revision=prior.source_revision + 1),
                            None, None, None,
                            m.Coverage('capture', demands, frozenset(demands), frozenset()),
                            1, 1, 1, 2, store.owner_token(source))
        return store.accept_local(m.SourcePart(receipt, details={key: payload},
            scope_keys={d.id: frozenset({key}) for d in demands.values()}), prior)
    capture()
    old, admission = store.pin(chats[0])
    other_snapshot, other = store.pin(chats[1])
    assert other_snapshot is old
    saved = content(old)
    payload['task']['nested']['items'].append(3)
    detached = m.thaw(old.parts[source].details[key])
    detached['task']['nested']['items'].append(4)
    assert content(old) == saved
    same, repeated = store.pin(chats[0])
    assert same is old and repeated.id == admission.id
    assert repeated.first_admitted_mono_ns == admission.first_admitted_mono_ns
    assert repeated.receipt_ids == admission.receipt_ids
    demand = store.demand(source, chats[0])
    store.fail(source, 0, 'failed', [demand.id])
    failed, failed_admission = store.pin(chats[0])
    assert failed_admission.missing_scopes and failed.failures
    assert not store.current(admission) and store.current(other)
    with store.publication(admission) as allowed:
        assert not allowed
    assert not store.acknowledge(admission)
    capture()
    recovered, fresh = store.pin(chats[0])
    assert not fresh.missing_scopes and not recovered.failures
    assert m.thaw(recovered.parts[source].details[key])['task']['nested']['items'] == [1, 2, 3]
    assert content(old) == saved
    assert not store.current(failed_admission)
