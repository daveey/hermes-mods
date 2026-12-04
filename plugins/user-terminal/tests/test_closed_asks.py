"""Closed-window ask lifetime: isolated real core board, never live writes."""
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from board_sqlite import transaction
from cp_fixture import cp_home, cp_service
import uuid
import threading
import time

pytestmark = pytest.mark.requires_core  # tests/conftest.py: skipped when no Hermes core is importable

SOURCE = Path(__file__).resolve().parents[1] / "__init__.py"
spec = importlib.util.spec_from_file_location("user_terminal_closed", SOURCE)
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)
REQUEST = {"action": "Type the password in the open window", "why_human": "Only the owner knows it",
           "interaction": "user_terminal", "scope": "One command", "evidence": "A password prompt",
           "choices": [{"label": "Retry", "value": "retry"}, {"label": "Drop", "value": "drop"}]}



def at(hour, minute, winter=False):
    return datetime(2026, 1 if winter else 10, 15, hour, minute,
                    tzinfo=ZoneInfo("America/Los_Angeles")).timestamp()



def final(job, status="withdrawn", reason="expired after 120 min; ask again if still needed", winter=False):
    st = {"status": status, "reason": reason, "job_id": job.name}
    assert ut._take_final(job, st)
    stamp = at(14, 37, winter)
    os.utime(job / "final.lock" / "result.json", (stamp, stamp))
    return st


@pytest.fixture
def cp_board(cp_home, cp_service, monkeypatch):
    # Import locally: completed_jobs still imports the legacy helpers above.
    from test_completed_jobs import board as completed_board
    b = completed_board.__wrapped__(cp_home, cp_service, monkeypatch)
    monkeypatch.setattr(ut, "max_wait_minutes", lambda: 120)
    monkeypatch.setattr(ut, "reattach_grace_minutes", lambda: 10)
    monkeypatch.setattr(ut, "_kill_command", lambda *a: None)
    return b


def enroll(b):
    from test_completed_jobs import enroll as explicit_enroll
    return explicit_enroll(b)


def closed_rows(b, status="withdrawn"):
    from test_completed_jobs import assert_receipt
    return assert_receipt(b, "expired-closed" if status == "withdrawn" else status)


def fail_comments(b, *, once=False):
    """Real CP transaction failure, not a classifier/authority replacement."""
    name = 'ut_closed_' + uuid.uuid4().hex
    # nextval survives rollback, so precisely one transaction can fail.
    sequence = f"CREATE SEQUENCE {name}_seq;" if once else ""
    condition = f" AND nextval('{name}_seq')=1" if once else ""
    b.sql(f"""{sequence}
        CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF NEW.card_id='{b.card}'{condition} THEN
        RAISE EXCEPTION 'injected comment failure'; END IF; RETURN NEW; END $$;
        CREATE TRIGGER {name} BEFORE INSERT ON card_comments
        FOR EACH ROW EXECUTE FUNCTION {name}();""")
    def remove():
        b.sql(f"DROP TRIGGER {name} ON card_comments; DROP FUNCTION {name}();" +
              (f"DROP SEQUENCE {name}_seq;" if once else ""))
    return remove


@pytest.mark.parametrize("status,reason", [("withdrawn", "expired after 120 min; ask again if still needed"),
                                           ("abandoned", "the terminal window closed before the command finished"),
                                           ("failed", "could not open a terminal window")])
@pytest.mark.parametrize("entry", ["watch_once", "sweep"])
def test_closed_ask_reconciles_once_preserving_every_other_field(cp_board, status, reason, entry):
    b = cp_board
    enroll(b)
    st = final(b.job, status, reason)
    before = b.snapshot()
    for _ in range(2):
        if entry == "sweep":
            ut.sweep_jobs()
        else:
            assert ut.watch_once(b.job, {}) == st
    after = closed_rows(b, status)
    for table in ('cards', 'card_runs', 'card_holds', 'terminal_job_bindings'):
        assert before[table] == after[table]
    old, new = dict(before['session_asks'][0]), dict(after['session_asks'][0])
    question = new.pop('question')
    original = old.pop('question')
    assert new == old
    assert question.startswith(original)
    assert all(x in question for x in (b.job.name, reason, '14:37 PDT'))
    comment = after['card_comments'][0]['body']
    assert all(x in comment for x in (b.job.name, reason, '2026-10-15T14:37:00-07:00'))
    assert len(after['card_events']) == len(before['card_events']) + 1
    assert len(after['state_events']) == len(before['state_events']) + 1
    stable = b.snapshot()
    ut.watch_once(b.job, {})
    ut.sweep_jobs()
    assert b.snapshot() == stable
    assert ut.read_status(b.job) == st


def test_winter_uses_pst(cp_board):
    b = cp_board
    enroll(b)
    final(b.job, winter=True)
    ut.watch_once(b.job, {})
    rows = closed_rows(b)
    assert '14:37 PST' in rows['session_asks'][0]['question']
    assert '2026-01-15T14:37:00-08:00' in rows['card_comments'][0]['body']


@pytest.mark.parametrize("state,current", [("ready", None), ("done", None), ("archived", None),
                                           ("triage", None), ("blocked", 8)])
def test_nonparked_owner_has_zero_writes(cp_board, state, current):
    b = cp_board
    enroll(b)
    run = "NULL" if current is None else "'" + b.request['originating_run_id'] + "'"
    b.sql(f"UPDATE cards SET status='{state}',current_run_id={run},version=version+1 WHERE id='{b.card}'")
    final(b.job)
    before = b.snapshot()
    ut.sweep_jobs()
    assert b.snapshot() == before
    assert not (b.job / 'terminal-result-receipt.json').exists()


@pytest.mark.parametrize("kind", ["later_attachment", "worker", "fenced", "no_request", "ran", "declined", "manual_withdraw"])
def test_ineligible_jobs_have_zero_writes(cp_board, monkeypatch, kind):
    b = cp_board
    # Completed results have their own explicit enrollment contract. Unbound
    # results cannot acquire closed-window authority merely from prose.
    if kind not in ('ran', 'declined'):
        enroll(b)
    st = final(b.job, "ran" if kind == "ran" else "declined" if kind == "declined" else "withdrawn",
               "no longer needed" if kind == "manual_withdraw" else "expired after 120 min; ask again if still needed")
    if kind == "later_attachment":
        b.sql(f"""INSERT INTO card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at,ended_at)
          VALUES ('{uuid.uuid4()}','{b.card}','worker','{uuid.uuid4()}','done','{b.session}',now(),now(),now(),now())""")
    elif kind == "worker":
        monkeypatch.setenv("HERMES_KANBAN_TASK", b.card)
    elif kind == "fenced":
        monkeypatch.setenv("HERMES_DELEGATED_CHILD_CONTEXT", "1")
        from agent.delegation_context import is_delegated_child_process_context
        assert is_delegated_child_process_context()
    elif kind == "no_request":
        b.sql(f"UPDATE session_asks SET state='released' WHERE id='{b.ask}'")
    before = b.snapshot()
    ut.watch_once(b.job, {})
    assert b.snapshot() == before
    assert ut.read_status(b.job) == st


def test_failed_comment_rolls_back_then_final_path_retries(cp_board, caplog):
    b = cp_board
    enroll(b)
    st = final(b.job)
    before = b.snapshot()
    remove = fail_comments(b)
    try:
        assert ut.watch_once(b.job, {}) == st
        assert b.snapshot() == before
        assert not (b.job / 'terminal-result-receipt.json').exists()
        assert 'reconciliation failed' in caplog.text
    finally:
        remove()
    ut.watch_once(b.job, {})
    closed_rows(b)


@pytest.mark.parametrize("cause", ["expiry", "dead_window", "no_window", "failed_open"])
def test_new_terminal_outcome_propagates(cp_board, monkeypatch, cause):
    b = cp_board
    enroll(b)
    meta = json.loads((b.job / 'meta.json').read_text())
    meta['created'] = 1
    (b.job / 'meta.json').write_text(json.dumps(meta))
    if cause in ('expiry', 'dead_window'):
        (b.job / 'opened').write_text('12345\n')
        monkeypatch.setattr(ut, '_runner_gone', lambda *a: cause == 'dead_window')
    if cause == 'failed_open':
        ut.fail_job(b.job, 'could not open a terminal window')
    result = ut.watch_once(b.job, {})
    status = {'expiry': 'withdrawn', 'dead_window': 'abandoned', 'no_window': 'abandoned', 'failed_open': 'failed'}[cause]
    assert result['status'] == status
    from test_completed_jobs import assert_receipt
    assert_receipt(b, 'expired-closed' if status == 'withdrawn' else status,
                   seeded_opened=cause in ('expiry', 'dead_window'))
    if cause in ('expiry', 'dead_window'):
        assert (b.job / 'opened').read_text() == '12345\n'


def test_loaded_core_modules_are_never_replaced(cp_board, monkeypatch):
    import hermes_cli
    import persistence_assembly
    originals = {name: sys.modules[name] for name in ('hermes_cli', 'persistence_assembly')}
    monkeypatch.setenv('HERMES_USER_TERMINAL_CORE_ROOT', '/does/not/exist')
    enroll(cp_board)
    final(cp_board.job)
    ut.watch_once(cp_board.job, {})
    closed_rows(cp_board)
    assert all(sys.modules[name] is module for name, module in originals.items())


def production_python(core: Path) -> str | None:
    """The interpreter watchdog.sh execs: the plugin writes the gateway's own sys.executable
    (ut.watchdog_python), and the gateway runs the launcher's runtime Python, re-exec'd into its
    signed twin when one matches (hermes_cli._launchers.signed_python_app). Resolve it the same way,
    never as this test runner's interpreter. HERMES_USER_TERMINAL_WATCHDOG_PYTHON overrides."""
    override = os.environ.get("HERMES_USER_TERMINAL_WATCHDOG_PYTHON")
    if override:
        return override if Path(override).is_file() else None
    launcher = core / ".hermes" / "bin" / "hermes"
    if not launcher.is_file():
        return None
    out = subprocess.run([str(launcher), "--print-runtime-command"], capture_output=True, text=True, timeout=120)
    try:
        store = Path(json.loads(out.stdout)[0])
    except (ValueError, IndexError, TypeError):
        return None
    try:
        from hermes_cli._launchers import signed_python_app
        exe = signed_python_app(store) or store
    except ImportError:
        exe = store
    return str(exe) if exe.is_file() else None


def watchdog_env(core: Path, python: str) -> dict:
    """Environment for a standalone watchdog subprocess: no inherited PYTHONPATH, core found only
    through HERMES_USER_TERMINAL_CORE_ROOT. Production's interpreter gets core's dependencies from
    the committed environment under the Hermes home; an isolated test HOME (scripts/test-all, env -i)
    has none, and the runner supplied them only through PYTHONPATH site-packages. So when the child
    is this runner's own interpreter, forward those dependency entries alone (never core or a repo)."""
    env = ut.watchdog_environment()
    env["HERMES_USER_TERMINAL_CORE_ROOT"] = str(core)
    env.pop("PYTHONPATH", None)
    if os.path.realpath(python) == os.path.realpath(sys.executable):
        deps = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if Path(p).name == "site-packages"]
        if deps:
            env["PYTHONPATH"] = os.pathsep.join(deps)
    return env


def test_standalone_watchdog_bootstraps_real_core(cp_board):
    import hermes_cli
    b = cp_board
    enroll(b)
    final(b.job)
    core = Path(hermes_cli.__file__).resolve().parent.parent
    env = watchdog_env(core, sys.executable)
    for _ in range(2):
        result = subprocess.run([sys.executable, str(SOURCE), '--watchdog', str(b.job)],
                                env=env, text=True, capture_output=True, timeout=60)
        assert result.returncode == 0, result.stderr
        closed_rows(b)


UNRELATED = {**REQUEST, "action": "Pick A or B for the schema. Unblock = A; archive = B."}


@pytest.mark.parametrize("later_run", [7, 8, None])
def test_old_job_never_rewrites_a_later_unrelated_ask(cp_board, later_run):
    b = cp_board
    enroll(b)
    b.sql(f"UPDATE cards SET status='running',current_run_id='{b.request['originating_run_id']}' WHERE id='{b.card}'")
    final(b.job, 'failed', 'could not open a terminal window')
    ut.sweep_jobs()
    assert not b.snapshot()['card_comments']
    b.sql(f"UPDATE cards SET status='blocked',current_run_id=NULL WHERE id='{b.card}'; "
          f"UPDATE session_asks SET question='{UNRELATED['action']}' WHERE id='{b.ask}'")
    if later_run == 8:
        b.sql(f"""INSERT INTO card_runs(id,card_id,worker_id,lease_token,status,session_id,lease_expires_at,max_runtime_at,started_at,ended_at)
          VALUES ('{uuid.uuid4()}','{b.card}','worker','{uuid.uuid4()}','blocked','{b.session}',now(),now(),now(),now())""")
    before = b.snapshot()
    ut.sweep_jobs()
    ut.sweep_jobs()
    assert b.snapshot() == before


@pytest.mark.parametrize("case", ["no_block_event", "block_before_window", "other_run_in_window"])
def test_ask_not_set_during_this_window_has_zero_writes(cp_board, case):
    b = cp_board
    # Historical event timing is no longer authority: an exact typed binding
    # must exist, regardless of how plausible an old window/event looks.
    if case == 'block_before_window':
        b.sql(f"UPDATE card_runs SET started_at=now()-interval '1 day', ended_at=now()-interval '23 hours' WHERE id='{b.request['originating_run_id']}'")
    elif case == 'other_run_in_window':
        b.sql(f"UPDATE session_asks SET question='Another run requires authentication' WHERE id='{b.ask}'")
    final(b.job)
    before = b.snapshot()
    ut.sweep_jobs()
    assert b.snapshot() == before
    assert not (b.job / 'terminal-enrollment.json').exists()


def test_own_amendment_does_not_hide_the_binding_block(cp_board):
    b = cp_board
    enroll(b)
    final(b.job)
    ut.sweep_jobs()
    rows = closed_rows(b)
    assert rows['card_events'][-1]['actor'] == 'producer-terminal'
    before = b.snapshot()
    ut.sweep_jobs()
    assert b.snapshot() == before
    # A changed final result cannot replace an already receipted payload.
    path = b.job / 'final.lock/result.json'
    changed = {**ut.read_status(b.job), 'reason': 'a changed final result'}
    path.write_text(json.dumps(changed))
    assert not ut._reconcile_terminal(b.job, changed)
    assert b.snapshot() == before


def test_classifier_without_nested_opt_in_still_reconciles(cp_board, caplog):
    # There is no retired classifier on this path: exercise the real server's
    # atomic comment/event/ask transaction and exact receipt readback instead.
    b = cp_board
    enroll(b)
    st = final(b.job)
    assert ut.watch_once(b.job, {}) == st
    assert 'reconciliation failed' not in caplog.text
    rows = closed_rows(b)
    assert '14:37 PDT' in rows['session_asks'][0]['question']


def test_watchdog_retries_a_failed_reconcile_within_its_window(cp_board, monkeypatch, caplog):
    b = cp_board
    enroll(b)
    final(b.job)
    caplog.set_level('INFO', logger='user_terminal')
    remove = fail_comments(b, once=True)
    monkeypatch.setattr(ut, 'RECONCILE_RETRY_INTERVAL_S', 0.05)
    monkeypatch.setattr(ut, 'RECONCILE_RETRY_WINDOW_S', 5.0)
    try:
        ut.watchdog(b.job, interval=0.05, max_s=2)
        closed_rows(b)
        assert caplog.text.count('reconciliation failed') == 1
        assert 'succeeded on retry' in caplog.text
    finally:
        remove()


def test_watchdog_retry_gives_up_after_its_window(cp_board, monkeypatch, caplog):
    b = cp_board
    enroll(b)
    final(b.job)
    before = b.snapshot()
    remove = fail_comments(b)
    monkeypatch.setattr(ut, 'RECONCILE_RETRY_INTERVAL_S', 0.05)
    monkeypatch.setattr(ut, 'RECONCILE_RETRY_WINDOW_S', 0.3)
    try:
        ut.watchdog(b.job, interval=0.05, max_s=2)
        assert caplog.text.count('reconciliation failed') >= 3
        assert 'leaving it to the next sweep' in caplog.text
        assert b.snapshot() == before
    finally:
        remove()


def test_block_landing_between_check_and_classify_keeps_the_newer_ask(cp_board, monkeypatch):
    from persistence.aurora._completions import AuroraCompletions
    b = cp_board
    enroll(b)
    final(b.job)
    real = AuroraCompletions.reconcile_terminal
    def interleave(self, **kwargs):
        # Commit a real newer ask immediately before the authenticated CAS.
        b.sql(f"UPDATE session_asks SET question='{UNRELATED['action']}' WHERE id='{b.ask}'")
        return real(self, **kwargs)
    monkeypatch.setattr(AuroraCompletions, 'reconcile_terminal', interleave)
    ut.watch_once(b.job, {})
    assert b.snapshot()['session_asks'][0]['question'] == UNRELATED['action']
    before = b.snapshot()
    ut.sweep_jobs()
    assert b.snapshot() == before


def test_watchdog_waits_out_a_busy_board_the_sweep_does_not(cp_board, monkeypatch):
    """Real PostgreSQL lock contention: bounded sweep, watchdog retry to success."""
    b = cp_board
    enroll(b)
    final(b.job)
    # A separate connection owns the lock; CP NOWAIT must not fake success.
    marker = b.home / 'locked'
    script = f"BEGIN; SELECT id FROM cards WHERE id='{b.card}' FOR UPDATE;\n\\! touch {marker}\nSELECT pg_sleep(1.0); COMMIT;"
    proc = subprocess.Popen([b.service.psql, b.service.database_url, '-v', 'ON_ERROR_STOP=1'],
                            env=b.service.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    proc.stdin.write(script)
    proc.stdin.close()
    deadline = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    try:
        assert marker.exists()
        before = b.snapshot()
        ut.sweep_jobs()
        assert b.snapshot() == before
        monkeypatch.setattr(ut, 'RECONCILE_RETRY_INTERVAL_S', 0.05)
        monkeypatch.setattr(ut, 'RECONCILE_RETRY_WINDOW_S', 3.0)
        ut.watchdog(b.job, interval=0.05, max_s=3)
        closed_rows(b)
        assert ut.WATCHDOG_BUSY_TIMEOUT_S == 30.0
    finally:
        proc.wait(timeout=10)
        assert proc.returncode == 0, proc.stderr.read()
