import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('latency_aurora_fixture', ROOT/'__init__.py', submodule_search_locations=[str(ROOT)])
pkg = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pkg
spec.loader.exec_module(pkg)
from latency_aurora_fixture import collectors, sampler
from latency_aurora_fixture.store import Store


def definition(id, start, end, source='state', **extra):
    return dict(id=id, start=start, end=end, source=source, **extra)


class AuroraAndHistMinTests(unittest.TestCase):
    def test_failed_pg_open_retries_after_cooldown(self):
        from latency_aurora_fixture import store as module, pg_store
        fake = object()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'HERMES_LATENCY_DATABASE_URL': 'postgresql://127.0.0.1/retry_test',
        }, clear=True), patch.object(module.time, 'monotonic', side_effect=[0, 0, 1, 61]), \
             patch.object(pg_store, 'PgStore', side_effect=[TimeoutError(), fake]) as pg:
            with self.assertRaises(RuntimeError):
                module.open_store(tmp)
            with self.assertRaises(RuntimeError):
                module.open_store(tmp)
            self.assertIs(module.open_store(tmp), fake)
            self.assertEqual(pg.call_count, 2)
            self.assertEqual(pg.call_args.kwargs['connect_timeout'], 2)
            module._PG_STORES.clear()

    def test_upgrade_marks_partial_minute_windows_explicitly(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'series.sqlite'
            st = Store(path)
            st.ingest([dict(id='old', metric='m', start=100, dur_ms=5, host='h', gateway='g')])
            with sqlite3.connect(path) as db:
                db.execute('DELETE FROM metadata WHERE key="hist_min_since"')
                db.execute('DELETE FROM hist_min')
            with patch('latency_aurora_fixture.store.time.time', return_value=200):
                upgraded = Store(path)
            upgraded.ingest([dict(id='new', metric='m', start=250, dur_ms=8, host='h', gateway='g')])
            self.assertFalse(upgraded.view('m', 0, 300)['minute_coverage']['complete'])
            self.assertTrue(upgraded.view('m', 240, 300)['minute_coverage']['complete'])

    def test_unrelated_database_environment_never_selects_pg(self):
        from latency_aurora_fixture import store as module
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'DATABASE_URL': 'postgresql://127.0.0.1/unrelated',
            'HERMES_CP_DATABASE_URL': 'postgresql://127.0.0.1/unrelated',
        }, clear=True):
            self.assertIsNone(module.resolve_pg_dsn(tmp))
            self.assertIsInstance(module.open_store(tmp), Store)
            (Path(tmp)/'aurora-cp.env').write_text('DATABASE_URL=postgresql://127.0.0.1/unrelated\n')
            self.assertIsNone(module.resolve_pg_dsn(tmp))

    def test_worker_retries_store_open_failure_and_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker = sampler.Worker(tmp)
            fake = object()
            def wait(seconds):
                if opened.call_count >= 2:
                    worker.stop_event.set()
            with patch.object(sampler, 'open_store', side_effect=[ModuleNotFoundError('psycopg'), fake]) as opened, \
                 patch.object(sampler, 'cycle', return_value={}) as cycle, \
                 patch.object(worker.stop_event, 'wait', side_effect=wait):
                worker.run()
            self.assertEqual(opened.call_count, 2)
            cycle.assert_called_once_with(worker.root, fake, include_github=True)

    def test_pg_open_failure_is_cooled_down_and_never_reads_sqlite(self):
        from latency_aurora_fixture import store as module, pg_store
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'HERMES_LATENCY_DATABASE_URL': 'postgresql://127.0.0.1/failure_test',
        }, clear=True), patch.object(pg_store, 'PgStore', side_effect=ModuleNotFoundError('private DSN')) as pg:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, '^latency PostgreSQL unavailable$') as cm:
                    module.open_store(tmp)
                self.assertEqual(getattr(cm.exception, 'reason', None), 'missing_driver')
            self.assertEqual(pg.call_count, 1)
            self.assertFalse((Path(tmp)/'cache/latency/series.sqlite').exists())

    def test_worker_deduplicates_repeated_missing_driver_warnings_and_logs_recovery(self):
        from urllib.error import URLError
        from latency_aurora_fixture import store as module
        with tempfile.TemporaryDirectory() as tmp:
            worker = sampler.Worker(tmp)
            fake = object()
            calls = [
                module.StoreUnavailable(reason='missing_driver'),
                module.StoreUnavailable(reason='missing_driver'),
                URLError(OSError('secret-host-credentials')),
                URLError(OSError('secret-host-credentials')),
                fake,
                module.StoreUnavailable(reason='missing_driver'),
            ]
            def wait(seconds):
                if opened.call_count >= len(calls):
                    worker.stop_event.set()
            with patch.object(sampler, 'open_store', side_effect=calls) as opened, \
                 patch.object(sampler, 'cycle', return_value={}) as cycle, \
                 patch.object(worker.stop_event, 'wait', side_effect=wait), \
                 patch.object(sampler._log, 'warning') as warn, \
                 patch.object(sampler._log, 'debug') as debug, \
                 patch.object(sampler._log, 'info') as info:
                worker.run()
            self.assertEqual(opened.call_count, 6)
            cycle.assert_called_once_with(worker.root, fake, include_github=True)
            # 1: missing_driver warns once; 2: suppressed to debug;
            # 3: URLError warns once (new failure key); 4: suppressed to debug without leaking .reason;
            # 5: recovery logs info; 6: missing_driver warns again.
            self.assertEqual(warn.call_count, 3)
            self.assertIn('psycopg is not installed', warn.call_args_list[0].args[0])
            self.assertEqual(debug.call_count, 2)
            for call in (*warn.call_args_list, *debug.call_args_list):
                self.assertNotIn('secret-host-credentials', ' '.join(str(a) for a in call.args))
            info.assert_called_once_with('latency collector recovered')

    def test_primary_skips_decision_collector_and_sqlite_board(self):
        from latency_aurora_fixture import decisions
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'HERMES_AURORA_PRIMARY': '1'}, clear=True):
            root = Path(tmp)
            (root/'kanban.db').touch()
            with patch.object(sampler, 'open_store', return_value=Store(root/'test.sqlite')), \
                 patch.object(collectors, 'collect_board') as board, \
                 patch.object(collectors, 'collect_aurora_board', return_value=0), \
                 patch.object(collectors, 'collect_aurora_state', return_value=0), \
                 patch.object(decisions, 'definitions_for', return_value=[{'id': 'decision.test'}]), \
                 patch.object(decisions, 'collect', return_value=0) as decision:
                sampler.cycle(root, include_github=False)
            board.assert_not_called()
            decision.assert_not_called()

    def test_reconcile_bounds_hist_min_to_2h_window_and_agrees_with_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'series.sqlite')
            now = 1_800_000_000.0
            old_samples = [
                dict(id=f'old-{i}', metric='card_queue', start=now - 86400 * (1 + i % 10) - i * 60,
                     dur_ms=500 + i, host='hub', gateway='hub', attrs={'card': f't_old_{i}'})
                for i in range(50)
            ]
            recent_samples = [
                dict(id=f'new-{i}', metric='card_queue', start=now - 600 - i * 120,
                     dur_ms=250 + i, host='hub', gateway='hub', attrs={'card': f't_new_{i}'})
                for i in range(4)
            ]
            store.reconcile(old_samples + recent_samples, ['card_queue'], 'kanban:test', {'at': now}, [], now=now)
            with sqlite3.connect(store.path) as db:
                contrib_count = db.execute('SELECT COUNT(*) FROM contributions WHERE metric=?', ('card_queue',)).fetchone()[0]
                hist_min_count = db.execute('SELECT COUNT(*) FROM hist_min WHERE metric=?', ('card_queue',)).fetchone()[0]
            self.assertEqual(contrib_count, 54)
            self.assertEqual(hist_min_count, 4, 'hist_min must only hold the 2h window, not all-time contributions')

            # prune(now) must leave hist_min intact so the next reconcile() sees zero drift.
            store.prune(now)
            with sqlite3.connect(store.path) as db:
                after_prune = db.execute('SELECT COUNT(*) FROM hist_min WHERE metric=?', ('card_queue',)).fetchone()[0]
            self.assertEqual(after_prune, 4)

            # Spy on DELETE FROM hist_min during a steady-state reconcile: must not rewrite hist_min.
            deletes = []
            real_connect = sqlite3.connect

            class Cursor(sqlite3.Cursor):
                def execute(self, sql, parameters=()):
                    if 'DELETE FROM hist_min WHERE metric=?' == sql.strip():
                        deletes.append(sql)
                    return super().execute(sql, parameters)

            class Connection(sqlite3.Connection):
                def execute(self, sql, parameters=()):
                    return self.cursor(factory=Cursor).execute(sql, parameters)

            with patch.object(sys.modules[Store.__module__].sqlite3, 'connect',
                              side_effect=lambda *a, **kw: real_connect(*a, factory=Connection, **kw)):
                changed = store.reconcile([], ['card_queue'], 'kanban:test', {'at': now}, [], now=now)
            self.assertEqual(changed, 0)
            self.assertEqual(deletes, [], 'steady-state reconcile must not wipe and rewrite hist_min')

    def test_sub_hour_view_does_not_bleed_older_hour_samples_when_hist_min_is_empty_for_10m(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'series.sqlite')
            # Place one sample 40 minutes ago in the same UTC hour, and another metric's sample 50m ago
            # so hist_min covers the window.
            base_hour = 1_800_000_000 // 3600 * 3600
            now = base_hour + 3000.0  # :50 past the hour
            store.ingest([
                dict(id='m1', metric='card_queue', start=base_hour + 600, dur_ms=500, host='h', gateway='g', attrs={}),
                dict(id='m2', metric='other', start=base_hour + 300, dur_ms=100, host='h', gateway='g', attrs={}),
            ])
            v10 = store.view('card_queue', now - 600, now)
            self.assertEqual(v10['n'], 0, '40m-old sample must not leak into 10m view via hourly hist fallback')
            v1h = store.view('card_queue', now - 3600, now)
            self.assertEqual(v1h['n'], 1)

    def test_collect_aurora_state_handles_list_tool_calls_iso_timestamps_and_sqlite_dedupe(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'series.sqlite')
            state_db = Path(tmp)/'state.db'
            db = sqlite3.connect(state_db)
            db.executescript('''CREATE TABLE sessions(id TEXT,source TEXT);
                INSERT INTO sessions VALUES ('s1','desktop');
                CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content TEXT,
                tool_call_id TEXT,tool_calls TEXT,tool_name TEXT,timestamp REAL,finish_reason TEXT,
                display_kind TEXT,message_uid TEXT);''')
            # Seed s1 turn 1 in SQLite with the same message_uid Aurora has.
            t0 = 1796054400.0  # 2026-11-30T16:00:00Z
            db.execute(
                'INSERT INTO messages VALUES (1,"s1","user","hello",NULL,NULL,NULL,?,NULL,NULL,"uid-u1")',
                (t0,),
            )
            db.execute(
                'INSERT INTO messages VALUES (2,"s1","assistant","hi",NULL,NULL,NULL,?,"stop",NULL,"uid-a1")',
                (t0 + 2.0,),
            )
            db.commit()
            db.close()

            defs = [
                definition('turn_first', 'typed_user', 'first_assistant'),
                definition('turn_final', 'typed_user', 'explicit_final'),
                definition('tool_kanban_show', 'kanban_show', 'tool_result'),
            ]
            now = t0 + 1800.0
            collectors.collect_state(state_db, store, defs, t0 - 3600, now, 'hub', 'hub', 'default')
            self.assertEqual(store.view('turn_first', t0 - 3600, now)['n'], 1)

            # Aurora has BOTH the SQLite turn (same message_uid) AND a brand-new Aurora-only turn with list tool_calls.
            aurora_data = {
                '/v1/sessions?source=desktop&order=recent&min_messages=1&limit=200&include_archived=true': {
                    'sessions': [
                        {'id': 's1', 'source': 'desktop', 'last_activity_at': '2026-11-30T16:10:00+00:00', 'message_count': 5},
                    ]
                },
                '/v1/sessions/s1/messages?order=latest&limit=2000&channel=chat': {
                    'messages': [
                        {'id': 10, 'session_id': 's1', 'role': 'user', 'content': 'hello', 'created_at': '2026-11-30T16:00:00+00:00', 'message_uid': 'uid-u1'},
                        {'id': 11, 'session_id': 's1', 'role': 'assistant', 'content': 'hi', 'created_at': '2026-11-30T16:00:02+00:00', 'finish_reason': 'stop', 'message_uid': 'uid-a1'},
                        {'id': 12, 'session_id': 's1', 'role': 'user', 'content': 'show card', 'created_at': '2026-11-30T16:05:00+00:00', 'message_uid': 'uid-u2'},
                        {'id': 13, 'session_id': 's1', 'role': 'assistant', 'content': '', 'created_at': '2026-11-30T16:05:03+00:00',
                         'tool_calls': [{'id': 'tc-1', 'function': {'name': 'kanban_show'}}], 'finish_reason': 'tool_calls', 'message_uid': 'uid-a2'},
                        {'id': 14, 'session_id': 's1', 'role': 'tool', 'content': '{}', 'tool_call_id': 'tc-1', 'tool_name': 'kanban_show',
                         'created_at': '2026-11-30T16:05:04+00:00', 'message_uid': 'uid-t2'},
                        {'id': 15, 'session_id': 's1', 'role': 'assistant', 'content': 'done', 'created_at': '2026-11-30T16:05:06+00:00',
                         'finish_reason': 'stop', 'message_uid': 'uid-a3'},
                    ]
                },
            }
            calls = []
            def fake_fetch(path):
                calls.append(path)
                return aurora_data[path]

            shared_src = 'state:' + str(state_db.resolve())
            inserted = collectors.collect_aurora_state(
                'http://127.0.0.1:8780', 'tok', store, defs, t0 - 3600, now,
                'hub', 'hub', 'default', source_id=shared_src, fetch=fake_fetch,
            )
            self.assertGreater(inserted, 0)
            # s1 turn 1 was deduplicated (NOT double-counted), s1 turn 2 was added -> total 2 turns + 1 tool_kanban_show.
            self.assertEqual(store.view('turn_first', t0 - 3600, now)['n'], 2)
            self.assertEqual(store.view('turn_final', t0 - 3600, now)['n'], 2)
            self.assertEqual(store.view('tool_kanban_show', t0 - 3600, now)['n'], 1)
            self.assertEqual(store.view('tool_kanban_show', now - 3600, now)['n'], 1)

            # Second run with unchanged session watermark skips fetching /messages.
            calls.clear()
            inserted2 = collectors.collect_aurora_state(
                'http://127.0.0.1:8780', 'tok', store, defs, t0 - 3600, now,
                'hub', 'hub', 'default', source_id=shared_src, fetch=fake_fetch,
            )
            self.assertEqual(inserted2, 0)
            self.assertEqual(len(calls), 1, 'unchanged session must not re-fetch /messages')

    def test_collect_aurora_board_populates_card_queue_and_card_create_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'series.sqlite')
            now = 1796056200.0  # 2026-11-30T16:30:00Z
            defs = [
                definition('card_queue', 'created', 'claimed', source='kanban'),
                definition('card_create_done', 'created', 'completed', source='kanban'),
            ]
            cards_resp = {
                'cards': [
                    {
                        'id': 't_aurora_1',
                        'status': 'done',
                        'created_at': '2026-11-30T16:10:00+00:00',
                        'started_at': '2026-11-30T16:10:15+00:00',
                        'completed_at': '2026-11-30T16:15:00+00:00',
                    },
                    {
                        'id': 't_aurora_2',
                        'status': 'running',
                        'created_at': '2026-11-30T16:20:00+00:00',
                        'started_at': '2026-11-30T16:20:30+00:00',
                        'completed_at': None,
                    },
                ]
            }
            changed = collectors.collect_aurora_board(
                'http://127.0.0.1:8780', 'tok', store, defs, now - 3600, now,
                'hub', 'hub', 'default', 'default', fetch=lambda p: cards_resp,
            )
            self.assertEqual(changed, 3)
            q = store.view('card_queue', now - 3600, now)
            d = store.view('card_create_done', now - 3600, now)
            self.assertEqual(q['n'], 2)
            self.assertEqual(d['n'], 1)
            self.assertGreaterEqual(d['p50'], 300_000)

    def test_sampler_cycle_wires_aurora_collectors_when_env_flags_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {
                'HERMES_AURORA_SESSIONS': '1',
                'HERMES_AURORA_KANBAN': '1',
                'HERMES_AURORA_CP_URL': 'http://127.0.0.1:8780',
                'HERMES_AURORA_CP_TOKEN': 'secret',
            }
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(collectors, 'collect_aurora_state', return_value=3) as mock_state, \
                 patch.object(collectors, 'collect_aurora_board', return_value=2) as mock_board:
                result = sampler.cycle(root, now=1796056200.0, include_github=False)
            self.assertEqual(mock_state.call_count, 1)
            self.assertEqual(mock_board.call_count, 1)
            self.assertEqual(result['counts']['aurora_state'], 3)
            self.assertEqual(result['counts']['aurora_kanban'], 2)
            self.assertEqual(result['errors'], {})

    def test_import_psycopg_falls_back_to_hermes_agent_venv(self):
        from latency_aurora_fixture import pg_store as pg_mod
        import builtins
        import importlib
        py_ver = f'python{sys.version_info.major}.{sys.version_info.minor}'
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / 'hermes-agent' / '.venv' / 'lib' / py_ver / 'site-packages'
            (site / 'psycopg').mkdir(parents=True)
            (site / 'psycopg' / '__init__.py').write_text('MARKER = "from_fallback"\n')
            saved_mods = {k: sys.modules.pop(k) for k in list(sys.modules) if k == 'psycopg' or k.startswith('psycopg.')}
            orig_path = list(sys.path)
            orig_import = builtins.__import__
            seen = {'calls': 0}

            def fake_import(name, *args, **kwargs):
                if name == 'psycopg' and str(site) not in sys.path:
                    seen['calls'] += 1
                    raise ModuleNotFoundError("No module named 'psycopg'")
                return orig_import(name, *args, **kwargs)

            try:
                sys.path[:] = [
                    p for p in sys.path
                    if not (Path(p) / 'psycopg').exists() and not (Path(p) / 'psycopg.py').exists()
                ]
                importlib.invalidate_caches()
                with patch.dict(os.environ, {'HERMES_HOME': tmp, 'HERMES_LATENCY_PG_SITE': ''}, clear=False), \
                     patch.object(builtins, '__import__', side_effect=fake_import):
                    mod = pg_mod._import_psycopg()
                self.assertEqual(getattr(mod, 'MARKER', None), 'from_fallback')
                self.assertEqual(seen['calls'], 1)
                self.assertIn(str(site), sys.path)
            finally:
                sys.path[:] = orig_path
                for k in list(sys.modules):
                    if k == 'psycopg' or k.startswith('psycopg.'):
                        sys.modules.pop(k, None)
                sys.modules.update(saved_mods)
                importlib.invalidate_caches()

    def test_resolve_pg_dsn_reads_aurora_primary_from_env_file(self):
        from latency_aurora_fixture import store as module
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'aurora-cp.env').write_text('export HERMES_AURORA_PRIMARY=1\n')
            with patch.dict(os.environ, {'HERMES_AURORA_ALLOW_IN_PYTEST': '1'}, clear=True):
                self.assertEqual(module.resolve_pg_dsn(tmp), 'postgresql://127.0.0.1:5432/hermes_local')
            with patch.dict(os.environ, {'HERMES_AURORA_ALLOW_IN_PYTEST': '1', 'HERMES_AURORA_PRIMARY': '0'}, clear=True):
                self.assertIsNone(module.resolve_pg_dsn(tmp))


if __name__ == '__main__':
    unittest.main()
