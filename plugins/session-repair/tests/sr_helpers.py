"""Shared test setup: a temp HERMES_HOME with one board built by core's kanban_db, and a scanner over it."""
import importlib.util
import sys
import time
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def fixtures():
    return load('_sr_fixtures', PLUGIN / 'tests' / 'fixtures' / 'patterns.py')


def current_wire_scan(rows, details, rules, *, now, owners=('owned',), failures=None):
    """Explicit current CP fixtures; never translate legacy SQLite rows.

    Inventory and detail objects are independent so changing one crosses the
    real acquisition equality fence. The actual core authenticated client is
    exercised through the disposable GET-only server.
    """
    import copy
    from test_canonical_sources import C, wire
    scan = load('_sr_current_wire_scan', PLUGIN / 'scan.py')
    before = copy.deepcopy((rows, details))
    with wire(copy.deepcopy(rows), details=copy.deepcopy(details), failures=failures) as (client, requests):
        with C.CanonicalSources(set(owners), client=client, clock=lambda: now) as source:
            result = scan.current_scan(source=source, rules=rules, now=now)
        assert all(r[0] == 'GET' and r[3] == 'Bearer fixture-token' for r in requests)
    assert (rows, details) == before
    return result


def retained_producer_history_refusal(events):
    """Replay explicit saved events, not a legacy-board-to-CP fixture mapper.

    A typed overdue control must still be diagnosable. Retired receipts cannot
    qualify a current producer, and malformed raw history cannot publish any
    partial finding. This helper makes no external producer-health assertion.
    """
    from types import SimpleNamespace
    from test_current_producer_wait import producer
    from test_current_scan import clock, NOW
    row, data = producer()
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = first['id']
    rows, ds = [first,row], {'t_first':first_data, row['id']:data}
    rules = ['BS-overdue-wake','BS-long-wait']
    positive = current_wire_scan(rows, ds, rules, now=NOW)
    assert {f['id'] for f in positive['findings']} == set(rules)
    f, = [f for f in positive['findings'] if f['id']=='BS-long-wait']
    assert f['variant'] == 'producer_backstop_overdue'
    assert f['evidence']['producer_state'] == 'unobserved'
    assert f['fix']['kind'] == 'card' and f['fix']['commands'] == []
    data['events'].extend(events)
    result = current_wire_scan(rows, ds, rules, now=NOW)
    assert result['findings'] == [] and result['error_count']
    assert all(result['coverage'][r] == 'unavailable' for r in rules)
    assert result['_progress_snapshots'] == {}
    nudge = load('_sr_retained_history_nudge', PLUGIN/'nudge.py')
    # No SQL/source/transport capability is provided: even the qualified
    # positive control is only a manual diagnosis, never a mutation receipt.
    response = nudge.wake_owner(SimpleNamespace(), None, f, {}, '')
    assert response['outcome'] == 'wake_refused'
    assert not any(response.get(k) for k in ('receipt','event_id','message_id','comment_id'))
    return result


def manual_nudge_target(*, progress=False):
    """A real current manual observation, never a legacy atomic write permit."""
    from test_current_scan import NOW, running, iso
    from test_current_producer_wait import producer
    if progress:
        row, data = running()
        # Matching live lease/heartbeat makes this narrow board-visibility
        # observation, not semantic session/process progress or a prediction.
        row['lease_expires_at'] = iso(NOW+600)
        row['last_heartbeat_at'] = iso(NOW-10)
        row['updated_at'] = row['last_heartbeat_at']
        data['runs'][0].update(started_at=iso(NOW-5*3600), last_heartbeat_at=iso(NOW-10),
                               lease_expires_at=row['lease_expires_at'])
        rule = 'BS-no-progress'
    else:
        row, data = producer()
        rule = 'BS-long-wait'
    out = current_wire_scan([row], {row['id']:data}, [rule], now=NOW)
    finding, = out['findings']
    assert finding['evidence']['source'] == 'canonical_cp'
    assert finding['fix']['commands'] == []
    return load('_sr_manual_nudge_target', PLUGIN/'nudge.py'), finding


def assert_manual_nudge_refused(mod, finding, *, receipt=None, text=''):
    """No source, SQL, transport, writer or result receipt may be touched."""
    class NoIO:
        def __getattr__(self, name):
            raise AssertionError('canonical diagnostic touched legacy authority: '+name)
    boundary = NoIO()
    assert mod.fresh(boundary, finding) == (None, None)
    result = mod.wake_owner(boundary, boundary, finding, receipt or {}, text)
    assert result == {'outcome':'wake_refused','reason':'canonical diagnostic has no atomic wake permit'}
    assert not any(result.get(k) for k in ('receipt','event_id','message_id','comment_id'))
    return result


def retired_closeout_contract(path):
    """Deleted #814 producers have no discovery, receipt or wake capability.

    The path-qualified key retires only owner-wake suppression; it does not
    retire the surviving unexplained-wait rule or claim Inbox equivalence.
    """
    class NoIO:
        def __getattribute__(self, name):
            raise AssertionError('retired closeout path touched authority: '+name)
    mod = load('_session_repair_current_scan', PLUGIN/'current_scan.py')
    boundary = NoIO()
    capability = mod.CAPABILITIES[path]
    assert capability == {'coverage':'retired','reason':'chat-closeout deleted in #814'}
    for diagnose in (mod.diagnose, mod.integrated_diagnose, mod.capability_diagnose):
        rows, why = diagnose(boundary, boundary, {path}, 0)
        assert rows == [] and path in why and capability['reason'] in why
    result = mod.scan(boundary, [path], {}, source=boundary, now=0)
    assert result['findings'] == [] and result['coverage'] == {path:'retired'}
    assert result['cards'] == result['chats'] == 0
    assert result['_progress_snapshots'] == {}
    assert result['error_count'] and capability['reason'] in result['errors'][0]['error']
    # Even a caller-supplied finding cannot recover the deleted mutation seam.
    nudge, finding = manual_nudge_target()
    assert_manual_nudge_refused(nudge, finding, receipt={'source':path})


def unavailable_live_contract(path, *, original_case, parameters=None):
    """Explicit missing-reader behavior, not a replacement health assertion.

    Original semantic/eligibility assertions remain pending live acquisition in
    the evidence manifest. These paths never consume synthetic legacy rows.
    """
    class NoIO:
        def __getattribute__(self, name):
            raise AssertionError('unacquired live path touched I/O or authority: '+name)
    assert original_case.startswith('test_')
    assert parameters is None or isinstance(parameters, dict)
    mod = load('_session_repair_current_scan', PLUGIN/'current_scan.py')
    boundary = NoIO()
    capability = mod.CAPABILITIES[path]
    assert capability['coverage'] == 'unavailable'
    assert 'live' in capability['reason'] and 'CanonicalSources' in capability['reason']
    for diagnose in (mod.diagnose, mod.integrated_diagnose, mod.capability_diagnose):
        rows, why = diagnose(boundary, boundary, {path}, 0)
        assert rows == [] and why == path+': '+capability['reason']
    result = mod.scan(boundary, [path], {}, source=boundary, now=0)
    assert result['coverage'] == {path:'unavailable'} and result['findings'] == []
    assert result['cards'] == result['chats'] == 0
    assert result['error_count'] and capability['reason'] in result['errors'][0]['error']
    assert result['_progress_snapshots'] == {} and result['progress'] == {}
    nudge = load('_sr_unacquired_nudge', PLUGIN/'nudge.py')
    # The refusal cannot become an automatic finding, receipt or GET+POST wake.
    result = nudge.wake_owner(boundary, boundary, {'evidence':{'source':'canonical_cp'}}, {}, '')
    assert result == {'outcome':'wake_refused','reason':'canonical diagnostic has no atomic wake permit'}


def current_parent_control(*, restricted=False):
    """Real CP terminal-prerequisite projection; not a semantic miss prediction."""
    from test_canonical_sources import card, NOW
    from test_current_scan import detail, iso
    parent = card(id='t_parent', status='done', updated_at=iso(NOW-7200),
                  completed_at=iso(NOW-7200))
    child = card(id='t_child', status='todo', updated_at=iso(NOW-7200))
    rows = [child, parent]
    details = {child['id']:detail(child, dependencies=[parent['id']]), parent['id']:detail(parent)}
    positive = current_wire_scan(rows, details, ['BS-parent-done'], now=NOW)
    finding, = positive['findings']
    assert finding['variant'] == 'all_terminal' and finding['card'] == child['id']
    assert finding['evidence']['dependencies'] == [parent['id']]
    assert finding['fix']['commands'] == [] and positive['_progress_snapshots'] == {}
    if restricted:
        parent['holds'] = [{'kind':'human_decision','clear_authority':'human'}]
        denied = current_wire_scan(rows, details, ['BS-parent-done'], now=NOW)
        assert denied['findings'] == []
        assert denied['refusals'][child['id']] == 'dependency_guarded'
        assert denied['_progress_snapshots'] == {}
    return positive


def current_runtime_control(age=14400, *, now=None):
    """Fresh matching card/run liveness; durable run anchor, never snapshots."""
    from test_current_progress import live
    from test_canonical_sources import NOW
    now = NOW if now is None else now
    row, data = live(age, now=now)
    result = current_wire_scan([row], {row['id']:data}, ['BS-no-progress'], now=now)
    assert result['coverage']['BS-no-progress'] == 'partial'
    assert result['_progress_snapshots'] == {} and result['progress'] == {}
    assert bool(result['findings']) is (age >= 14400)
    if result['findings']:
        finding, = result['findings']
        assert finding['variant'] == 'runtime_unverified'
        assert finding['evidence']['runtime_progress'] == 'unknown'
        assert finding['evidence']['runtime_live'] is True
        assert finding['evidence']['board_silent_s'] == age
        assert finding['fix']['commands'] == [] and finding['fix']['kind'] == 'card'
    return row, data, result


def keyed_fix_case(*, key=None, owner='owned', status='ready'):
    """Explicit current same-owner keyed repair inventory, no local ledger."""
    from test_canonical_sources import card
    from test_current_scan import NOW, iso, detail
    row = card(status='blocked', block_kind='dependency', blocked_at=iso(NOW-7200),
               last_error=None, updated_at=iso(NOW-7200))
    prefix = 'session-repair:BS-unexplained-wait:default/' + row['id'] + ':'
    fix = card(id='t_fix',status=status,owning_session_id=owner,
               idempotency_key=key if key is not None else prefix+'20261120',
               updated_at=iso(NOW-7200),
               completed_at=iso(NOW-7200) if status in ('done','archived','cancelled') else None)
    return [row, fix], {row['id']:detail(row), fix['id']:detail(fix)}


def checkpoint_policy_spec(*, mode='short', kind='deploy', waited_s=3300, wake_in=3000,
                           target='opaque-rollout', rationale=None, clock_only=False):
    """Pure policy inputs, NOT fabricated current CP fields or a fixture mapper."""
    from test_current_scan import NOW, iso
    return {'mode':mode, 'kind':kind, 'target':target, 'episode_at':iso(NOW-waited_s),
            'deadline_at':iso(NOW+wake_in), 'note':'Observe natural rollover at the scheduled checkpoint',
            'rationale':rationale, 'clock_only':clock_only,
            'observed_at':iso(NOW-waited_s) if mode == 'window' else None,
            'window_state':'blocked' if mode == 'window' else None}


def checkpoint_policy_contract(spec, expected, path, *, original_case, parameters=None):
    """Retain exact pure policy, separately refuse unacquired live annotations.

    A passing reducer is NOT current-wire coverage. The entire historical
    positive obligation stays in the pending acquisition manifest.
    """
    from test_current_scan import NOW
    mod = load('_session_repair_current_scan', PLUGIN/'current_scan.py')
    assert mod.checkpoint_pacing(spec, NOW) is expected
    unavailable_live_contract(path, original_case=original_case, parameters=parameters)


def current_deploy_checkpoint(*, waited_s=3300, wake_in=3000, target='opaque-rollout'):
    """Only real typed deploy fields, independent exact event projection."""
    from test_current_producer_wait import producer
    from test_current_scan import NOW, iso
    row, data = producer('deploy')
    w = row['waits'][0]
    w['created_at'] = row['updated_at'] = data['events'][0]['created_at'] = iso(NOW-waited_s)
    w['wake_deadline_at'] = row['metadata']['scheduled_until'] = data['events'][0]['payload']['wake_deadline_at'] = iso(NOW+wake_in)
    w['target'] = row['metadata']['wait']['target'] = target
    return row, data


def unmatched_target_case(*, status='ready', waited_s=14401, quiet_s=3601, wake_in=None):
    """Exact typed default predicate plus independent current target evidence."""
    from test_current_card_wait import case
    from test_current_scan import NOW, iso, clock
    rows, details = case(status=status, created_s=waited_s, done_s=quiet_s)
    waiter, target = rows
    due = iso(NOW+86400)  # preserve the original future waiter backstop
    waiter['waits'][0]['wake_deadline_at'] = waiter['metadata']['scheduled_until'] = due
    details[waiter['id']]['events'][0]['payload']['wake_deadline_at'] = due
    if wake_in is not None:
        target, target_data = clock()
        target['id'] = 't_target'
        target['waits'][0]['card_id'] = target['id']
        target['waits'][0]['created_at'] = target['updated_at'] = iso(NOW-quiet_s)
        target_due = iso(NOW+wake_in)
        target['waits'][0]['wake_deadline_at'] = target['metadata']['scheduled_until'] = target_due
        event = target_data['events'][0]
        event['created_at'] = iso(NOW-quiet_s)
        event['payload']['wake_deadline_at'] = target_due
        rows[1] = target
        details[target['id']] = target_data
    return rows, details


class Env:
    """One test's world: board (writable, the test's own), state.db, and `scan()` with the real readers."""

    def __init__(self, tmp_path, monkeypatch, *, max_in_progress=4):
        monkeypatch.setenv('HERMES_HOME', str(tmp_path))
        monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path))
        monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
        monkeypatch.delenv('HERMES_KANBAN_BOARD', raising=False)
        (tmp_path / 'config.yaml').write_text(
            f'kanban:\n  max_in_progress: {max_in_progress}\n'
            f'  sync:\n    key_file: {tmp_path / "missing-gateway.key"}\n')
        from hermes_cli.kanban_db_connect import connect
        self.home = tmp_path
        self.path = tmp_path / 'kanban.db'
        self.conn = connect(self.path)
        self.state = fixtures().state_db(tmp_path / 'state.db')
        self.now = time.time()
        self.scan_mod = load('_sr_scan', PLUGIN / 'scan.py')
        # Ordinary pattern fixtures have no outcome-audit CLI or production chat runtime.
        monkeypatch.setattr(self.scan_mod.Sources, 'outcome_rows', lambda self: [])
        self.monkeypatch = monkeypatch

    def sources(self, now=None):
        api, _ = self.scan_mod.load_panel()
        readers = api.CoreReaders(state_db=self.home / 'state.db')
        self.monkeypatch.setattr(readers, 'boards', lambda: [('default', self.path)])
        return self.scan_mod.Sources(readers, now=self.now if now is None else now)

    def scan(self, now=None, rules=None):
        self.last_sources = self.sources(now)
        return self.scan_mod.scan(self.last_sources, rules=rules)

    def findings(self, rule=None, card=None, **kw):
        out = self.scan(**kw)['findings']
        return [f for f in out if (rule is None or f['id'] == rule) and (card is None or f['card'] == card)]

def current_invalid_producer_contract(*, kind='deploy', target=None, deadline=None,
                                      predicate=None, original_case):
    """Explicit typed validation control, not legacy payload translation.

    None means unchanged only for this test helper; the supplied invalid value
    is installed in every corresponding current projection independently.
    """
    from test_current_producer_wait import producer
    from test_current_scan import NOW, clock
    row, data = producer(kind)
    first, first_data = clock()
    first['id'] = 't_first'
    first['waits'][0]['card_id'] = 't_first'
    rows, details = [first,row], {'t_first':first_data, row['id']:data}
    rules = ['BS-overdue-wake','BS-long-wait']
    baseline = current_wire_scan(rows,details,rules,now=NOW)
    assert {f['id'] for f in baseline['findings']} == set(rules)
    f, = [f for f in baseline['findings'] if f['id']=='BS-long-wait']
    assert f['evidence']['producer_state'] == 'unobserved'
    if target is not None:
        row['waits'][0]['target'] = row['metadata']['wait']['target'] = target
    if deadline is not None:
        row['waits'][0]['wake_deadline_at'] = row['metadata']['scheduled_until'] = deadline
        data['events'][0]['payload']['wake_deadline_at'] = deadline
    if predicate is not None:
        row['waits'][0]['predicate'] = predicate
    out = current_wire_scan(rows,details,rules,now=NOW)
    assert out['findings'] == [] and out['error_count'], original_case
    assert all(out['coverage'][rule]=='unavailable' for rule in rules)
    assert out['refusals'][row['id']].startswith('producer_evidence_unavailable: ')
    assert out['_progress_snapshots'] == {}
    assert_manual_nudge_refused(load('_sr_invalid_producer_nudge',PLUGIN/'nudge.py'),f)
    return out
