"""Canonical real CP/PG proof; no mocked authority or product jobs.

The fixtures start their own authenticated loopback service and fresh cluster.
All mutations target disposable stores, never supplied production endpoints.
"""
import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import uuid

import pytest
from cp_fixture import cp_home, cp_service

pytestmark = pytest.mark.requires_core

SOURCE = Path(__file__).resolve().parents[1] / '__init__.py'
spec = importlib.util.spec_from_file_location('user_terminal_cp_proof', SOURCE)
assert spec is not None and spec.loader is not None
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)
comp = ut._completion_module()


def sql(statement):
    raise RuntimeError('test SQL fixture has not been acquired')


@pytest.fixture
def home(cp_home, cp_service, monkeypatch):
    import sys
    monkeypatch.setattr(sys.modules[__name__], 'sql', cp_service.sql)
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    return cp_home


def seed_session(home):
    from persistence.conversation.sessions import NewSession
    from persistence_assembly import open_persistence, profile_scope
    sid = 'ut-' + uuid.uuid4().hex
    with open_persistence(profile_scope(home=home)) as store:
        store.sessions.create(NewSession(session_id=sid, source='cli'))
    return sid


def payload(sid, job='j'):
    return {'session_id': sid, 'identity': json.dumps(['user-terminal', job, 'final'], separators=(',', ':')),
            'text': 'machine result, not human input'}


def test_registered_inline_admission_exact_replay_payload_conflict_no_execution(home):
    from hermes_cli.producer_completions import InlineCompletionConsumer
    from persistence_assembly import open_persistence, profile_scope
    sid = seed_session(home)
    p = payload(sid, uuid.uuid4().hex)
    before = sql('select count(*) from messages')
    epochs = sql('select count(*) from runtime_epochs')
    deliveries = []
    with open_persistence(profile_scope(home=home)) as store:
        with InlineCompletionConsumer(store, session_id=sid, deliver=deliveries.append,
                                      journal=home / 'inline-journal') as consumer:
            consumer.register(expected_revision=0, expected_generation=0, expected_incarnation=None)
            first = comp.admit_producer(p, home)
            assert first['status'] == 'admitted'
            assert comp.admit_producer(p, home) == first
            assert deliveries == []  # producer/watchdog cannot execute a runtime turn
            with pytest.raises(Exception, match='producer_conflict'):
                comp.admit_producer({**p, 'text': 'changed'}, home)
            assert consumer.poll() == 1
            assert consumer.poll() == 0
            assert len(deliveries) == 1 and deliveries[0].payload == p
            assert deliveries[0].receipt.receipt_id == first['admission_id']
    assert sql('select count(*) from messages') == before
    assert sql('select count(*) from runtime_epochs') == epochs
    assert not (home / 'state.db').exists()


def test_no_inline_owner_refuses_and_never_adopts_viewer(home):
    sid = seed_session(home)
    with pytest.raises(Exception, match='inline_owner_missing'):
        comp.admit_producer(payload(sid, uuid.uuid4().hex), home)
    assert sql(f"select count(*) from inline_owners where session_id='{sid}'") == '0'
    assert sql(f"select count(*) from producer_completions where receipt->>'session_id'='{sid}'") == '0'


def test_concurrent_producers_have_one_receipt(home):
    from hermes_cli.producer_completions import InlineCompletionConsumer
    from persistence_assembly import open_persistence, profile_scope
    sid = seed_session(home)
    p = payload(sid, uuid.uuid4().hex)
    with open_persistence(profile_scope(home=home)) as store:
        with InlineCompletionConsumer(store, session_id=sid, deliver=lambda c: None,
                journal=home / 'journal') as consumer:
            consumer.register(expected_revision=0, expected_generation=0, expected_incarnation=None)
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: comp.admit_producer(p, home), range(8)))
            assert all(result == results[0] for result in results)
            assert sql(f"select count(*) from producer_completions where receipt->>'session_id'='{sid}'") == '1'


def terminal(home):
    sid = seed_session(home)
    card = 'ut-card-' + uuid.uuid4().hex
    run, hold = str(uuid.uuid4()), str(uuid.uuid4())
    ask = 'ut-ask-' + uuid.uuid4().hex
    sql(f"""INSERT INTO cards(id,title,lane,status,version,human_approved,consecutive_failures,last_error,owning_session_id)
        VALUES ('{card}','Test','default','blocked',10,FALSE,3,'keep','{sid}');
        INSERT INTO card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at,ended_at)
        VALUES ('{run}','{card}','worker','{uuid.uuid4()}','blocked','{sid}',now(),now(),now()-interval '1 minute',now());
        INSERT INTO session_asks(id,session_id,card_id,question,ask_kind)
        VALUES ('{ask}','{sid}','{card}','Run command','user_terminal');
        INSERT INTO card_holds(id,card_id,kind,ask_id,clear_authority)
        VALUES ('{hold}','{card}','human_physical_step','{ask}','human');""")
    job = ut.create_job('true', 'proof (never executed)', str(home), owner={
        'kind': 'card', 'task_id': card, 'run_id': run, 'session_id': sid})
    request = dict(card_id=card, job_id=job.name, hold_id=hold, originating_run_id=run,
                   expected_card_version=10, expected_current_run_id=None)
    return job, request, ask


@pytest.mark.parametrize('status', ['ran', 'declined', 'failed', 'abandoned', 'withdrawn'])
def test_real_terminal_atomic_readback_retry_and_preserved_controls(home, status):
    job, request, ask = terminal(home)
    result = json.loads(ut.handle({'action': 'enroll', 'job_id': job.name, 'enrollment': request}))
    assert result['ok'], result
    st = {'status': status, 'reason': 'expired after 120 min', 'exit_code': 0}
    ut._take_final(job, st)
    for _ in range(2):
        assert ut._reconcile_terminal(job, st)
    receipt = json.loads((job / 'terminal-result-receipt.json').read_text())['receipt']
    outcome = 'expired-closed' if status == 'withdrawn' else status
    assert receipt['outcome'] == outcome
    card, hold = request['card_id'], request['hold_id']
    assert sql(f"select count(*) from card_comments where card_id='{card}'") == '1'
    assert sql(f"select count(*) from terminal_reconciliation_receipts where result->>'card_id'='{card}'") == '1'
    assert sql(f"select consecutive_failures||':'||last_error||':'||human_approved from cards where id='{card}'") == '3:keep:false'
    if status == 'ran':
        assert sql(f"select state from card_holds where id='{hold}'") == 'cleared'
        assert sql(f"select state from session_asks where id='{ask}'") == 'released'
    else:
        assert sql(f"select state from card_holds where id='{hold}'") == 'active'
        assert sql(f"select state from session_asks where id='{ask}'") == 'open'
    assert not (job / 'opened').exists()


def test_newer_ask_and_changed_result_refuse_without_partial_audit(home):
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    sql(f"update session_asks set question='A genuinely newer ask' where id='{ask}'")
    st = {'status': 'ran', 'exit_code': 0}
    ut._take_final(job, st)
    assert not ut._reconcile_terminal(job, st)
    card = request['card_id']
    assert sql(f"select count(*) from card_comments where card_id='{card}'") == '0'
    assert sql(f"select count(*) from terminal_reconciliation_receipts where result->>'card_id'='{card}'") == '0'
    assert not (job / 'terminal-result-receipt.json').exists()
    assert not ut._reconcile_terminal(job, {**st, 'status': 'failed'})


def test_unbound_old_job_and_foreign_home_refuse(home, monkeypatch):
    job, request, ask = terminal(home)
    st = {'status': 'ran'}
    ut._take_final(job, st)
    assert not ut._reconcile_terminal(job, st)
    assert not (job / 'terminal-result-receipt.json').exists()
    monkeypatch.setenv('HERMES_HOME', str(home / 'foreign'))
    assert not ut._reconcile_terminal(job, st)
    assert sql(f"select count(*) from card_comments where card_id='{request['card_id']}'") == '0'

def test_terminal_lost_readback_retries_same_server_receipt(home, monkeypatch):
    from persistence.aurora._completions import AuroraCompletions
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    st = {'status': 'ran', 'exit_code': 0}
    ut._take_final(job, st)
    real = AuroraCompletions.get_receipt
    def lost(*args, **kwargs):
        raise TimeoutError('injected postcommit readback loss')
    monkeypatch.setattr(AuroraCompletions, 'get_receipt', lost)
    assert not ut._reconcile_terminal(job, st)
    assert not (job / 'terminal-result-receipt.json').exists()
    card = request['card_id']
    assert sql(f"select count(*) from card_comments where card_id='{card}'") == '1'
    monkeypatch.setattr(AuroraCompletions, 'get_receipt', real)
    assert ut._reconcile_terminal(job, st)
    assert sql(f"select count(*) from card_comments where card_id='{card}'") == '1'


def test_terminal_sweep_retries_cp_without_local_board(home):
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    ut._take_final(job, {'status': 'ran', 'exit_code': 0})
    ut.sweep_jobs()
    assert (job / 'terminal-result-receipt.json').exists()
    ut.sweep_jobs()
    assert sql(f"select count(*) from card_comments where card_id='{request['card_id']}'") == '1'


@pytest.mark.parametrize('change', ['card_version', 'current_run', 'newer_run', 'foreign_hold'])
def test_terminal_exact_fences_refuse_no_partial_audit(home, change):
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    card = request['card_id']
    if change == 'card_version':
        sql(f"update cards set version=version+1 where id='{card}'")
    elif change == 'current_run':
        sql(f"update cards set current_run_id='{request['originating_run_id']}' where id='{card}'")
    elif change == 'newer_run':
        sql(f"""INSERT INTO card_runs(id,card_id,worker_id,lease_token,status,lease_expires_at,max_runtime_at,started_at,ended_at)
            VALUES ('{uuid.uuid4()}','{card}','worker','{uuid.uuid4()}','done',now(),now(),now(),now())""")
    else:
        sql(f"update card_holds set state='cleared',cleared_at=now() where id='{request['hold_id']}'")
    st = {'status': 'ran', 'exit_code': 0}
    ut._take_final(job, st)
    assert not ut._reconcile_terminal(job, st)
    assert sql(f"select count(*) from card_comments where card_id='{card}'") == '0'
    assert sql(f"select count(*) from terminal_reconciliation_receipts where result->>'card_id'='{card}'") == '0'


def test_explicit_null_and_foreign_enrollment_refuse_before_binding(home):
    job, request, ask = terminal(home)
    for bad in ({k:v for k,v in request.items() if k != 'expected_current_run_id'},
                {**request, 'job_id': 'foreign-job'},
                {**request, 'originating_run_id': str(uuid.uuid4())}):
        with pytest.raises((TypeError, PermissionError)):
            ut.enroll_terminal_job(job, bad)
    assert not (job / 'terminal-enrollment.json').exists()
    assert sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'


def test_descendant_reconcile_cannot_clear_hold(home, monkeypatch):
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    st = {'status': 'ran', 'exit_code': 0}
    ut._take_final(job, st)
    monkeypatch.setenv('HERMES_KANBAN_TASK', request['card_id'])
    assert ut._reconcile_terminal(job, st)
    assert not (job / 'terminal-result-receipt.json').exists()
    assert sql(f"select state from card_holds where id='{request['hold_id']}'") == 'active'


def test_producer_lost_readback_replay(home, monkeypatch):
    from hermes_cli.producer_completions import InlineCompletionConsumer
    from persistence.aurora._completions import AuroraCompletions
    from persistence_assembly import open_persistence, profile_scope
    sid = seed_session(home)
    p = payload(sid, uuid.uuid4().hex)
    deliveries = []
    with open_persistence(profile_scope(home=home)) as store:
        with InlineCompletionConsumer(store, session_id=sid, deliver=deliveries.append,
                                      journal=home / 'journal') as consumer:
            consumer.register(expected_revision=0, expected_generation=0, expected_incarnation=None)
            real = AuroraCompletions.get
            def lost(*args, **kwargs):
                raise TimeoutError('injected postcommit readback loss')
            monkeypatch.setattr(AuroraCompletions, 'get', lost)
            with pytest.raises(TimeoutError):
                comp.admit_producer(p, home)
            monkeypatch.setattr(AuroraCompletions, 'get', real)
            result = comp.admit_producer(p, home)
            assert result['status'] == 'admitted' and not deliveries
            assert consumer.poll() == 1
            assert consumer.poll() == 0
            assert len(deliveries) == 1
            assert sql(f"select count(*) from producer_completions where receipt->>'session_id'='{sid}'") == '1'

def test_enrollment_lost_response_recovers_original_intent_after_final(home, monkeypatch):
    from persistence.aurora._completions import AuroraCompletions
    job, request, ask = terminal(home)
    real = AuroraCompletions.enroll_terminal
    def lost(self, **kwargs):
        real(self, **kwargs)
        raise TimeoutError('lost enrollment response')
    monkeypatch.setattr(AuroraCompletions, 'enroll_terminal', lost)
    with pytest.raises(TimeoutError):
        ut.enroll_terminal_job(job, request)
    assert (job / 'terminal-enrollment.json').exists()
    assert not (job / 'terminal-enrollment-confirmed.json').exists()
    ut._take_final(job, {'status': 'ran', 'exit_code': 0})
    monkeypatch.setattr(AuroraCompletions, 'enroll_terminal', real)
    ut.enroll_terminal_job(job, request)
    assert ut._reconcile_terminal(job, ut.read_status(job))
    assert sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '1'
    assert sql(f"select count(*) from card_comments where card_id='{request['card_id']}'") == '1'


def test_fresh_final_job_cannot_be_retroactively_enrolled(home):
    job, request, ask = terminal(home)
    ut._take_final(job, {'status': 'ran'})
    with pytest.raises(PermissionError, match='unbound already-final'):
        ut.enroll_terminal_job(job, request)
    assert not (job / 'terminal-enrollment.json').exists()
    assert sql(f"select count(*) from terminal_job_bindings where job_id='{job.name}'") == '0'


@pytest.mark.parametrize('mode', ['contextvar', 'marker'])
def test_scrubbed_descendant_refuses_enrollment_and_result(home, monkeypatch, mode):
    from contextlib import nullcontext
    from agent.delegation_context import delegated_child_context
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    st = {'status': 'ran'}
    ut._take_final(job, st)
    if mode == 'marker':
        monkeypatch.setenv('HERMES_DELEGATED_CHILD_CONTEXT', '1')
    with delegated_child_context() if mode == 'contextvar' else nullcontext():
        with pytest.raises(PermissionError, match='delegated child'):
            ut.enroll_terminal_job(job, request)
        assert not ut._reconcile_terminal(job, st)
    assert sql(f"select state from card_holds where id='{request['hold_id']}'") == 'active'
    assert sql(f"select count(*) from card_comments where card_id='{request['card_id']}'") == '0'


def test_settled_receipt_never_repeats_network_and_changed_fences_refuse(home, monkeypatch):
    from persistence.aurora._completions import AuroraCompletions
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    st = {'status': 'ran'}
    ut._take_final(job, st)
    assert ut._reconcile_terminal(job, st)
    def forbidden(*args, **kwargs):
        pytest.fail('settled receipt repeated a CP request')
    monkeypatch.setattr(AuroraCompletions, 'capabilities', forbidden)
    monkeypatch.setattr(AuroraCompletions, 'reconcile_terminal', forbidden)
    monkeypatch.setattr(AuroraCompletions, 'get_receipt', forbidden)
    assert ut._reconcile_terminal(job, st)
    ut.sweep_jobs()
    record = json.loads((job / 'terminal-enrollment.json').read_text())
    record['enrollment']['expected_card_version'] += 1
    (job / 'terminal-enrollment.json').write_text(json.dumps(record))
    assert not ut._reconcile_terminal(job, st)


@pytest.mark.parametrize('status', ['ran', 'declined'])
def test_watchdog_retries_lost_readback_for_completed_results(home, monkeypatch, status):
    from persistence.aurora._completions import AuroraCompletions
    job, request, ask = terminal(home)
    ut.enroll_terminal_job(job, request)
    st = {'status': status}
    ut._take_final(job, st)
    real = AuroraCompletions.get_receipt
    def lost(*args, **kwargs):
        raise TimeoutError('lost readback')
    monkeypatch.setattr(AuroraCompletions, 'get_receipt', lost)
    seen = {}
    assert ut.watch_once(job, seen) == st
    assert seen['reconciled'] is False
    monkeypatch.setattr(AuroraCompletions, 'get_receipt', real)
    monkeypatch.setattr(ut, 'RECONCILE_RETRY_INTERVAL_S', 0.01)
    ut._retry_reconcile(job, st, seen)
    assert seen['reconciled'] is True
    assert sql(f"select count(*) from card_comments where card_id='{request['card_id']}'") == '1'


def test_cold_inline_consumer_recovers_queue_without_duplicate_execution(home):
    from hermes_cli.producer_completions import InlineCompletionConsumer
    from persistence_assembly import open_persistence, profile_scope
    sid = seed_session(home)
    p = payload(sid, uuid.uuid4().hex)
    delivered = []
    journal = home / 'journal'
    with open_persistence(profile_scope(home=home)) as store:
        with InlineCompletionConsumer(store, session_id=sid, deliver=delivered.append, journal=journal) as consumer:
            consumer.register(expected_revision=0, expected_generation=0, expected_incarnation=None)
            comp.admit_producer(p, home)
        assert not delivered
    with open_persistence(profile_scope(home=home)) as store:
        with InlineCompletionConsumer(store, session_id=sid, deliver=delivered.append, journal=journal) as consumer:
            assert consumer.poll() == 1
        with InlineCompletionConsumer(store, session_id=sid, deliver=delivered.append, journal=journal) as consumer:
            assert consumer.poll() == 0
            consumer.close()
    assert len(delivered) == 1
    assert journal.stat().st_mode & 0o777 == 0o600


def test_cp_job_never_borrows_leftover_local_board(home):
    import sqlite3
    sentinel = home / 'kanban.db'
    with sqlite3.connect(sentinel) as conn:
        conn.execute('create table tasks(id text,status text,current_run_id text)')
        conn.execute("insert into tasks values('leftover','done',null)")
    before = sentinel.read_bytes()
    job = ut.create_job('true', 'not executed', str(home), owner={
        'kind': 'card', 'task_id': 'leftover', 'run_id': str(uuid.uuid4())})
    meta = json.loads((job / 'meta.json').read_text())
    assert meta['board_db'] is None and meta['board_event_cursor'] is None
    with pytest.raises(RuntimeError, match='CP card lifecycle unavailable'):
        ut._board_check(ut._job_meta_owner(job)[1], meta['created'])
    assert sentinel.read_bytes() == before
