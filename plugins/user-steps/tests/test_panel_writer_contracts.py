"""Fast direct custody/selection contracts complement composed remote execution."""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_withdrawal import ROOT, load_module


@pytest.fixture
def modules():
    return {name: load_module('_direct_bound_' + name, ROOT / (name + '.py'))
            for name in ('remote_cards', 'kanban_mirror', 'kanban_overdue')}


@pytest.mark.parametrize('scope', [None, (), ('incarnation',)])
def test_legacy_and_explicit_memo_keys_are_partitioned(modules, tmp_path, scope):
    module = modules['kanban_mirror']
    mirror = SimpleNamespace(store=SimpleNamespace(path=tmp_path/'actions'), memo_scope=scope)
    owner = {'storedSessionId': 'chat'}
    parts = [str(mirror.store.path), owner]
    assert module._local_key(mirror, owner) == module.encoded(parts if scope is None else [scope, *parts])
    assert module._owner_key(mirror, owner) == (module.encoded(owner) if scope is None else module._local_key(mirror, owner))


@pytest.mark.parametrize('explicit', [False, True])
@pytest.mark.parametrize('custom_remote', [False, True])
def test_mirror_keeps_explicit_sources_and_legacy_defaults(modules, tmp_path, monkeypatch, explicit, custom_remote):
    module = modules['kanban_mirror']
    core = SimpleNamespace(kanban_boards={}, _state_db=lambda: tmp_path/'ambient-state')
    store = SimpleNamespace(read_only=True, path=tmp_path/'actions')
    default_remote, supplied_remote = object(), object()
    monkeypatch.setattr(module, '_remote_module', lambda: SimpleNamespace(Remote=lambda mirror: default_remote))
    scope = ('home', 'generation') if explicit else None
    mirror = module.Mirror(core, store,
        state_path=tmp_path/'bound-state' if explicit else None, memo_scope=scope,
        remote_factory=(lambda mirror: supplied_remote) if custom_remote else None)
    assert mirror.remote is (supplied_remote if custom_remote else default_remote)
    assert mirror.memo_scope == (module.encoded(scope) if explicit else None)
    assert mirror._state_db() == tmp_path/('bound-state' if explicit else 'ambient-state')


@pytest.mark.parametrize('release_runs', [None, 0, 5])
def test_overdue_uses_captured_release_allowance_including_zero(modules, monkeypatch, release_runs):
    module = modules['kanban_overdue']
    attention = SimpleNamespace(ATTENTION_KINDS=[],
        annotate=lambda c, rows: [{'triage_entered_at': 100}], overdue=lambda row, **kwargs: True)
    monkeypatch.setattr(module, '_attention', lambda: attention)
    monkeypatch.setattr(module, '_session', lambda *args: ('chat', None))
    monkeypatch.setattr(module, '_hold_reason', lambda *args: ('hold', 'reason'))
    monkeypatch.setattr(module, '_route', lambda *args: ('release', False))
    monkeypatch.setattr(module, '_runs', lambda: 17)
    monkeypatch.setattr(module, 'ask', lambda title, info, no_release, runs: {'runs': runs})
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: (3,)))
    row = {'status': 'triage', 'human_request': None, 'title': 'Task'}
    result = module.snapshot(SimpleNamespace(release_runs=release_runs), conn, row, 'task', {}, now=200)
    assert result['ask'] == {'runs': 17 if release_runs is None else release_runs}


def hydration(modules, cards, *, present=True):
    module = modules['remote_cards']
    owner = {'storedSessionId': 'chat', 'profile': 'named'}
    target = ('peer', 'named', 'default', 'task')
    keys = [target, ('elsewhere', 'named', 'default', 'other')]
    candidates = [(k[0], '/'.join(k[1:])) for k in keys]
    calls = []
    def rows(table, pick):
        assert table == 'tasks'
        chosen = pick(candidates)
        calls.append(chosen)
        assert chosen == [candidates[0]], 'only selected membership may be hydrated'
        return [dict(zip(('gateway', 'profile', 'board', 'id'), target), title='authoritative')] if present else []
    result = module.hydrate_linked_cards(owner, cards, SimpleNamespace(gateway='home', rows=rows))
    return result, calls


def card(**changes):
    return dict({'gateway': 'peer', 'profile': 'named', 'board': 'default', 'id': 'task',
                 'session': 'chat', 'origin_gateway': 'home', 'origin_profile': 'named'}, **changes)


@pytest.mark.parametrize('membership', ['session', 'origin'])
@pytest.mark.parametrize('present', [False, True])
def test_exact_link_hydration_preserves_unknown_members(modules, membership, present):
    member = card(session='chat' if membership == 'session' else 'other',
                  origin_session='chat' if membership == 'origin' else 'other')
    result, calls = hydration(modules, [member], present=present)
    assert len(calls) == 1 and len(result) == 1
    assert result[0]['session'] == 'chat'
    if present:
        assert result[0]['title'] == 'authoritative' and 'stale' not in result[0]
    else:
        assert result[0]['stale'] is True


@pytest.mark.parametrize('changes', [
    {'session': 'foreign', 'origin_session': 'foreign'},
    {'origin_gateway': 'foreign'}, {'origin_profile': 'foreign'}, {'gateway': 'home'}])
def test_unqualified_links_never_query_owner_projection(modules, changes):
    result, calls = hydration(modules, [card(**changes)])
    assert result == [] and calls == []


def test_empty_links_need_no_owner_read(modules):
    assert hydration(modules, []) == ([], [])


def test_partial_membership_is_unavailable_not_departure(modules):
    with pytest.raises(OSError, match='membership partial'):
        hydration(modules, [card(partial_source_unknown=True)])


@pytest.mark.parametrize('field', ['gateway', 'profile', 'board', 'id'])
@pytest.mark.parametrize('bad', ['', 3])
def test_member_coordinates_must_be_nonempty_strings(modules, field, bad):
    with pytest.raises(OSError, match='member identity unavailable'):
        hydration(modules, [card(**{field: bad})])


@pytest.mark.parametrize('bound', [False, True])
@pytest.mark.parametrize('reconcile', [False, True])
def test_panel_requests_selects_exact_writer_or_read_only_presenter(tmp_path, monkeypatch, bound, reconcile):
    api = load_module('_direct_panel_requests_api', ROOT/'dashboard/plugin_api.py')
    path = tmp_path/'existing'
    path.touch()
    calls = []
    owner = {'storedSessionId': 'chat'}
    def producer(kind):
        return SimpleNamespace(reconcile=lambda own, **kwargs: calls.append(('reconcile', kind, own, kwargs)),
            views=lambda owners, **kwargs: calls.append(('views', kind, owners)) or [kind])
    core = SimpleNamespace(ActionStore=lambda **kwargs: SimpleNamespace(path=path))
    mirror = SimpleNamespace(Mirror=lambda *args: producer('legacy'))
    factory = SimpleNamespace(create=lambda *args, **kwargs: producer('bound'))
    monkeypatch.setattr(api, '_load', lambda name: {'core': core, 'kanban_mirror': mirror, 'bound_mirror': factory}[name])
    monkeypatch.setattr(api, 'panel_owners', lambda *args, **kwargs: [owner])
    monkeypatch.setattr(api, '_panel_presenter', lambda *args, **kwargs: producer('presenter'))
    kind = 'bound' if bound and reconcile else 'legacy' if reconcile else 'presenter'
    assert api.panel_requests(tmp_path, 'chat', [], bound=bound, reconcile=reconcile) == [kind]
    assert calls == ([('reconcile', kind, owner, {'strict': True} if bound else {})] if reconcile else []) + [('views', kind, [owner])]


@pytest.mark.parametrize('bound', [False, True])
def test_panel_source_reconcile_chooses_correct_writer(tmp_path, monkeypatch, bound):
    api = load_module('_direct_panel_reconcile_api', ROOT/'dashboard/plugin_api.py')
    calls = []
    def producer(kind):
        return SimpleNamespace(reconcile_panel=lambda own: calls.append(kind), panel_remote_unchanged=True)
    core = SimpleNamespace(ActionStore=lambda **kwargs: object(), ActionError=ValueError)
    mirror = SimpleNamespace(_stage=lambda *args: nullcontext(), Mirror=lambda *args: producer('legacy'))
    factory = SimpleNamespace(create=lambda *args, **kwargs: producer('bound'))
    monkeypatch.setattr(api, '_load', lambda name: {'core': core, 'kanban_mirror': mirror, 'bound_mirror': factory}[name])
    monkeypatch.setattr(api, 'panel_owners', lambda *args, **kwargs: [{'storedSessionId': 'chat'}])
    result = api._panel_reconcile(tmp_path, 'chat', [], bound=bound)
    assert result == [] and result.unchanged is True
    assert calls == ['bound' if bound else 'legacy']
