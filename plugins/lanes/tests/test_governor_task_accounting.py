"""Owner-scope task accounting through real core + the lanes read scope/projector.

Rules and globals stay unknown; only exhaustive, independently re-verified TASK
accounting may make the scope's idle total available."""
import contextlib
from pathlib import Path

import pytest
import test_projector as helpers
from test_governor_observation import native

actual_board = helpers.actual_board


def _seed(config, extra=()):
    """askeve-shaped native owner scope: 2 review, 2 todo (review parents), done/archived."""
    from hermes_cli import kanban_db_connect as kbc
    with contextlib.closing(kbc.connect(Path(config['local']))) as db:
        db.execute('DELETE FROM tasks')
        rows = [('arch', 'archived', 'worker'), ('done1', 'done', 'worker'), ('rev1', 'review', 'reviewer'),
                ('rev2', 'review', 'reviewer'), ('todo1', 'todo', 'builder'), ('todo2', 'todo', 'builder'), *extra]
        for tid, status, assignee in rows:
            db.execute('INSERT INTO tasks(id,title,status,assignee,created_at,tenant,sync_version) '
                       "VALUES(?,?,?,?,100,'work',NULL)", (tid, tid, status, assignee))
        db.execute('INSERT INTO task_links(parent_id,child_id) VALUES(?,?)', ('rev1', 'todo1'))
        db.execute('INSERT INTO task_links(parent_id,child_id) VALUES(?,?)', ('rev2', 'todo2'))
        db.commit()


def _serving(config, state='unavailable'):
    from hermes_cli.kanban_dispatch_owner import owner_binding
    binding = owner_binding(Path(config['local']))
    return dict(state=state, board='default', owner=binding['dispatch_owner'],
                owner_generation=binding['owner_generation'], tick_at=None)


def _project(api, config, prepared):
    from hermes_cli import kanban_governor_lanes as source, kanban_governors as gov
    from hermes_cli.kanban_lanes_sources import presentation
    with helpers.module('projector').readers(config['local'], None, 'off') as (db, fleet):
        qualified = source.in_view(db, presentation(db, fleet), prepared, board='default')
    return qualified, api._sibling('governors').project([qualified], [], gov.registry())


def test_receipt_absence_does_not_classify_owner_work(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    _seed(config)
    from hermes_cli import kanban_governors as gov
    prepared = gov.observe_scope(config['local'], board='default', serving=_serving(config))
    qualified, projected = _project(api, config, prepared)
    assert not qualified['task_accounting_complete'] and qualified['idle_total'] is None
    assert projected['idle_total'] is None and projected['available'] is False
    assert projected['scope'][0]['accounting_available'] is False
    assert all(row['state'] == 'unknown' and row['cards_charged'] == 0 for row in projected['rows'])
    doc = projected['scope'][0]['observation']
    assert doc['globals_observed'] == [] and doc['task_charges'] is None and 'tick_at' not in doc
    assert set(doc['rule_observations']) == {'unassigned'}


def test_complete_partition_without_rule_charges_cannot_bypass_balance(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    _seed(config)
    from hermes_cli import kanban_governors as gov, kanban_governor_accounting as accounting
    prepared = gov.observe_scope(config['local'], board='default', serving=_serving(config))
    qualified, _ = _project(api, config, prepared)
    # Model the legacy producer's internally balanced partition, independently
    # of current core correctly declining to manufacture owner-rule evidence.
    doc = dict(qualified['observation'])
    held = dict(doc['task_accounting'])
    classes = {'rev1': 'owner_receipt_absent', 'rev2': 'owner_receipt_absent',
               'todo1': 'dependencies', 'todo2': 'dependencies'}
    held.update(classes=classes, counts={'dependencies': 2, 'owner_receipt_absent': 2},
                complete=True, unclassified=[], machinery_total=4)
    assert not accounting.verify(list(classes), held, observed=doc['rule_observations'], idle_total=4)
    doc['task_accounting'] = held
    forged = dict(qualified, observation=doc, idle_total=4, task_charges=4,
                  task_accounting_complete=True, idle_total_basis='owner_scope_task_accounting')
    projected = api._sibling('governors').project([forged], [], gov.registry())
    assert projected['charged_total'] == 0 and projected['held_total'] == 0
    assert not projected['available'] and not projected['lane_accounting_available']
    assert not projected['scope'][0]['accounting_available'] and projected['idle_total'] is None
    assert all(row['state'] == 'unknown' for row in projected['rows'])


def test_unmeasured_open_task_keeps_total_unknown(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    _seed(config, extra=[('run1', 'running', 'worker')])
    from hermes_cli import kanban_governors as gov
    prepared = gov.observe_scope(config['local'], board='default', serving=_serving(config))
    qualified, projected = _project(api, config, prepared)
    assert not qualified['task_accounting_complete'] and qualified['idle_total'] is None
    assert projected['idle_total'] is None and projected['scope'][0]['accounting_available'] is False


def test_no_serving_evidence_means_review_rows_stay_unknown(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    _seed(config)
    from hermes_cli import kanban_governors as gov
    prepared = gov.observe_scope(config['local'], board='default')
    qualified, projected = _project(api, config, prepared)
    assert qualified['idle_total'] is None and projected['idle_total'] is None


@pytest.mark.parametrize('forge', ['total', 'basis', 'classes'])
def test_projector_reverifies_internally_inconsistent_task_accounting(actual_board, monkeypatch, forge):
    api, config = native(actual_board, monkeypatch)
    _seed(config, extra=[('run1', 'running', 'worker')])
    from hermes_cli import kanban_governors as gov
    prepared = gov.observe_scope(config['local'], board='default', serving=_serving(config))
    qualified, _ = _project(api, config, prepared)
    forged = dict(qualified, observation=dict(qualified['observation']))
    ta = dict(forged['observation']['task_accounting'])
    forged['observation']['task_accounting'] = ta
    if forge == 'classes':  # complete flag without classifying the running task
        ta.update(complete=True, unclassified=[], machinery_total=4)
        forged.update(idle_total=4, task_accounting_complete=True, idle_total_basis='owner_scope_task_accounting')
    elif forge == 'total':
        forged.update(idle_total=4, task_accounting_complete=True, idle_total_basis='owner_scope_task_accounting')
    else:
        forged.update(idle_total=5, task_accounting_complete=True, idle_total_basis=None)
    projected = api._sibling('governors').project([forged], [], gov.registry())
    assert projected['idle_total'] is None and projected['scope'][0]['accounting_available'] is False


def test_source_rederivation_rejects_consistent_forged_cached_partition(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    _seed(config, extra=[('run1', 'running', 'worker')])
    from hermes_cli import kanban_governors as gov
    observer = api._sibling('governor_observation')
    read = lambda *, conn=None, path=None, board=None: dict(available=False, stale=True, governors=[])  # noqa: E731
    states = observer.prepare(read)
    qualified, _ = _project(api, config, states['default']['prepared'])
    forged = {**qualified, 'observation': dict(qualified['observation'])}
    ta = dict(forged['observation']['task_accounting'])
    ta.update(classes={**ta['classes'], 'run1': 'dependencies',
                       'rev1': 'owner_receipt_absent', 'rev2': 'owner_receipt_absent'},
              complete=True, unclassified=[],
              counts={'dependencies': 3, 'owner_receipt_absent': 2}, machinery_total=5)
    forged['observation']['task_accounting'] = ta
    forged.update(idle_total=5, task_accounting_complete=True, idle_total_basis='owner_scope_task_accounting')
    projected = api._sibling('governors').project([forged], [], gov.registry())
    assert projected['idle_total'] is None  # unsupported classes cannot bypass actual charge balance
    from hermes_cli import kanban_governor_accounting as accounting
    assert not accounting.verify(list(ta['classes']), ta, observed=forged['observation']['rule_observations'], idle_total=5)
    # Exercise the cached-delivery boundary independently of projection's own
    # refusal: a fabricated previously-available cached view must be demoted.
    projected.update(available=True, lane_accounting_available=True, idle_total=5)
    delivered = observer.deliver({'governors': projected}, read)['governors']
    assert delivered['idle_total'] is None and delivered['available'] is False
    assert not delivered['scope'][0]['available']
    assert projected['available'] is True  # cached input preserved


def test_partial_dependency_observation_does_not_bind_receipt_as_rule_evidence(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    _seed(config)
    observer = api._sibling('governor_observation')
    receipt = dict(available=False, stale=True, reason='no dispatcher snapshot', governors=[])
    reads = []

    def read_snapshot(*, conn=None, path=None, board=None):
        reads.append(board)
        return dict(receipt)

    states = observer.prepare(read_snapshot)
    prepared = states['default']['prepared']
    held = prepared.document['task_accounting']
    assert 'serving' not in held and held['complete'] is False
    assert held['machinery_total'] is None
    assert observer.revalidate(states) == {}
    receipt.update(available=True, stale=True, tick_at=1234.5)  # now a stale receipt, not absent
    assert observer.revalidate(states) == {}  # telemetry is not an input to dependency predicates
    receipt.update(available=True, stale=False)  # fresh serving owner: no class survives
    assert observer.revalidate(states) == {}


def test_cached_partial_accounting_stays_unknown_despite_receipt_changes(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    _seed(config)
    from hermes_cli import kanban_governors as gov
    observer = api._sibling('governor_observation')
    receipt = dict(available=False, stale=True, governors=[])
    read = lambda *, conn=None, path=None, board=None: dict(receipt)  # noqa: E731
    states = observer.prepare(read)
    qualified, projected = _project(api, config, states['default']['prepared'])
    view = {'governors': projected}
    assert observer.deliver(view, read)['governors']['idle_total'] is None
    assert observer.deliver(view, None)['governors']['idle_total'] is None
    receipt.update(available=True, stale=True, tick_at=9.0)
    assert observer.deliver(view, read)['governors']['idle_total'] is None
    assert gov.registry()  # ordinary registry untouched
