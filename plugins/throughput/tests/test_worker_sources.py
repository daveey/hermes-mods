"""Stateless run homes are token sources, never another host's legacy state DB."""
import fcntl
import sqlite3
from pathlib import Path

from throughput_under_test import sampler as S
from throughput_under_test import store as ST
from throughput_under_test.store import Store
from test_sampler import M, Clock, make_state_db, rows


def setup_host(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    root = tmp_path / '.hermes'
    root.mkdir()
    work = tmp_path / 'runs'
    work.mkdir()
    monkeypatch.setenv('HERMES_WORKER_WORK_ROOT', str(work))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setattr(S, 'hermes_root', lambda: root)
    return root, work


def held_run(work, ident='run-one', tokens=100):
    run = work / ident
    db = run / '.hermes' / 'state.db'
    make_state_db(db, [('s1', 'local', M - 30, None, tokens, 0, 10, 0)])
    lock = (run / '.worker.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return db, lock


def test_host_samples_ephemeral_usage_while_legacy_reads_stay_disabled(tmp_path, monkeypatch):
    root, work = setup_host(tmp_path, monkeypatch)
    make_state_db(root / 'state.db', [('legacy', 'local', M, None, 999999, 0, 0, 0)])
    db, lock = held_run(work)
    try:
        store = Store(tmp_path / 'series.sqlite')
        clock = Clock(M + 2)
        smp = S.Sampler(root, store, registry=lambda: {'me': 'worker-1'}, clock=clock)
        smp.sample_local_tokens('worker-1', M)
        assert rows(store, 'worker-1', 'tokens_io') == []
        with sqlite3.connect(db) as c:
            c.execute('UPDATE sessions SET input_tokens=160, cache_read_tokens=25')
        clock.t += 60
        smp.sample_local_tokens('worker-1', M + 60)
        assert rows(store, 'worker-1', 'tokens_io') == [(M, 60.0)]
        assert rows(store, 'worker-1', 'tokens_cache') == [(M, 15.0)]
        assert S.state_dbs(root) == []
        try:
            S.ro_connect(root / 'state.db')
        except sqlite3.OperationalError as e:
            assert 'aurora_primary_sqlite_disabled' in str(e)
        else:
            raise AssertionError('legacy primary read was enabled')
    finally:
        lock.close()


def test_unheld_and_symlinked_workspaces_are_not_sources(tmp_path, monkeypatch):
    root, work = setup_host(tmp_path, monkeypatch)
    db, lock = held_run(work)
    try:
        assert S.token_state_dbs(root) == [db]
        (work / 'alias').symlink_to(db.parent.parent, target_is_directory=True)
        assert S.token_state_dbs(root) == [db]
        assert S.token_state_dbs(db.parent) == [db]  # an isolated run reads only itself, never its peers
    finally:
        lock.close()
    assert S.token_state_dbs(root) == []


def test_unreadable_or_finished_runs_do_not_fabricate_fresh_zero(tmp_path, monkeypatch):
    root, work = setup_host(tmp_path, monkeypatch)
    db, lock = held_run(work)
    store = Store(tmp_path / 'series.sqlite')
    smp = S.Sampler(root, store, registry=lambda: {}, clock=Clock(M + 2))
    smp.sample_local_tokens('worker-1', M)
    lock.close()
    smp.sample_local_tokens('worker-1', M + 60)
    assert rows(store, 'worker-1', 'tokens_io') == []


def test_new_run_after_baseline_counts_first_observed_usage(tmp_path, monkeypatch):
    import os
    root, work = setup_host(tmp_path, monkeypatch)
    db, first_lock = held_run(work)
    store = Store(tmp_path / 'series.sqlite')
    clock = Clock(M + 2)
    smp = S.Sampler(root, store, registry=lambda: {}, clock=clock)
    smp.sample_local_tokens('worker-1', M)
    new_db, second_lock = held_run(work, 'run-two', 70)
    os.utime(new_db.parent.parent / '.worker.lock', (M + 10, M + 10))
    try:
        clock.t += 60
        smp.sample_local_tokens('worker-1', M + 60)
        assert rows(store, 'worker-1', 'tokens_io') == [(M, 70.0)]
        clock.t += 60
        smp.sample_local_tokens('worker-1', M + 120)
        assert rows(store, 'worker-1', 'tokens_io')[-1] == (M + 60, 0.0)
    finally:
        first_lock.close()
        second_lock.close()


def test_invalid_lock_and_unreadable_db_are_not_fresh_samples(tmp_path, monkeypatch):
    import os
    root, work = setup_host(tmp_path, monkeypatch)
    db, lock = held_run(work)
    lock.close()
    lp = db.parent.parent / '.worker.lock'
    lp.unlink()
    os.mkfifo(lp)
    assert S.token_state_dbs(root) == []  # nonblocking, not a regular lock
    lp.unlink()
    lock = lp.open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        db.write_bytes(b'not a database')
        store = Store(tmp_path / 'series.sqlite')
        smp = S.Sampler(root, store, registry=lambda: {}, clock=Clock(M + 2))
        smp.sample_local_tokens('worker-1', M)
        smp.sample_local_tokens('worker-1', M + 60)
        assert rows(store, 'worker-1', 'tokens_io') == []
    finally:
        lock.close()


def test_stateless_host_uses_aurora_sink_without_session_primary(tmp_path, monkeypatch):
    root, work = setup_host(tmp_path, monkeypatch)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    monkeypatch.setenv('HERMES_AURORA_KANBAN', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'https://example.invalid')
    monkeypatch.setenv('HERMES_HOME', str(root))
    monkeypatch.delenv('HERMES_AURORA_THROUGHPUT', raising=False)
    path = root / 'cache/throughput/series.sqlite'
    assert ST._aurora_throughput_config(path)[0] == 'https://example.invalid'
    make_state_db(root / 'state.db', [('legacy', 'local', M, None, 999999, 0, 0, 0)])
    assert S.token_state_dbs(root) == []  # frozen legacy counters cannot report healthy zeros
    monkeypatch.setenv('HERMES_AURORA_THROUGHPUT', '0')
    assert ST._aurora_throughput_config(path)[0] == 'https://example.invalid'  # no live SQLite opt-out


def test_aurora_gateway_identity_cache_is_host_scoped(tmp_path, monkeypatch):
    from types import SimpleNamespace
    meta = {'me': 'worker-2'}
    store = SimpleNamespace(_aurora=('unused', '', 'default'), get_meta=meta.get,
                            set_meta=lambda k, v: meta.__setitem__(k, v))
    monkeypatch.setattr(S.socket, 'gethostname', lambda: 'hermes-worker-1')
    smp = S.Sampler(tmp_path, store=store)
    assert smp.me(None) == 'worker-1'
    assert smp.me({'me': 'worker-1'}) == 'worker-1'
    meta['me'] = 'worker-9'
    assert smp.me(None) == 'worker-1'
    assert meta['me:hermes-worker-1'] == 'worker-1'


def test_cleanup_after_incremental_read_keeps_delta_baseline(tmp_path, monkeypatch):
    import shutil
    root, work = setup_host(tmp_path, monkeypatch)
    db, lock = held_run(work)
    store = Store(tmp_path / 'series.sqlite')
    clock = Clock(M + 2)
    smp = S.Sampler(root, store, registry=lambda: {}, clock=clock)
    smp.sample_local_tokens('worker-1', M)
    smp._cursors[str(db)] = object()
    def read_then_cleanup(*args):
        shutil.rmtree(db.parent.parent)
        return {'s1': (160, 25)}, None
    monkeypatch.setattr(S, 'read_incremental', read_then_cleanup)
    try:
        clock.t += 60
        smp.sample_local_tokens('worker-1', M + 60)
        assert rows(store, 'worker-1', 'tokens_io') == [(M, 60.0)]
        assert rows(store, 'worker-1', 'tokens_cache') == [(M, 15.0)]
    finally:
        lock.close()
