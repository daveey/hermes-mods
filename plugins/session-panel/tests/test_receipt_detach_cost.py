"""Receipt detach cost: dataclass class facts are learned once, not per instance.

Structural cost invariant plus exact output parity with the previous
per-instance introspection; never a wall-clock threshold. Receipts detach
thousands of frozen keys per capture/projection record.
"""
import base64
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass, make_dataclass
import json
from types import MappingProxyType

import pytest

from test_source_receipts import receipts


def reference(value, *, _memo=None):
    """The prior implementation, verbatim, as the parity oracle."""
    if is_dataclass(value) and not isinstance(value, type):
        memo = _memo if getattr(type(value), '__dataclass_params__').frozen else None
        if memo is not None and id(value) in memo:
            return memo[id(value)][1]
        result = {'type': type(value).__name__,
                  **{f.name: reference(getattr(value, f.name), _memo=_memo) for f in fields(value)}}
        if memo is not None:
            memo[id(value)] = (value, result)
        return result
    if isinstance(value, Mapping):
        if all(isinstance(k, str) for k in value):
            return {k: reference(v, _memo=_memo) for k, v in value.items()}
        return {'entries': [[reference(k, _memo=_memo), reference(v, _memo=_memo)] for k, v in value.items()]}
    if isinstance(value, (tuple, list)):
        return [reference(v, _memo=_memo) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((reference(v, _memo=_memo) for v in value), key=_encode)
    if isinstance(value, bytes):
        return {'type': 'bytes', 'base64': base64.b64encode(value).decode('ascii')}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f'unsupported receipt value: {type(value).__name__}')


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


@dataclass(frozen=True)
class Key:
    gateway: str
    card_id: str


@dataclass
class Live:
    name: str
    items: object = ()


class Child(Key):
    """Undecorated subclass: inherits the parent's fields."""


class Text(str):
    pass


@dataclass(frozen=True)
class TextKey(str):
    label: str = 'x'


def corpus():
    keys = [Key('gw', f't{n}') for n in range(5)]
    shared = keys[0]
    return [
        None, True, 0, 1.5, 'plain', Text('sub'), b'\x00raw',
        keys, tuple(keys), frozenset(keys), {k: n for n, k in enumerate(keys)},
        {'a': shared, 'b': shared, 'c': [shared, (shared,)]},
        Live('m', (shared, Live('inner'))), Child('gw', 'child'),
        MappingProxyType({'p': 1}), {Text('k'): 1, 'z': {1: 2}}, {'set': {1, 'a', (2, 3)}},
        TextKey('tv'), make_dataclass('Late', [('v', object)], frozen=True)((keys[1], {'x': 1})),
    ]


def test_detach_output_is_unchanged():
    m = receipts()
    for value in corpus():
        for memo in (None, {}):
            assert m.detached(value, _memo=memo) == reference(value, _memo=None if memo is None else {}), value
            assert _encode(m.detached(value, _memo=memo)) == _encode(reference(value, _memo={}))
    for bad in (object(), Key, {'k': object()}, [Live('x', object())], Key('gw', object())):
        with pytest.raises(TypeError, match='unsupported receipt value'):
            reference(bad)
        with pytest.raises(TypeError, match='unsupported receipt value'):
            m.detached(bad)


def test_detach_learns_class_facts_once_per_type(monkeypatch):
    m = receipts()
    keys = [Key('gw', f't{n}') for n in range(400)]
    m.detached({'warm': (keys[0], Live('w'))})
    calls, original = [], m.fields

    def counted(value):
        calls.append(value)
        return original(value)

    monkeypatch.setattr(m, 'fields', counted)
    value = {'keys': keys, 'live': [Live(str(n), (k,)) for n, k in enumerate(keys)], 'by': {k: 1 for k in keys}}
    assert m.detached(value, _memo={}) == reference(value, _memo={})
    assert len(calls) == 0, f'{len(calls)} class introspections for {3 * len(keys)} dataclass values'
    # Control: a class first seen now is introspected exactly once.
    late = make_dataclass('FirstSeen', [('v', int)], frozen=True)
    m.detached([late(1), late(2), late(3)])
    assert [c for c in calls if c is late] == [late]


def test_mutable_dataclass_values_are_detached_per_instance_not_memoized():
    m = receipts()
    live = Live('a', [1])
    memo = {}
    first = m.detached({'x': live}, _memo=memo)
    live.items.append(2)
    assert m.detached({'x': live}, _memo=memo)['x']['items'] == [1, 2]
    assert first['x']['items'] == [1]
