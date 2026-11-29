"""Real core observations compose with the lanes scope and serving projector."""
import contextlib
from types import SimpleNamespace
from pathlib import Path

import pytest
import test_projector as helpers

actual_board = helpers.actual_board


def native(actual_board, monkeypatch, *, empty=False):
    obs = pytest.importorskip('hermes_cli.kanban_governor_observation')
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli.kanban_dispatch_owner import set_dispatch_owner
    api, config = actual_board
    with contextlib.closing(kbc.connect(Path(config['local']))) as db:
        db.execute("UPDATE kanban_sync_state SET mode='off'")
        db.execute("UPDATE tasks SET status=?,assignee='owner-worker'", ('archived' if empty else 'review',))
        db.commit()
    set_dispatch_owner(config['local'], 'project-owner')
    config.update(mode='off', fleet=None)

    @contextlib.contextmanager
    def transport(hub):
        yield SimpleNamespace(ident=SimpleNamespace(gateway='fixture-gateway'))

    monkeypatch.setattr(obs, '_transport', transport)
    return api, config


@pytest.mark.parametrize('empty', [False, True])
def test_real_core_lanes_view_qualification(actual_board, monkeypatch, empty):
    api, config = native(actual_board, monkeypatch, empty=empty)
    from hermes_cli import kanban_governor_lanes as source, kanban_governors as gov
    from hermes_cli.kanban_lanes_sources import presentation
    prepared = gov.observe_scope(config['local'], board='default')
    with helpers.module('projector').readers(config['local'], None, 'off') as (db, fleet):
        qualified = source.in_view(db, presentation(db, fleet), prepared, board='default')
        projected = api._sibling('governors').project([qualified], [], gov.registry())
        coverage = projected['scope'][0]['observation']
        assert coverage['open_count'] == (0 if empty else 1)
        assert coverage['binding']['dispatch_owner'] == 'project-owner'
        assert projected['idle_total'] == (0 if empty else None)
        if not empty:
            assert coverage['rule_observations'] == {'unassigned': {'t_fixture': {'verdict': 'pass'}}}
        assert all(row['state'] == 'unknown' for row in projected['rows'])
        assert coverage['globals_observed'] == [] and 'tick_at' not in coverage
    source.revalidate(prepared, board='default')


def test_mixed_fleet_missing_coverage_stays_unknown(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch, empty=True)
    from hermes_cli import kanban_governor_lanes as source, kanban_governors as gov
    from hermes_cli.kanban_lanes_sources import presentation
    prepared = gov.observe_scope(config['local'], board='default')
    with helpers.module('projector').readers(config['local'], None, 'off') as (db, fleet):
        qualified = source.in_view(db, presentation(db, fleet), prepared, board='default')
    projected = api._sibling('governors').project([
        qualified, dict(board='missing-owner', available=False, stale=True, governors=[])], [], gov.registry())
    assert projected['idle_total'] is None and projected['available'] is False
    assert all(row['state'] == 'unknown' for row in projected['rows'])
    assert projected['scope'][0]['observation']['task_charges'] == 0


def test_actual_serving_child_prepares_and_revalidates_observation(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    # No HTTP fixture here: a native canonical board must not contact the Hub.
    prefix = ("from hermes_cli import kanban_sync_client as sc; "
              "sc.load_identity = lambda: sc.Identity('http://127.0.0.1:9','fixture-only','fixture-gateway'); "
              "sc.Hub._call = lambda *a, **k: (_ for _ in ()).throw(AssertionError('unexpected HTTP')); ")
    child = helpers.start_process(api, config, prefix=prefix)
    try:
        reply = helpers.project(api, child, config)
        coverage = reply['view']['governors']['scope'][0]['observation']
        assert coverage['kind'] == 'observed_open_work'
        assert coverage['rule_observations']['unassigned']['t_fixture']['verdict'] == 'pass'
        assert coverage['binding']['dispatch_owner'] == 'project-owner'
    finally:
        child.close()


@pytest.mark.parametrize('mode', ['primary', 'shadow'])
def test_real_selected_replica_observations(actual_board, monkeypatch, mode):
    source = pytest.importorskip('hermes_cli.kanban_governor_lanes')
    from hermes_cli import kanban_db_connect as kbc
    from hermes_cli.kanban_dispatch_owner import set_dispatch_owner
    from hermes_cli.kanban_lanes_sources import presentation
    from hermes_cli import kanban_governor_observation as obs
    api, config = actual_board
    for path in (config['local'], config['fleet']):
        with contextlib.closing(kbc.connect(Path(path))) as db:
            db.execute('UPDATE tasks SET status=\'review\',assignee=\'worker\'')
            db.execute('DELETE FROM kanban_sync_outbox')
            db.execute('UPDATE kanban_sync_state SET board_id=\'default\',gateway_id=\'fixture-gateway\',mode=?,cursor=10,applying=0', (mode,))
            db.commit()
    set_dispatch_owner(config['local'], 'project-owner')
    config['mode'] = mode

    class Hub:
        ident = SimpleNamespace(gateway='fixture-gateway')
        head = 10
        def _call(self, *args):
            return dict(board_incarnation='canonical-fixture', gateway_principal='reader')
        def snapshot_page(self, board, table, after=''):
            return dict(table='tasks', head=self.head, more=False, next='', rows=[
                dict(id='t_fixture',uid='t_fixture',status='review',assignee='worker',version=1)])
        def changes(self, *args, **kwargs):
            return dict(head=self.head,next=self.head,more=False,changes=[])
    hub = Hub()
    @contextlib.contextmanager
    def transport(_):
        yield hub
    monkeypatch.setattr(obs, '_transport', transport)
    prepared = source.prepare(config['local'], board='default')
    with helpers.module('projector').readers(config['local'], config['fleet'], mode) as (local, fleet):
        result = source.in_view(local, presentation(local, fleet), prepared, board='default')
    assert result['observation']['rule_observations']['unassigned']['t_fixture']['verdict'] == 'pass'
    source.revalidate(prepared, board='default')
    hub.head += 1  # Remote ABA without local replication must invalidate delivery.
    with pytest.raises(ValueError):
        source.revalidate(prepared, board='default')


@pytest.mark.parametrize('invalidation', ['owner_aba', 'work_aba', 'expiry'])
def test_cached_delivery_revalidates_and_demotes_invalid_scope(actual_board, monkeypatch, invalidation):
    api, config = native(actual_board, monkeypatch, empty=True)
    from hermes_cli import kanban_governor_lanes as source, kanban_governors as gov
    from hermes_cli.kanban_dispatch_owner import set_dispatch_owner
    from hermes_cli.kanban_lanes_sources import presentation
    prepared = source.prepare(config['local'], board='default')
    with helpers.module('projector').readers(config['local'], None, 'off') as (db, fleet):
        receipt = source.in_view(db, presentation(db, fleet), prepared, board='default')
    view = {'governors': api._sibling('governors').project([receipt], [], gov.registry())}
    cache = api._make_shared_views()
    monkeypatch.setattr(api, '_shared_views', lambda: cache)
    monkeypatch.setattr(api, '_lane_view', lambda *a: view)
    monkeypatch.setattr(api, '_delivery_view', lambda *a: view)
    assert api.lane_view()['governors']['scope'][0]['available']
    if invalidation == 'owner_aba':
        set_dispatch_owner(config['local'], 'other-owner')
        set_dispatch_owner(config['local'], 'project-owner')
    elif invalidation == 'work_aba':
        from hermes_cli import kanban_db_connect as kbc
        with contextlib.closing(kbc.connect(Path(config['local']))) as db:
            db.execute("UPDATE tasks SET status='ready'")
            db.execute("UPDATE tasks SET status='archived'")
            db.commit()
    else:
        from hermes_cli import kanban_governor_observation as obs
        real_consume = obs.consume
        monkeypatch.setattr(obs, 'consume', lambda *a, **kw: real_consume(
            *a, **kw, now=prepared.document['expires_at'] + 1))
    for result in (api.lane_view(), api.rest_view(6., '6h', False)):
        assert not result['governors']['scope'][0]['available']
        assert not result['governors']['scope'][0]['accounting_available']
        assert result['governors']['idle_total'] is None
    assert view['governors']['scope'][0]['available']  # Cache itself is immutable.


def test_fresh_serving_receipt_not_replaced(actual_board, monkeypatch):
    api, _ = native(actual_board, monkeypatch)
    from hermes_cli import kanban_governor_lanes as source
    monkeypatch.setattr(source, 'prepare', lambda *a, **k: pytest.fail('fresh serving receipt was replaced'))
    states = api._sibling('governor_observation').prepare(
        lambda **kwargs: dict(available=True, stale=False, phase='complete'))
    assert states == {}


@pytest.mark.parametrize('cold_registry', [False, True])
@pytest.mark.parametrize('mode', ['off', 'shadow', 'primary'])
@pytest.mark.parametrize('empty', [False, True])
def test_sibling_observation_qualifies_sync_and_serving_child(actual_board, monkeypatch, mode, empty, cold_registry):
    """A non-default owner board must use the same native cut as its observer."""
    pytest.importorskip('hermes_cli.kanban_governor_observation')
    from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    from hermes_cli import kanban_governor_observation as obs
    from hermes_cli.kanban_dispatch_owner import set_dispatch_owner
    api, config = native(actual_board, monkeypatch)
    kb.create_board('sibling')
    path = kb.board_own_db_path('sibling')
    replica = Path(config['home']) / 'kanban' / 'sync-shadow' / 'sibling.db'
    replica.parent.mkdir(parents=True, exist_ok=True)
    status = 'archived' if empty else 'review'
    for target in (path, replica):
        with contextlib.closing(kbc.connect(target)) as db:
            db.execute("UPDATE kanban_sync_state SET board_id='sibling',gateway_id='fixture-gateway',mode=?,cursor=10,applying=0", (mode,))
            db.execute("INSERT INTO tasks(id,title,status,assignee,created_at,tenant,sync_version) VALUES('t_sibling','sibling',?,'owner-worker',100,'work',1)", (status,))
            db.execute('DELETE FROM kanban_sync_outbox')
            db.commit()
    set_dispatch_owner(path, 'sibling-owner')
    # The native sibling deliberately has an existing stale shadow cache: mode
    # off must not select it. Synced siblings must lifecycle-bind that replica.
    child_transport = f'''
from types import SimpleNamespace
from contextlib import nullcontext
from hermes_cli import kanban_governor_observation as obs
class FixtureHub:
    ident = SimpleNamespace(gateway='fixture-gateway')
    def _call(self, *args):
        return dict(board_incarnation='canonical-sibling', gateway_principal='reader')
    def snapshot_page(self, board, table, after=''):
        return dict(table='tasks',head=10,more=False,next='',rows=[dict(id='t_sibling',uid='t_sibling',status={status!r},assignee='owner-worker',version=1)])
    def changes(self, *args, **kwargs):
        return dict(head=10,next=10,more=False,changes=[])
obs._transport = lambda _: nullcontext(FixtureHub())
'''
    namespace = {}
    exec(compile(child_transport.rsplit('obs._transport', 1)[0], '<fixture-transport>', 'exec'), namespace)
    monkeypatch.setattr(obs, '_transport', lambda _: contextlib.nullcontext(namespace['FixtureHub']()))
    if cold_registry:
        from hermes_cli import kanban_db_sync as sync
        monkeypatch.setattr(sync, '_SYNCED_PATHS', set())
        # An isolated/non-serving board can retain a canonical shadow cut while
        # not selected for dispatch sync. Presentation must not register it.
        selected = sync.board_selected
        monkeypatch.setattr(sync, 'board_selected', lambda name: name != str(path) and selected(name))
        child_transport += f'''\nfrom hermes_cli import kanban_db_sync as sync
sync._SYNCED_PATHS.clear()
_selected = sync.board_selected
sync.board_selected = lambda name: name != {str(path)!r} and _selected(name)
'''
    def verify(view):
        scopes = {row['board']: row for row in view['governors']['scope']}
        row = scopes['sibling']
        assert row['available'], str(row)
        observation = row['observation']
        assert observation['open_count'] == (0 if empty else 1)
        assert observation['kind'] == ('no_open_work' if empty else 'observed_open_work')
        assert observation['globals_observed'] == []
        assert observation['task_charges'] == (0 if empty else None)
        assert observation['binding']['dispatch_owner'] == 'sibling-owner'
        assert observation['binding']['selected_source']['path'] == str(replica if mode != 'off' else path)
        assert observation['rule_observations'] == ({} if empty else {'unassigned': {'t_sibling': {'verdict': 'pass'}}})
        assert view['totals']['open'] == (1 if empty else 2)
    views = api._current_view(api.core(), 6., '6h', False, variants=True)
    for view in views.values():
        verify(view)
    child = helpers.start_process(api, config, prefix=child_transport)
    try:
        reply = helpers.project(api, child, config)
        for view in [reply['view'], *reply['views'].values()]:
            verify(view)
    finally:
        child.close()
