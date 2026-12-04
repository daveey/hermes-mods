"""Current scanner read-only custody: real typed profile, SQLite RO connections,
authenticated CP GETs and immutable rule evidence. No legacy board authority.
"""
import hashlib
import sqlite3
from pathlib import Path
import pytest

pytest.importorskip('persistence_assembly')
from sr_helpers import load, PLUGIN
from test_canonical_profile_scope import store, create  # noqa: F401 (shared real-store fixture)
from test_canonical_sources import wire, NOW
from test_current_scan import clock, detail, running, iso
from test_current_producer_wait import producer
from test_current_card_wait import case as card_wait_case
from test_current_unexplained_wait import case as orphan_case
from test_current_progress import live as visibility_case

C = load('_sr_readonly_canonical', PLUGIN / 'canonical_sources.py')
S = load('_sr_readonly_scan', PLUGIN / 'scan.py')


def digest(path):
    h = hashlib.sha256()
    for suffix in ('', '-wal'):
        try:
            h.update(Path(f'{path}{suffix}').read_bytes())
        except FileNotFoundError:
            h.update(b'-')
    return h.hexdigest()


def test_a_scan_leaves_every_source_file_byte_identical(store):
    home, writer = store
    create(writer)
    # A genuine current local board is only a canary, never a CP source fallback.
    from hermes_cli.kanban_db_connect import connect
    board_path = home / 'kanban.db'
    board = connect(board_path)
    try:
        timed, timed_detail = clock()
        active, active_detail = running()
        active['id'] = 't_running'
        active['last_heartbeat_at'] = active_detail['runs'][0]['last_heartbeat_at']
        review = dict(timed, id='t_review', status='review', waits=[],
                      metadata={'aurora_native': True}, updated_at=iso(NOW-7200))
        parent = dict(review, id='t_parent', status='done', completed_at=iso(NOW-700))
        child = dict(review, id='t_child', status='todo')
        external, external_detail = producer()
        external['id'] = 't_producer'
        external['waits'][0]['card_id'] = external['id']
        rows = [timed, active, review, parent, child, external]
        histories = {'t_owned': timed_detail, 't_running': active_detail,
                     't_review': detail(review), 't_parent': detail(parent),
                     't_child': detail(child, dependencies=['t_parent']),
                     't_producer': external_detail}
        waiting_rows, waiting_histories = card_wait_case()
        waiting_rows[0]['id'] = 't_card_wait'
        waiting_rows[0]['waits'][0]['card_id'] = 't_card_wait'
        rows.extend(waiting_rows)
        histories['t_card_wait'] = waiting_histories.pop('t_owned')
        histories.update(waiting_histories)
        orphan, orphan_history = orphan_case()
        orphan['id'] = 't_orphan'
        rows.append(orphan)
        histories['t_orphan'] = orphan_history
        visibility, visibility_history = visibility_case()
        visibility['id'] = 't_visibility'
        rows.append(visibility)
        histories['t_visibility'] = visibility_history
        before = {p: digest(p) for p in (board_path, home / 'state.db')}
        changes = board.total_changes
        with wire(rows, details=histories) as (client, requests):
            with C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
                out = S.current_scan(source=src, rules=S.RULES, now=NOW)
        unavailable = {name for name, state in out['coverage'].items() if state == 'unavailable'}
        assert unavailable == {'BS-notice-undelivered'}
        assert out['coverage']['BS-notice-undelivered'] == 'unavailable'
        assert any(error['where'] == 'BS-notice-undelivered' and
                   'subscription/cursor' in error['error'] and
                   'CanonicalSources' in error['error'] for error in out['errors'])
        partial = {'BS-ready-worker-free', 'BS-broken-chain', 'BS-long-wait',
                   'BS-unexplained-wait', 'BS-no-progress'}
        assert {error['where'] for error in out['errors']} == partial | {'BS-notice-undelivered'}
        assert all(out['coverage'][name] == 'partial' for name in partial)
        assert out['coverage']['BS-long-wait'] == 'partial'
        assert out['coverage']['BS-unexplained-wait'] == 'partial'
        assert out['coverage']['BS-no-progress'] == 'partial'
        assert out['coverage']['BS-quiet-chat'] == 'retired'
        assert {f['id'] for f in out['findings']} == {
            'BS-overdue-wake', 'BS-parent-done', 'BS-stuck-run', 'BS-review-no-reviewer', 'BS-long-wait', 'BS-unexplained-wait', 'BS-no-progress'}
        assert any(f['variant'] == 'runtime_unverified' and f['card'] == 't_visibility' for f in out['findings'])
        assert any(f['variant'] == 'orphan_dependency' and f['card'] == 't_orphan' for f in out['findings'])
        assert any(f['variant'] == 'awaited_done' and f['card'] == 't_card_wait'
                   for f in out['findings'])
        assert all(not f['fix']['commands'] for f in out['findings'])
        assert all(r[0] == 'GET' for r in requests)
        assert {p: digest(p) for p in before} == before
        assert board.total_changes == changes
    finally:
        board.close()


def test_every_file_connection_used_for_owner_discovery_refuses_writes(store, monkeypatch):
    home, writer = store
    create(writer)
    connect = sqlite3.connect
    observed = []
    def observe(database, *args, **kwargs):
        conn = connect(database, *args, **kwargs)
        if 'state.db' in str(database):
            observed.append((str(database), kwargs.get('uri'), conn))
        return conn
    monkeypatch.setattr(sqlite3, 'connect', observe)
    with wire() as (client, requests), C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
        assert src.load() and src.detail('t_owned') is not None
        assert observed, 'the actual reader must open the real file, not a fixture facade'
        checked = 0
        for target, uri, conn in observed:
            from urllib.parse import parse_qs, urlsplit
            assert uri and parse_qs(urlsplit(target).query).get('mode') == ['ro']
            try:
                conn.execute('SELECT 1')
            except sqlite3.ProgrammingError:
                continue  # short-lived schema probes have already closed
            checked += 1
            with pytest.raises(sqlite3.OperationalError, match='readonly'):
                conn.execute("UPDATE sessions SET title = 'forbidden write' WHERE id = 'owned'")
        assert checked and all(r[0] == 'GET' for r in requests)
    assert writer.sessions.get('owned').title is None


def test_a_rule_that_tries_to_mutate_evidence_is_visible_error_not_a_write(store, monkeypatch):
    home, writer = store
    create(writer)
    rules = load('_sr_readonly_current_rules', PLUGIN / 'current_scan.py')
    timed, history = clock()
    attempted = []
    def mutate(e, source, wanted, now, *, clock=None):
        attempted.append(e.card['id'])
        assert not hasattr(source, 'sessions') and not hasattr(source, 'execute')
        e.card['title'] = 'forbidden write'
    monkeypatch.setattr(rules, 'diagnose', mutate)
    before = digest(home / 'state.db')
    with wire([timed], history) as (client, requests), C.open_canonical_sources(home, client=client, clock=lambda: NOW) as src:
        out = rules.scan(C, ['BS-overdue-wake'], {}, source=src, now=NOW)
    assert attempted == ['t_owned'] and out['error_count'] and not out['findings']
    assert 'TypeError' in out['errors'][0]['error']
    assert digest(home / 'state.db') == before
    assert writer.sessions.get('owned').title is None
    assert all(r[0] == 'GET' for r in requests)
