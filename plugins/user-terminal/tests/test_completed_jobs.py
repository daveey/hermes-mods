"""Completed prompts resume only their explicitly enrolled CP owner, through core.

Only disposable authenticated CP/PostgreSQL is authority in these tests.
Local idle observation fixtures live separately and cannot enroll completions.
"""
from dataclasses import dataclass
import json

import subprocess
import sys
from pathlib import Path
import uuid

import pytest
from board_sqlite import transaction
from cp_fixture import CPService, cp_home, cp_service
from test_cp_proof import seed_session
from test_closed_asks import ut, at, REQUEST, watchdog_env

pytestmark = pytest.mark.requires_core



def end(job, status="ran"):
    assert ut._take_final(job, {"status": status, "exit_code": 0 if status == "ran" else None})


@dataclass
class CPBoard:
    home: Path
    service: CPService
    job: Path
    request: dict
    ask: str
    session: str

    def sql(self, statement):
        return self.service.sql(statement)

    @property
    def card(self):
        return self.request['card_id']

    def snapshot(self):
        # Include every affected row, not merely counts/status; ordering is stable
        # across rollback/retry. Sequence gaps on aborted transactions are not rows.
        filters = {
            'cards': f"id='{self.card}'",
            'card_runs': f"card_id='{self.card}'",
            'card_holds': f"card_id='{self.card}'",
            'session_asks': f"card_id='{self.card}'",
            'card_comments': f"card_id='{self.card}'",
            'card_events': f"card_id='{self.card}'",
            'state_events': f"card_id='{self.card}'",
            'terminal_job_bindings': f"job_id='{self.job.name}'",
            'terminal_reconciliation_receipts': f"job_id='{self.job.name}'",
        }
        return {table: json.loads(self.sql(
            f"SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY to_jsonb(r)::text),'[]'::jsonb) "
            f"FROM (SELECT * FROM {table} WHERE {where}) r"))
            for table, where in filters.items()}


@pytest.fixture
def board(cp_home, cp_service, monkeypatch):
    """Independent fixture: do not replace test_closed_asks.board for idle tests."""
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    sid = seed_session(cp_home)
    card, ask = 'ut-card-' + uuid.uuid4().hex, 'ut-ask-' + uuid.uuid4().hex
    run, hold = str(uuid.uuid4()), str(uuid.uuid4())
    cp_service.sql(f"""
        INSERT INTO cards(id,title,lane,status,version,human_approved,consecutive_failures,last_error,owning_session_id)
        VALUES ('{card}','Test','default','blocked',10,FALSE,3,'keep','{sid}');
        INSERT INTO card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at,ended_at)
        VALUES ('{run}','{card}','worker','{uuid.uuid4()}','blocked','{sid}',now(),now(),now()-interval '1 minute',now());
        INSERT INTO session_asks(id,session_id,card_id,question,ask_kind)
        VALUES ('{ask}','{sid}','{card}','Authenticate in the window','user_terminal');
        INSERT INTO card_holds(id,card_id,kind,ask_id,clear_authority)
        VALUES ('{hold}','{card}','human_physical_step','{ask}','human');
    """)
    job = ut.create_job('true', 'fixture (never executed)', str(cp_home), owner={
        'kind': 'card', 'task_id': card, 'run_id': run, 'session_id': sid})
    request = dict(card_id=card, job_id=job.name, hold_id=hold, originating_run_id=run,
                   expected_card_version=10, expected_current_run_id=None)
    return CPBoard(cp_home, cp_service, job, request, ask, sid)


def enroll(board, *, via='request'):
    """Prose location has no authority; both historical parameters require typing."""
    if via == 'request':
        board.sql(f"UPDATE session_asks SET question='Authenticate for {board.job.name}' WHERE id='{board.ask}'")
    else:
        board.sql(f"UPDATE card_holds SET details='{{\"reason\":\"Waiting on {board.job.name}\"}}'::jsonb WHERE id='{board.request['hold_id']}'")
    result = ut.enroll_terminal_job(board.job, board.request)
    assert result['job_id'] == board.job.name
    assert result['card_id'] == board.card
    assert result['hold_id'] == board.request['hold_id']
    assert result['originating_run_id'] == board.request['originating_run_id']
    assert result['ask_id'] == board.ask
    return result


def assert_receipt(board, outcome, *, seeded_opened=False):
    rows = board.snapshot()
    assert len(rows['card_comments']) == 1
    assert len(rows['terminal_reconciliation_receipts']) == 1
    events = [e for e in rows['card_events'] if e['kind'] == 'terminal_job.reconciled']
    assert len(events) == 1
    cached = json.loads((board.job / 'terminal-result-receipt.json').read_text())
    receipt = cached['receipt']
    assert receipt == rows['terminal_reconciliation_receipts'][0]['result']
    assert receipt['outcome'] == outcome
    assert receipt['card_id'] == board.card
    assert receipt['hold_id'] == board.request['hold_id']
    assert receipt['originating_run_id'] == board.request['originating_run_id']
    assert receipt['ask_id'] == board.ask
    assert receipt['comment_id'] == rows['card_comments'][0]['id']
    assert receipt['event_id'] == events[0]['id']
    assert receipt['receipt_id'] == 'user-terminal:' + board.job.name + ':final'
    assert any(e['seq'] == receipt['state_event_seq'] for e in rows['state_events'])
    assert len([e for e in rows['state_events'] if e['event_type'] == 'terminal_job.reconciled']) == 1
    assert rows['cards'][0]['consecutive_failures'] == 3
    assert rows['cards'][0]['last_error'] == 'keep'
    assert rows['cards'][0]['human_approved'] is False
    assert (board.job / 'opened').exists() is seeded_opened
    if (board.job / 'start.lock').exists():
        assert (board.job / 'start.lock/owner').read_text().split()[0] in ('withdraw_job', 'fence', 'fail_job')
    return rows


@pytest.mark.parametrize("entry", ["watch_once", "sweep"])
@pytest.mark.parametrize("via", ["request", "reason"])
def test_worker_ran_unblocks_once_with_comment(board, entry, via):
    enroll(board, via=via)
    end(board.job)
    for _ in range(2):
        ut.watch_once(board.job, {}) if entry == "watch_once" else ut.sweep_jobs()
    rows = assert_receipt(board, 'ran')
    assert rows['cards'][0]['status'] == 'ready'
    assert rows['card_holds'][0]['state'] == 'cleared'
    assert rows['session_asks'][0]['state'] == 'released'
    body = rows['card_comments'][0]['body']
    assert board.job.name in body and 'exit_code=0' in body
    assert 'PDT' in body or 'PST' in body


def test_declined_comments_once_without_unblocking(board):
    enroll(board)
    before = board.snapshot()
    end(board.job, 'declined')
    ut.watch_once(board.job, {})
    ut.sweep_jobs()
    rows = assert_receipt(board, 'declined')
    for table in ('cards', 'card_holds', 'session_asks', 'card_runs'):
        assert rows[table] == before[table]
    assert rows['cards'][0]['status'] == 'blocked'
    assert 'declined' in rows['card_comments'][0]['body']
    assert not any(e['kind'] == 'unblocked' for e in rows['card_events'])


@pytest.mark.parametrize("case", ["unrelated", "done", "archived", "running", "current_run", "later_attachment", "prefix_only"])
def test_completed_job_without_matching_block_has_no_writes(board, case):
    if case == 'unrelated':
        # Even an exact job-name mention cannot replace explicit enrollment.
        board.sql(f"UPDATE session_asks SET question='Authenticate for {board.job.name}' WHERE id='{board.ask}'")
    if case not in ('unrelated', 'prefix_only'):
        enroll(board)
    if case in ('done', 'archived', 'running'):
        board.sql(f"UPDATE cards SET status='{case}' WHERE id='{board.card}'")
    if case == 'current_run':
        board.sql(f"UPDATE cards SET current_run_id='{board.request['originating_run_id']}' WHERE id='{board.card}'")
    if case == 'prefix_only':
        board.sql(f"UPDATE session_asks SET question='{board.job.name}-other' WHERE id='{board.ask}'")
    if case == 'later_attachment':
        # A later real run is CP authority; an attachment text sidecar is not.
        board.sql(f"""INSERT INTO card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at,ended_at)
            VALUES ('{uuid.uuid4()}','{board.card}','worker','{uuid.uuid4()}','done','{board.session}',now(),now(),now(),now())""")
    end(board.job)
    before = board.snapshot()
    ut.watch_once(board.job, {})
    ut.sweep_jobs()
    assert board.snapshot() == before
    assert not (board.job / 'terminal-result-receipt.json').exists()


def test_detached_worker_watchdog_unblocks_once(board):
    import hermes_cli
    enroll(board)
    end(board.job)
    assert hermes_cli.__file__ is not None
    core = Path(hermes_cli.__file__).resolve().parent.parent
    # Run only the detached reconciliation entry point, never a product command
    # or production launcher. Keep authenticated disposable CP credentials.
    env = watchdog_env(core, sys.executable)
    for _ in range(2):
        before = board.snapshot()
        result = subprocess.run([sys.executable, str(Path(ut.__file__)), '--watchdog', str(board.job)],
                                env=env, text=True, capture_output=True, timeout=60)
        assert result.returncode == 0, result.stderr
        rows = assert_receipt(board, 'ran')
        assert rows['cards'][0]['status'] == 'ready'
        if before['terminal_reconciliation_receipts']:
            assert rows == before


def test_one_step_card_guidance(board):
    for text in (ut._card_note(board.job), ut.SCHEMA['description']):
        assert 'Authenticate in the window; the card resumes by itself when the command finishes.' in text
        assert 'Unblock = resume without the result; archive = abandon.' in text
        assert 'confirmed typed enrollment only' in text
        assert 'CP' in text and 'unavailable' in text


def test_unblock_comment_failure_is_atomic_and_retried(board, monkeypatch):
    enroll(board)
    end(board.job)
    before = board.snapshot()
    # Fail after CP has attempted hold release and card recomputation. The real
    # transaction must roll every row back, including audit and receipt rows.
    name = 'ut_fail_' + uuid.uuid4().hex
    board.sql(f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF NEW.card_id = '{board.card}' THEN
        RAISE EXCEPTION 'injected commit-path failure'; END IF; RETURN NEW; END $$;
        CREATE TRIGGER {name} BEFORE INSERT ON card_comments
        FOR EACH ROW EXECUTE FUNCTION {name}();""")
    try:
        ut.watch_once(board.job, {})
        assert board.snapshot() == before
        assert not (board.job / 'terminal-result-receipt.json').exists()
    finally:
        board.sql(f'DROP TRIGGER {name} ON card_comments; DROP FUNCTION {name}()')
    ut.watch_once(board.job, {})
    assert_receipt(board, 'ran')


def test_final_before_worker_blocks_is_reconciled_later(board):
    from persistence.aurora._completions import AuroraCompletions
    # Without saved intent a final job cannot acquire authority retroactively.
    end(board.job)
    ut.sweep_jobs()
    assert not board.snapshot()['card_comments']
    with pytest.raises(PermissionError, match='unbound already-final'):
        enroll(board)
    assert not (board.job / 'terminal-enrollment.json').exists()
    assert not board.snapshot()['terminal_job_bindings']

    # A pending job with durable intent can recover a lost enrollment response
    # after finalization, without discovering a binding from historical prose.
    job = ut.create_job('true', 'late enrollment (never executed)', str(board.home), owner={
        'kind': 'card', 'task_id': board.card, 'run_id': board.request['originating_run_id'],
        'session_id': board.session})
    board.job = job
    board.request = {**board.request, 'job_id': job.name}
    real = AuroraCompletions.enroll_terminal
    def lost(self, **kwargs):
        real(self, **kwargs)
        raise TimeoutError('lost enrollment response')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AuroraCompletions, 'enroll_terminal', lost)
        with pytest.raises(TimeoutError):
            enroll(board)
    assert (job / 'terminal-enrollment.json').exists()
    assert not (job / 'terminal-enrollment-confirmed.json').exists()
    end(job)
    ut.enroll_terminal_job(job, board.request)
    ut.sweep_jobs()
    assert_receipt(board, 'ran')


def test_repeated_sweep_never_takes_attachment_lock_after_resume(board, monkeypatch):
    enroll(board)
    end(board.job)
    ut.sweep_jobs()
    assert_receipt(board, 'ran')
    before = board.snapshot()
    def forbidden(*args):
        pytest.fail('completed owner must be filtered before a write lock')
    monkeypatch.setattr(ut, '_attach_lock', forbidden)
    ut.sweep_jobs()
    assert board.snapshot() == before


@pytest.mark.parametrize('change', ['store', 'home', 'session', 'card', 'origin', 'newer_ask'])
def test_completed_job_exact_authority_refuses_without_writes(board, monkeypatch, change):
    enroll(board)
    if change == 'newer_ask':
        board.sql(f"UPDATE session_asks SET question='A genuinely newer request' WHERE id='{board.ask}'")
    elif change == 'home':
        monkeypatch.setenv('HERMES_HOME', str(board.home / 'foreign'))
    else:
        meta = json.loads((board.job / 'meta.json').read_text())
        field = {'store': 'store_id', 'session': 'session_id', 'card': 'task_id', 'origin': 'run_id'}[change]
        meta['owner'][field] = str(uuid.uuid4())
        (board.job / 'meta.json').write_text(json.dumps(meta))
    end(board.job)
    before = board.snapshot()
    assert not ut._reconcile_terminal(board.job, ut.read_status(board.job))
    ut.watch_once(board.job, {})
    ut.sweep_jobs()
    assert board.snapshot() == before
    assert not (board.job / 'terminal-result-receipt.json').exists()
