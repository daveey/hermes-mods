"""Exact typed owner discovery with real profile stores and authenticated CP GETs."""
from pathlib import Path
import gc
import pytest
from sr_helpers import load, PLUGIN

pytest.importorskip('persistence_assembly')
from persistence import SessionId
from persistence.conversation.sessions import NewSession, SessionLineageKind, SessionQuery, SessionWindow
from persistence_assembly import open_persistence, profile_scope
from test_canonical_sources import wire, card, NOW

C = load('_sr_canonical_profile_scope', PLUGIN / 'canonical_sources.py')


@pytest.fixture
def store(tmp_path, monkeypatch):
    home = tmp_path / 'profile'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_PERSISTENCE_PROVIDER', 'sqlite')
    # The test runner also fences CP to dead loopback; only wire() supplies a client.
    (home / 'config.yaml').write_text('persistence:\n  provider: sqlite\n')
    with open_persistence(profile_scope(home=home), eager=True) as writer:
        yield home, writer


def create(writer, sid='owned', **kwargs):
    writer.sessions.create(NewSession(SessionId(sid), 'cli', **kwargs))
    return sid


def test_exact_owner_and_context_lifetime_without_session_listing(store, monkeypatch):
    home, writer = store
    create(writer)
    # No global listing, local board, or legacy SQL fallback is involved.
    with wire() as (client, requests):
        with C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
            assert len(src.load()) == 1
            gc.collect()
            assert src.detail('t_owned').owning_session_id == 'owned'
            assert src.complete and not src.errors
        assert not src.complete and src.detail('t_owned') is None
        assert [x[1] for x in requests] == ['/v1/cards', '/v1/cards/t_owned']


@pytest.mark.parametrize('state', ['missing', 'foreign', 'archived', 'hidden', 'repair', 'routed_repair'])
def test_scope_exclusions_never_mint_card_authority(store, state):
    home, writer = store
    if state != 'missing':
        create(writer, profile_name='another-profile' if state == 'foreign' else None)
        if state == 'archived': writer.sessions.set_archived(SessionId('owned'), True)
        if state == 'hidden': writer.sessions.set_hidden(SessionId('owned'), True)
        if state in ('repair', 'routed_repair'):
            writer.sessions.set_title(SessionId('owned'), 'Session repair' + (' (routed)' if state == 'routed_repair' else ''))
    with wire() as (client, requests), C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
        assert src.load() == () and src.complete
        assert src.detail('t_owned') is None
        assert len(requests) == 1


def test_exact_compression_root_owner_is_not_lost_to_listing_projection(store):
    home, writer = store
    create(writer)
    writer.sessions.end(SessionId('owned'), 'compression')
    create(writer, 'tip', parent_session_id=SessionId('owned'))
    listing = writer.sessions.list_sessions(SessionQuery(), SessionWindow(100))
    assert 'owned' not in {str(e.session.session_id) for e in listing}
    # An explicit all-segment listing can include the old segment, but default
    # projected listings cannot be used as a complete owner identity oracle.
    all_segments = writer.sessions.list_sessions(SessionQuery(include_children=True, project_compression_tips=False), SessionWindow(100))
    assert 'owned' in {str(e.session.session_id) for e in all_segments}
    with wire() as (client, _), C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
        assert src.load()[0].owning_session_id == 'owned'
        assert src.detail('t_owned') is not None


@pytest.mark.parametrize('mutation', ['archive', 'hide', 'delete'])
def test_detail_rechecks_current_owner_not_inventory_cache(store, mutation):
    home, writer = store
    create(writer)
    with wire() as (client, requests), C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
        assert src.load()
        if mutation == 'archive': writer.sessions.set_archived(SessionId('owned'), True)
        if mutation == 'hide': writer.sessions.set_hidden(SessionId('owned'), True)
        if mutation == 'delete': writer.sessions.delete(SessionId('owned'), media_root=str(home))
        assert src.detail('t_owned') is None and src.errors
        assert len(requests) == 2


def test_missing_profile_never_creates_or_reports_success(tmp_path):
    home = tmp_path / 'absent'
    with wire(rows=[]) as (client, requests):
        with pytest.raises(Exception):
            with C.open_canonical_sources(home, client=client) as src:
                src.load()
        assert not home.exists() and requests == []


def test_explicit_sqlite_file_cannot_override_selected_provider(store):
    home, _ = store
    with pytest.raises(C.SourceUnavailable, match='profile home'):
        with C.open_canonical_sources(home / 'state.db'):
            pytest.fail('must reject before opening client')


def test_shared_aurora_profile_does_not_prove_gateway_local_custody(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    with wire() as (client, requests):
        with pytest.raises(C.SourceUnavailable, match='gateway-local custody'):
            with C.open_canonical_sources(tmp_path, client=client):
                pytest.fail('shared profile is not gateway-local authority')
        assert requests == [] and not (tmp_path / 'state.db').exists()


def test_default_entry_uses_real_readonly_profile_and_configured_cp_client(store, monkeypatch):
    from test_current_scan import clock, S
    from hermes_cli import control_plane as cp
    home, writer = store
    create(writer)
    row, d = clock()
    with wire([row], d) as (client, requests):
        for key in (*cp.URL_ENVS, *cp.TOKEN_ENVS):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv('REPAIR_FIXTURE_CP_TOKEN', 'fixture-token')
        config = home / 'config.yaml'
        config.write_text('persistence:\n  provider: sqlite\ncontrol_plane:\n  url: ' + client.base_url + '\n  token_env: REPAIR_FIXTURE_CP_TOKEN\n')
        before = config.read_bytes()
        monkeypatch.setattr(S, 'Sources', lambda *a, **k: pytest.fail('legacy source opened'))
        result = S.current_scan(rules=['BS-overdue-wake'], now=NOW)
        assert not result['error_count'] and len(result['findings']) == 1
        assert config.read_bytes() == before
        assert len(requests) == 2 and all(r[3] == 'Bearer fixture-token' for r in requests)
        assert not (home / 'kanban.db').exists()


def test_saved_repair_chat_id_stays_excluded_after_title_change(store):
    home, writer = store
    create(writer)
    writer.sessions.set_title(SessionId('owned'), 'Renamed operator chat')
    marker = home / 'session-repair' / 'chat.json'
    marker.parent.mkdir()
    marker.write_text('{"session":"owned"}')
    with wire() as (client, requests), C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
        assert src.load() == () and src.complete
        assert len(requests) == 1


@pytest.mark.parametrize('raw', ['broken-json', '{}', '{"session":false}'])
def test_malformed_repair_chat_exclusion_refuses_even_empty_cp_inventory(store, raw):
    home, _ = store
    marker = home / 'session-repair' / 'chat.json'
    marker.parent.mkdir()
    marker.write_text(raw)
    with wire(rows=[]) as (client, requests):
        with pytest.raises(C.SourceUnavailable):
            with C.open_canonical_sources(home, client=client):
                pytest.fail('malformed scope is not an empty successful scan')
        assert requests == []


def test_detail_rechecks_new_repair_chat_exclusion(store):
    home, writer = store
    create(writer)
    with wire() as (client, _), C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
        assert src.load()
        marker = home / 'session-repair' / 'chat.json'
        marker.parent.mkdir()
        marker.write_text('{"session":"owned"}')
        assert src.detail('t_owned') is None and src.errors


def test_owner_read_failure_clears_partial_inventory(store, monkeypatch):
    home, writer = store
    create(writer)
    with wire() as (client, _):
        with C.CanonicalSources(client=client, clock=lambda: NOW,
                owner_verifier=lambda _: (_ for _ in ()).throw(OSError('unavailable'))) as src:
            assert src.load() == () and not src.complete
            assert 'custody unavailable' in src.errors[0]['error']


@pytest.mark.parametrize('budget,expected', [(1, False), (2, False), (3, True)])
def test_real_typed_owner_checks_are_bounded_across_inventory_and_detail(store, budget, expected):
    home, writer = store
    create(writer)
    with wire() as (client, requests), C.open_canonical_sources(home, client=client,
            clock=lambda: NOW, owner_check_budget=budget) as src:
        rows = src.load()
        observed = src.detail('t_owned')
        assert bool(observed) is expected
        assert src._owner_checks == budget
        if expected:
            assert rows and src.complete and not src.errors
        else:
            assert not src.complete and src.errors
            assert any('read budget exhausted' in e['error'] for e in src.errors)
        assert len(requests) == (1 if budget == 1 else 2)
    assert writer.sessions.get('owned') is not None
