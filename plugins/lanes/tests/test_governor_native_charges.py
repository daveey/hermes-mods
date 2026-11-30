"""Native owner accounting is a separate namespace from stock governor coverage."""
from copy import deepcopy
import contextlib
from pathlib import Path

import pytest
import test_projector as helpers
from test_governor_observation import native
from test_governor_task_accounting import _seed, _project

actual_board = helpers.actual_board


class Synthetic:
    name, version = 'lanes-test', 1

    def __init__(self):
        self.revision = 0
        self.partial = False
        self.stop = 'capsule'

    def read(self, conn, *, owner, owner_generation, open_ids):
        assert conn.in_transaction
        assert set(open_ids) <= {r[0] for r in conn.execute('SELECT id FROM tasks')}
        names = ['owner_scope', 'dependencies', 'native-only', 'capsule']
        tasks = {}
        for tid in open_ids:
            stop = self.stop if tid == 'rev1' else 'native-only' if tid == 'rev2' else 'dependencies'
            rules = {n: 'pass' for n in names[:names.index(stop)]}
            rules[stop] = 'stop'
            attribution = ({'kind': 'machinery'} if tid == 'rev1' else
                           {'kind': 'human', 'evidence': {'type': 'human_review', 'ref': 'review-1'}}
                           if tid == 'rev2' else
                           {'kind': 'chain', 'root': 'rev' + tid[-1], 'path': [tid, 'rev' + tid[-1]]})
            if self.partial and tid == 'rev1':
                rules.pop('owner_scope')
            tasks[tid] = dict(rules=rules, attribution=attribution)
        return dict(owner=owner, owner_generation=owner_generation, adapter=self.name,
                    adapter_version=self.version, revision=self.revision,
                    descriptor=dict(version=1, measured=names, presentation_registry=[
                        dict(id=n, phase='admission', order=i) for i, n in enumerate(names)]), tasks=tasks)


@pytest.fixture
def measured(actual_board, monkeypatch):
    pytest.importorskip('hermes_cli.kanban_governor_adapters')
    from hermes_cli import kanban_governor_adapters as adapters, kanban_governor_lanes as source
    api, config = native(actual_board, monkeypatch)
    _seed(config)
    monkeypatch.setattr(adapters, '_ADAPTERS', {})
    adapter = Synthetic()
    adapters.register(config['local'], 'project-owner', adapter)
    prepared = source.prepare(config['local'], board='default')
    snap, _ = _project(api, config, prepared)
    assert snap['idle_total'] == 1 and snap['native_charges']['charges'] == {'capsule': 1}
    return api, config, adapter, snap


def project(api, snaps, cards=None):
    from hermes_cli import kanban_governors as gov
    return api._sibling('governors').project(snaps, cards or [], gov.registry())


def test_complete_native_total_does_not_promote_stock_or_globals(measured):
    api, _, _, snap = measured
    got = project(api, [snap])
    assert got['scope'][0]['accounting_available']
    assert got['scope'][0]['task_accounting_complete']
    assert got['idle_total'] == got['known_idle_total'] == 1
    assert got['native_charges'][0]['charges'] == {'capsule': 1}
    assert got['charged_total'] == 1
    assert not got['available'] and not got['lane_accounting_available']
    assert got['incomplete_lanes'] is None  # must not let view.py's lane-local override certify coverage
    assert all(r['state'] == 'unknown' and r['partial'] and r['cards_charged'] == 0 for r in got['rows'])
    assert snap['globals'] == [] and snap['observation']['globals_observed'] == []
    assert not any('unsupported' in s['reason'] for s in got['stale_sources'])


def test_native_only_id_does_not_trip_stock_unknown_id_veto(measured):
    api, config, adapter, _ = measured
    from hermes_cli import kanban_governor_lanes as source
    adapter.stop = 'native-only'
    snap, got = _project(api, config, source.prepare(config['local'], board='default'))
    assert got['scope'][0]['accounting_available'] and got['idle_total'] == 1
    assert got['native_charges'][0]['charges'] == {'native-only': 1}
    assert all(r['id'] != 'native-only' for r in got['rows'])
    assert not any('unsupported' in r['reason'] for r in got['stale_sources'])


@pytest.mark.parametrize('forge', ['negative', 'bool', 'float', 'sum', 'unknown', 'descriptor', 'missing', 'version', 'observed'])
def test_malformed_native_accounting_is_unavailable_with_reason(measured, forge):
    api, _, _, original = measured
    snap = deepcopy(original)
    if forge in ('negative', 'bool', 'float', 'sum'):
        snap['native_charges']['charges']['capsule'] = {'negative': -1, 'bool': True, 'float': 1.0, 'sum': 2}[forge]
    elif forge == 'unknown':
        snap['native_charges']['charges'] = {'unregistered-native': 1}
    elif forge == 'descriptor':
        del snap['observation']['task_accounting']['owner_scope']['descriptor']
    elif forge == 'missing':
        snap['native_charges'] = None
    elif forge == 'version':
        snap['observation']['task_accounting']['version'] = 99
    else:
        snap['observation']['rule_observations'] = {'dependencies': {'rev1': {'verdict': 'stop'}}}
    got = project(api, [snap])
    assert not got['scope'][0]['accounting_available']
    assert got['scope'][0]['reason']
    assert got['idle_total'] is None and got['known_idle_total'] == 0
    assert got['native_charges'] == [] and got['charged_total'] == 0


def test_partial_and_mixed_scopes_remain_unknown(measured):
    api, config, adapter, snap = measured
    from hermes_cli import kanban_governor_lanes as source
    adapter.partial = True
    partial, _ = _project(api, config, source.prepare(config['local'], board='default'))
    got = project(api, [snap, dict(partial, board='partial')])
    assert got['idle_total'] is None and got['known_idle_total'] == 1
    assert not got['scope'][1]['accounting_available'] and not got['available']


@pytest.mark.parametrize('change', ['revision', 'aba', 'expiry', 'cut', 'owner', 'version', 'native'])
def test_late_invalidation_withdraws_only_observation(measured, monkeypatch, change):
    api, config, adapter, snap = measured
    from hermes_cli import kanban_db_connect as kbc, kanban_governor_observation as obs
    from hermes_cli.kanban_dispatch_owner import set_dispatch_owner
    ordinary = dict(board='default', available=True, stale=False, idle_total=2,
                    governors=[dict(governor='capsule', cards=2, card_ids=['ordinary'])],
                    cards={'ordinary': {'governor': 'capsule'}})
    sibling = dict(ordinary, board='sibling', idle_total=3,
                   governors=[dict(governor='capsule', cards=3, card_ids=['sib'])],
                   cards={'sib': {'governor': 'capsule'}})
    cards = [dict(id=tid, board=board, lane='work', status='review', reason='wait')
             for tid, board in [('ordinary', 'default'), ('sib', 'sibling')]]
    got = project(api, [snap, ordinary, sibling], cards)
    view = dict(governors=got, cards=cards)
    if change == 'revision':
        adapter.revision += 1
    elif change == 'aba':
        adapter.partial = True
        adapter.revision += 1
        adapter.partial = False
        adapter.revision += 1
    elif change == 'expiry':
        monkeypatch.setattr(obs.time, 'time', lambda: snap['observation']['expires_at'] + 1)
    elif change == 'cut':
        with contextlib.closing(kbc.connect(Path(config['local']))) as db:
            db.execute("UPDATE tasks SET status='ready' WHERE id='rev1'")
            db.commit()
    elif change == 'owner':
        set_dispatch_owner(config['local'], 'project-owner')
    elif change == 'version':
        got['scope'][0]['observation']['task_accounting']['version'] = 99
    else:
        got['scope'][0]['native_charges']['charges']['capsule'] = -1
    delivered = api._sibling('governor_observation').deliver(view)
    after = delivered['governors']
    assert not after['scope'][0]['accounting_available']
    assert after['native_charges'] == [] and after['known_idle_total'] == after['charged_total'] == 5
    assert after['idle_total'] is None
    capsule = next(r for r in after['rows'] if r['id'] == 'capsule')
    assert capsule['cards_charged'] == 5 and capsule['state'] == 'on'
    assert delivered['cards'] == cards
    assert got['known_idle_total'] == 6  # immutable cached value


def test_demote_retracts_positive_counters_and_card_annotations(measured):
    api, _, _, snap = measured
    snap = deepcopy(snap)
    # Observation provenance must be withdrawable even if a future producer
    # supplies ordinary positive row/card evidence in addition to native charges.
    snap['governors'][0].update(cards=1, unknown=False, card_ids=['rev1'])
    ident = snap['governors'][0]['governor']
    snap['cards'] = {'rev1': {'governor': ident}}
    cards = [dict(id='rev1', board='default', lane='work', reason='wait', status='review')]
    original = deepcopy(cards)
    got = project(api, [snap], cards)
    assert cards[0]['governor'] == ident
    after = api._sibling('governor_observation').demote(dict(governors=got, cards=cards), {'default': 'changed'})
    assert after['cards'] == original
    assert after['governors']['charged_total'] == after['governors']['known_idle_total'] == 0
    assert all(r['cards_charged'] == 0 for r in after['governors']['rows'])


def test_empty_task0_is_only_task_zero(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch, empty=True)
    from hermes_cli import kanban_governor_lanes as source
    snap, got = _project(api, config, source.prepare(config['local'], board='default'))
    assert got['idle_total'] == 0 and got['scope'][0]['accounting_available']
    assert got['native_charges'] == []
    assert snap['globals'] == [] and snap['observation']['globals_observed'] == []
    assert all(r['state'] == 'unknown' for r in got['rows'])
