"""SourcePart construction validates each shared key instance once per part.

Structural cost invariant, never a wall-clock threshold. A strict external
capture holds the same Membership instances in `memberships` and every chat's
`scope_memberships`; each field previously ran its own validation traversal.
"""
import pytest

from test_snapshot_store import load_snapshot


def _part(m, members, scoped, scope_keys):
    source = m.SourceKey('gateway', 'default', 'default', 'local', '/example/board.db')
    receipt = m.Receipt(source, m.SourceVersion('epoch', 0, 1), None, None, None,
                        m.Coverage('c', {}, frozenset(), frozenset()), 1, 1, 1, 2, 'token')
    return m.SourcePart(receipt, memberships=members, scope_memberships=scoped, scope_keys=scope_keys)


def _count_walks(m, monkeypatch, targets):
    seen, detached = [], m._detached

    def counted(value, validated=None):
        if any(value is target for target in targets) and (validated is None or id(value) not in validated):
            seen.append(value)
        return detached(value, validated)

    monkeypatch.setattr(m, '_detached', counted)
    return seen


def test_shared_memberships_are_validated_once_per_part(monkeypatch):
    m = load_snapshot()
    keys = [m.CardKey('gateway', 'default', 'default', f't{n}') for n in range(50)]
    chats = [f'S{n}' for n in range(6)]
    members = {chat: tuple(m.Membership(key, chat, 'shepherd') for key in keys) for chat in chats}
    every = tuple(member for chat in chats for member in members[chat])
    seen = _count_walks(m, monkeypatch, every)
    part = _part(m, every, {chat: members[chat] for chat in chats}, {chat: frozenset(keys) for chat in chats})
    assert len(seen) == len(every), f'{len(seen)} validation walks for {len(every)} shared memberships'
    # Same owned instances, unchanged values.
    assert part.memberships == every and all(a is b for a, b in zip(part.memberships, every))
    assert all(part.scope_memberships[chat][0] is members[chat][0] for chat in chats)
    # The next construction is a new traversal: nothing is trusted across parts.
    _part(m, every, {}, {})
    assert len(seen) == 2 * len(every)


def test_mutable_content_is_still_rejected_in_any_field():
    m = load_snapshot()
    key = m.CardKey('gateway', 'default', 'default', 'one')
    good = m.Membership(key, 'S0', 'created')
    bad = m.Membership(key, 'S0', 'created')
    object.__setattr__(bad, 'binding_coordinates', [('origin', 'mutable')])  # aliased after construction
    for members, scoped in (((good, bad), {'S0': (good,)}), ((good,), {'S0': (good, bad)}),
                            ((bad,), {'S0': (bad,)})):
        try:
            _part(m, members, scoped, {})
        except TypeError as exc:
            assert 'mutable' in str(exc) or 'not a detached' in str(exc)
        else:
            pytest.fail('mutable membership content was accepted')
