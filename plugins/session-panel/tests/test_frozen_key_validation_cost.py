"""Acquisition validation cost: frozen key dataclasses are checked per instance
without re-introspecting their class each time.

Structural cost invariant plus exact accept/reject parity; never a wall-clock
threshold. A capture freezes thousands of freshly built CardKey/Membership/
ScopeDemand values; rebuilding `dataclasses.fields()` for each one dominated
source acquisition CPU.
"""
from dataclasses import dataclass, make_dataclass
from types import MappingProxyType

import pytest

from test_snapshot_store import load_snapshot


@dataclass(frozen=True)
class Leaf:
    name: str
    count: int = 0


@dataclass(frozen=True)
class Holder:
    key: object
    items: object = ()


@dataclass
class Mutable:
    name: str = 'x'


class Text(str):
    pass


def _count_fields(m, monkeypatch):
    calls, fields = [], m.fields

    def counted(value):
        calls.append(value)
        return fields(value)

    monkeypatch.setattr(m, 'fields', counted)
    return calls


def test_frozen_keys_are_validated_without_per_instance_class_introspection(monkeypatch):
    m = load_snapshot()
    source = m.SourceKey('gateway', 'default', 'default', 'local', '/example/board.db')
    keys = [m.CardKey('gateway', 'default', 'default', f't{n}') for n in range(400)]
    members = tuple(m.Membership(key, 'S0', 'created') for key in keys)
    chat = m.ChatKey('gateway', 'default', 'S0')
    demand = m.ScopeDemand(m.ScopeId(chat, 'token', 0, 0), ('S0',), frozenset(keys))
    m.freeze({'warm': (keys[0], members[0], demand, source)})  # class facts may be learned once
    calls = _count_fields(m, monkeypatch)
    frozen = m.freeze({'keys': frozenset(keys), 'members': members, 'by_key': {key: 1 for key in keys},
                       'demand': {demand.id: demand}, 'source': {source: demand}})
    assert len(calls) == 0, f'{len(calls)} class introspections for {2 * len(keys) + 4} frozen key values'
    # Same owned values, not copies or coercions.
    assert frozen['keys'] == frozenset(keys) and frozen['members'] == members
    assert all(a is b for a, b in zip(frozen['members'], members))
    assert set(frozen['by_key']) == set(keys) and frozen['demand'][demand.id] is demand
    assert type(frozen) is m.FrozenMap and type(frozen['by_key']) is m.FrozenMap


def test_every_instance_is_still_checked_for_mutable_or_foreign_content():
    m = load_snapshot()
    good = Holder(Leaf('a', 1), (Leaf('b'), frozenset({Leaf('c')}), m.freeze({'k': [1, 2]}), Text('s'), 2.5, None, b'x'))
    assert m.freeze(good) is good
    assert m.freeze((good, good))[0] is good
    # The class was accepted above; a later instance with mutable content is not.
    for bad in (Holder(Leaf('a'), [1, 2]), Holder(Leaf('a'), {'live': 1}), Holder(Leaf('a'), {1, 2}),
                Holder(Leaf('a'), (Leaf('b'), [3])), Holder(Leaf('a'), bytearray(b'x')),
                Holder(Leaf('a'), Mutable()), Holder(Leaf('a'), (Holder(Mutable()),)),
                Holder(Leaf('a'), frozenset({Holder(object())})), Leaf(['mutable name'])):
        for wrap in (lambda value: value, lambda value: (value,), lambda value: {'k': value},
                     lambda value: frozenset({value}) if _hashable(value) else (value,), lambda value: {'k': [(value,)]}):
            with pytest.raises(TypeError, match='mutable nested snapshot value'):
                m.freeze(wrap(bad))
    with pytest.raises(TypeError, match='unowned mapping proxy'):
        m.freeze(Holder(Leaf('a'), MappingProxyType({'live': 1})))
    with pytest.raises(TypeError, match='not a detached snapshot value'):
        m.freeze(Mutable())
    with pytest.raises(TypeError, match='not a detached snapshot value'):
        m.freeze({'k': Mutable()})
    # Scalar subclasses inside a frozen value stay accepted, as before.
    assert m.freeze(Leaf(Text('subclass'), True)).name == 'subclass'


def _hashable(value):
    try:
        hash(value)
    except TypeError:
        return False
    return True


def test_container_shaped_and_late_classes_keep_the_generic_rules():
    m = load_snapshot()

    @dataclass(frozen=True)
    class Pair(tuple):
        label: str = 'x'

    # A tuple-shaped frozen dataclass is still rebuilt as a plain tuple of frozen items.
    pair = Pair((1, [2, 3]))
    assert m.freeze(pair) == (1, (2, 3)) and type(m.freeze(pair)) is tuple
    with pytest.raises(TypeError):
        m.freeze((Holder(Pair((1, [2]))),))
    # Classes first seen after others were cached are classified on their own facts.
    late_frozen = make_dataclass('LateFrozen', [('value', object)], frozen=True)
    late_mutable = make_dataclass('LateMutable', [('value', object)])
    assert m.freeze(late_frozen(('ok',))).value == ('ok',)
    with pytest.raises(TypeError, match='mutable nested snapshot value'):
        m.freeze(late_frozen(['no']))
    with pytest.raises(TypeError, match='not a detached snapshot value'):
        m.freeze(late_mutable(('ok',)))
    with pytest.raises(TypeError, match='mutable nested snapshot value'):
        m.freeze((late_frozen(late_mutable(1)),))


def test_shared_instance_is_validated_once_per_traversal_and_again_in_the_next(monkeypatch):
    m = load_snapshot()
    shared = Holder(Leaf('a'), tuple(Leaf(str(n)) for n in range(5)))
    seen, detached = [], m._detached

    def counted(value, validated=None):
        if value is shared:
            seen.append(id(validated))
        return detached(value, validated)

    monkeypatch.setattr(m, '_detached', counted)
    m.freeze((shared, shared, {'again': shared}))
    walks_first = len(seen)
    m.freeze((shared,))
    assert walks_first >= 1 and len(seen) > walks_first, 'validation was memoized across traversals'
