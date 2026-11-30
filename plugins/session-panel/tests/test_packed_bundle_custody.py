"""Projected-bundle custody cost: one owned immutable text, not a per-node graph.

Structural cost invariants plus exact value/type parity with the frozen graph;
never a wall-clock threshold.
"""
import pickle

import pytest

from test_coordinator_observation import observed
from test_core_readers import api, board
from test_reader_batch import graph


def _containers(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _containers(item)
    elif isinstance(value, (list, tuple)):
        yield value
        for item in value:
            yield from _containers(item)


def _typed(value):
    if isinstance(value, dict):
        return ('dict', [(type(k).__name__, k, _typed(v)) for k, v in value.items()])
    if isinstance(value, (list, tuple, set, frozenset)):
        return (type(value).__name__, [_typed(v) for v in value])
    return (type(value).__name__, repr(value))


def test_projected_bundle_custody_is_not_a_per_node_object_graph(observed, monkeypatch):
    """The wire bundle is thawed whole by its next consumer; refreezing every
    node of bundle+model (then thawing it at the writer) dominated pure P."""
    r, f, lane, conn, remote, now = observed
    m = lane.module
    chat = lane.chats['S0']
    pin = lane.store.pin(chat)
    base = f.bundles['S0']['bundle']
    reference = f.project_board(lane.store, chat, canonical_base=base, pin=pin)
    expected = m.thaw(m.freeze(m.thaw(reference.bundle)))
    built, thawed = [], []
    frozen_map, thaw = m.FrozenMap, m.thaw

    class Counted(frozen_map):
        __slots__ = ()

        def __init__(self, *args, **kwargs):
            built.append(1)
            super().__init__(*args, **kwargs)

    def counted_thaw(value):
        thawed.append(1)
        return thaw(value)

    monkeypatch.setattr(m, 'FrozenMap', Counted)
    projection = f.project_board(lane.store, chat, canonical_base=base, pin=pin)
    monkeypatch.setattr(m, 'FrozenMap', frozen_map)
    nodes = sum(1 for _ in _containers(expected))
    # Each projection consumes one feed sequence; nothing else may differ.
    assert projection.bundle['computed_seq'] == expected['computed_seq'] + 1
    expected['computed_seq'] += 1
    assert nodes > 50, 'fixture bundle is too small to distinguish per-node custody'
    # Demands/dependencies stay ordinary frozen values; the bundle must not add its nodes.
    assert len(built) < nodes / 4, (len(built), nodes)
    monkeypatch.setattr(m, 'thaw', counted_thaw)
    first = m.thaw(projection.bundle)
    assert len(thawed) == 1, 'whole-bundle thaw recursed through generic per-node dispatch'
    monkeypatch.setattr(m, 'thaw', thaw)
    # Exactly the value the frozen graph yielded, with types (no coercion).
    assert _typed(first) == _typed(expected)
    # Owned and immutable: consumers get independent copies; items are frozen.
    first['model']['version'] = 'mutated'
    first['tasks'].append({'id': 'forged'})
    assert _typed(m.thaw(projection.bundle)) == _typed(expected)
    with pytest.raises(TypeError):
        projection.bundle['model']['version'] = 2
    with pytest.raises(TypeError):
        projection.bundle.extra = 1
    assert projection.bundle['model']['version'] == 1
    assert projection.bundle.get('canonical_seq') == expected.get('canonical_seq')
    assert set(projection.bundle) == set(expected) and len(projection.bundle) == len(expected)
    assert m.length(projection.bundle, 'tasks') == len(expected['tasks'])
    assert m.length(projection.bundle, 'cards') == len(expected['cards'])
    assert m.freeze(projection.bundle) is projection.bundle
    assert projection.bundle == m.freeze(expected) and projection.bundle != reference.bundle


def test_packed_custody_never_coerces_values_the_frozen_graph_distinguishes(observed):
    m = observed[2].module
    original = {'a': [1, 2.5, True, None, 'x', {'b': []}], 'n': 1, 'e': {}, 'u': '\ud800\u00e9'}
    plain = {'a': [1, 2.5, True, None, 'x', {'b': []}], 'n': 1, 'e': {}, 'u': '\ud800\u00e9'}
    packed = m.pack(plain)
    assert type(packed) is m.PackedMap
    plain['a'].append('later alias write')
    plain['n'] = 2
    assert _typed(m.thaw(packed)) == _typed(original)
    assert packed['n'] == 1 and m.pack(packed) is packed
    # Anything thaw(freeze(x)) would change, or freeze would reject, keeps the validating path.
    for value in ({'t': (1, 2)}, {'s': {1, 2}}, {1: 'int key'}, {'k': {2: 'nested int key'}},
                  {'k': [{'deep': ('tuple',)}]}, {'f': float('nan')}, {'f': float('inf')},
                  {'b': b'bytes'}, {'m': m.freeze({'x': 1})}):
        frozen = m.pack(value)
        assert type(frozen) is m.FrozenMap, value
        assert _typed(m.thaw(frozen)) == _typed(m.thaw(m.freeze(value)))
    with pytest.raises(TypeError):
        m.pack({'unsafe': [object()]})
    with pytest.raises(TypeError):
        m.pack({'unsafe': {'live': bytearray(b'x')}})
    assert m.pack([1, 2]) == (1, 2) and m.pack('s') == 's'
    with pytest.raises(TypeError):
        pickle.dumps(packed)


def test_worker_publication_consumes_packed_bundle_unchanged(observed):
    """Real worker -> writer path: the stored wire bundle equals the projection's value."""
    r, f, lane, conn, remote, now = observed
    m = lane.module
    with f.lock:
        f.bundles['S0'].pop('board_projection', None)
    lane._project('S0')
    with f.lock:
        held = f.bundles['S0']['board_projection']
        stored = f.bundles['S0']['bundle']
    assert type(held.bundle) is m.PackedMap
    thawed = m.thaw(held.bundle)
    for key in ('tasks', 'done', 'cards', 'board_errors'):
        assert _typed(stored.get(key)) == _typed(thawed.get(key)), key


def test_shared_copy_decodes_memoized_text_only_for_exactly_plain_values(observed, monkeypatch):
    from dataclasses import dataclass
    m = observed[2].module

    @dataclass(frozen=True)
    class Leaf:
        name: str

    plain = m.freeze({'task': {'id': 't1', 'tags': ['a', 'b'], 'n': 1, 'f': 0.5, 'ok': True, 'none': None},
                      'runs': [{'id': 1}, {'id': 2}], 'u': '\ud800\u00e9'})
    odd = [m.freeze({'s': {1, 2}}), m.freeze({1: 'int key'}), m.freeze({'leaf': Leaf('x')}),
           m.freeze({'f': float('nan')}), m.freeze({'b': b'bytes'}), m.freeze({'deep': [{'k': {3: 'x'}}]})]
    thaw, calls = m.thaw, []

    def counted(value):
        calls.append(1)
        return thaw(value)

    reference = _typed(thaw(plain))
    first = m.thaw_shared(plain)
    monkeypatch.setattr(m, 'thaw', counted)
    second = m.thaw_shared(plain)
    assert not calls, 'a shared plain value was walked node by node again'
    assert _typed(first) == reference and _typed(second) == reference
    first['task']['tags'].append('mutated')
    second['runs'][0]['id'] = 'mutated'
    assert _typed(m.thaw_shared(plain)) == reference and plain['task']['tags'] == ('a', 'b')
    for value in odd:
        expected = _typed(thaw(value))
        for _ in range(3):
            calls.clear()
            assert _typed(m.thaw_shared(value)) == expected
            assert calls, 'a value the text cannot reproduce exactly bypassed the graph walk'
    monkeypatch.setattr(m, 'thaw', thaw)
    assert m.thaw_shared(('a', {'b': 1})) == ['a', {'b': 1}] and m.thaw_shared('s') == 's'
    with pytest.raises(TypeError):
        plain._text = 'forged'


def test_repeat_projection_neither_rewalks_shared_details_nor_revalidates_pinned_keys(observed, monkeypatch):
    r, f, lane, conn, remote, now = observed
    m = lane.module
    chat = lane.chats['S0']
    pin = lane.store.pin(chat)
    base = f.bundles['S0']['bundle']
    warm = f.project_board(lane.store, chat, canonical_base=base, pin=pin)
    # Reference grouping through the ordinary validating path.
    snapshot, admission = pin
    expected_dependencies = m.freeze({
        s: frozenset(snapshot.parts[s].scope_keys.get(d.id, ()))
        | frozenset(snapshot.parts[s].stale_scope_keys.get(d.id, ())) | d.refs if s in snapshot.parts else d.refs
        for s, d in admission.required_scopes.items()})
    expected_covered = m.freeze({s: d for s, d in admission.required_scopes.items()
                                 if s not in admission.missing_scopes})
    thaw, detached, walked, validated = m.thaw, m._detached, [], []

    def counted_thaw(value):
        walked.append(1)
        return thaw(value)

    def counted_detached(value, trusted=None):
        # A frozen dataclass whose fields are walked again, not one the
        # traversal already holds as validated.
        if hasattr(type(value), '__dataclass_fields__') and (trusted is None or id(value) not in trusted):
            validated.append(value)
        return detached(value, trusted)

    monkeypatch.setattr(m, 'thaw', counted_thaw)
    monkeypatch.setattr(m, '_detached', counted_detached)
    projection = f.project_board(lane.store, chat, canonical_base=base, pin=pin)
    monkeypatch.setattr(m, 'thaw', thaw)
    monkeypatch.setattr(m, '_detached', detached)
    plain_bundle = thaw(projection.bundle)
    copies = len(plain_bundle['cards']) + len(plain_bundle['tasks'])
    assert copies >= 2
    assert len(walked) == 0, f'{len(walked)} generic thaw walks for {copies} shared rows/details'
    assert not validated, 'pinned demands/card keys were validated again per projection'
    # Control: the same counter does observe a key that a traversal validates anew.
    monkeypatch.setattr(m, '_detached', counted_detached)
    m.freeze({'fresh': (m.CardKey('gateway', 'default', 'default', 'control'),)})
    monkeypatch.setattr(m, '_detached', detached)
    assert len(validated) == 1
    assert dict(projection.dependencies) == dict(expected_dependencies)
    assert dict(projection.covered_scopes) == dict(expected_covered)
    assert type(projection.dependencies) is m.FrozenMap and type(projection.covered_scopes) is m.FrozenMap
    expected = m.thaw(warm.bundle)
    expected['computed_seq'] += 1
    assert _typed(m.thaw(projection.bundle)) == _typed(expected)


def test_pack_proof_decode_is_handed_to_exactly_one_consumer(observed, monkeypatch):
    """pack already decodes the text once to prove it; the writer's thaw must
    reuse that private decode instead of decoding the whole bundle again."""
    import threading
    m = observed[2].module
    original = {'tasks': [{'id': 't1', 'tags': ['a']}], 'cards': {'t1': {'detail': {'n': 1}}}, 'n': 1}
    reference = _typed(original)
    decodes = []
    loads = m._json.loads

    def counted(text, *args, **kwargs):
        decodes.append(1)
        return loads(text, *args, **kwargs)

    monkeypatch.setattr(m._json, 'loads', counted)
    packed = m.pack({'tasks': [{'id': 't1', 'tags': ['a']}], 'cards': {'t1': {'detail': {'n': 1}}}, 'n': 1})
    assert type(packed) is m.PackedMap and len(decodes) == 1
    first = m.thaw(packed)
    assert len(decodes) == 1, 'the first whole-bundle consumer decoded the proven text a second time'
    assert _typed(first) == reference
    # The handoff transfers ownership once: later consumers decode the immutable text.
    first['tasks'][0]['tags'].append('mutated')
    first['cards']['t1']['detail']['n'] = 'mutated'
    second = m.thaw(packed)
    assert len(decodes) == 2 and second is not first
    assert _typed(second) == reference and _typed(m.thaw(packed)) == reference
    assert packed == m.freeze(original) and packed['tasks'][0]['tags'] == ('a',)
    # Item access before any thaw must not expose or consume the private decode.
    again = m.pack({'tasks': [{'id': 't1', 'tags': ['a']}], 'cards': {'t1': {'detail': {'n': 1}}}, 'n': 1})
    assert _typed(m.thaw(again['tasks'])) == _typed(original['tasks'])
    assert again == packed and len(again._fresh) == 1
    claimed = m.thaw(again)
    assert again['tasks'][0]['tags'] == ('a',)
    claimed['tasks'].clear()
    assert _typed(m.thaw(again)) == reference
    # Concurrent consumers never share one mutable graph.
    racing = m.pack({'tasks': [{'id': 't1', 'tags': ['a']}], 'cards': {'t1': {'detail': {'n': 1}}}, 'n': 1})
    results, gate = [], threading.Barrier(8)

    def consume():
        gate.wait(10)
        results.append(m.thaw(racing))

    threads = [threading.Thread(target=consume) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(results) == 8 and len({id(value) for value in results}) == 8
    assert len({id(value['tasks']) for value in results}) == 8
    assert all(_typed(value) == reference for value in results)
    with pytest.raises(TypeError):
        racing._fresh = [original]
