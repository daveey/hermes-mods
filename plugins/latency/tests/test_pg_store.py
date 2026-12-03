"""Real PostgreSQL integration tests for PgStore, open_store, and migrate_to_pg."""
import importlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('latency_pg_fixture', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
pkg = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pkg
spec.loader.exec_module(pkg)

store_mod = importlib.import_module(pkg.__name__ + '.store')
pg_mod = importlib.import_module(pkg.__name__ + '.pg_store')
turn_mod = importlib.import_module(pkg.__name__ + '.turn_stages')
prom_mod = importlib.import_module(pkg.__name__ + '.prometheus')
mig_mod = importlib.import_module(pkg.__name__ + '.migrate_to_pg')

TEST_PG_DSN = os.environ.get('HERMES_LATENCY_TEST_PG_DSN', 'postgresql://127.0.0.1:5432/hermes_test')


def _pg_available():
    try:
        import psycopg
        with psycopg.connect(TEST_PG_DSN, connect_timeout=2) as conn:
            conn.execute('SELECT 1')
        return True
    except Exception:
        return False


def _clean_pg(pg):
    with pg._connection() as conn:
        with conn.cursor() as cur:
            for tbl in (
                'latency_identities', 'latency_hist', 'latency_hist_min', 'latency_slow',
                'latency_cursors', 'latency_metadata', 'latency_contributions', 'latency_turn_spans',
            ):
                cur.execute(f'TRUNCATE TABLE {tbl}')


class MigrationBudgetContractTests(unittest.TestCase):
    def test_bulk_budget_is_transaction_local_after_bounded_advisory_lock(self):
        from unittest.mock import MagicMock
        fake = MagicMock()
        cur = fake._connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = ('0',)
        with tempfile.TemporaryDirectory() as tmp:
            sq = store_mod.Store(Path(tmp) / 'series.sqlite')
            with patch.object(mig_mod, '_load_pkg', return_value=pkg), \
                 patch.object(pg_mod, 'PgStore', return_value=fake):
                mig_mod.migrate(sq.path, 'postgresql://127.0.0.1/test', now=300)
        statements = [call.args[0] for call in cur.execute.call_args_list]
        self.assertEqual(statements[0], 'SELECT pg_advisory_xact_lock(%s)')
        self.assertEqual(statements[1], "SET LOCAL statement_timeout = '5min'")
        self.assertFalse(any('lock_timeout' in sql for sql in statements))
        fake.close.assert_called_once_with()


@unittest.skipUnless(_pg_available(), f'Local Postgres not reachable at {TEST_PG_DSN}')
class PgStoreIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.pg = pg_mod.PgStore(TEST_PG_DSN)
        _clean_pg(self.pg)

    def tearDown(self):
        _clean_pg(self.pg)
        self.pg.close()

    def test_export_histograms_share_persistent_counters_and_admission_across_connections(self):
        import time
        histogram = importlib.import_module(pkg.__name__ + '.histogram')
        other = pg_mod.PgStore(TEST_PG_DSN)
        try:
            first = self.pg.observe_export_histograms([('hermes_latency_seconds', {'host': 'h', 'metric': 'm'}, 1)])
            second = other.observe_export_histograms([('hermes_latency_seconds', {'host': 'h', 'metric': 'm'}, 2)])
            self.assertEqual(first[0], second[0])
            self.assertEqual(second[1][0][1]['count'], '2')
            self.assertEqual(second[1][0][1]['sum'], 3)
            self.assertEqual(first[1][0][1]['startTimeUnixNano'], second[1][0][1]['startTimeUnixNano'])
            # Holding the DB lock proves contention loses export, not counters
            # committed by the other writer, and doesn't enter a retry loop.
            with self.pg._connection() as db:
                db.execute('SELECT pg_advisory_xact_lock(%s)', (74910283749200,))
                began = time.monotonic()
                with self.assertRaises(store_mod.StoreUnavailable):
                    other.observe_export_histograms([('hermes_latency_seconds', {'host': 'h', 'metric': 'm'}, 4)])
                self.assertLess(time.monotonic() - began, 1)
            other.observe_export_histograms([('hermes_latency_seconds', {'host': f'h{i}', 'metric': 'm'}, 1)
                                             for i in range(100)])
            self.assertEqual(len(self.pg.meta_get(histogram.METADATA_NAME)['rows']), histogram.LATENCY_SERIES)
            snapshot = other.observe_export_histograms([('hermes_latency_seconds', {'host': 'new', 'metric': 'm'}, 1)])
            self.assertEqual(len(snapshot[1]), histogram.LATENCY_SERIES + len(histogram.DROP_GAUGES))  # fixed histograms plus loss gauges
            self.assertGreater(self.pg.meta_get(histogram.METADATA_NAME)['drops']['cap'], 0)
        finally:
            other.close()

    def test_bulk_migration_budget_is_local_and_replay_is_idempotent(self):
        import sqlite3
        import time
        now = time.time()
        count = 600_000
        with tempfile.TemporaryDirectory() as tmp:
            sq = store_mod.Store(Path(tmp) / 'series.sqlite')
            # Valid append-only telemetry retains identities and aggregates,
            # not one contribution per ingest-only event.
            with sqlite3.connect(sq.path) as db:
                db.executemany('INSERT INTO identities VALUES (?, ?)',
                               ((f'bulk-{i:09d}', now - 120) for i in range(count)))
                db.execute('INSERT INTO hist VALUES (?, ?, ?, ?, ?)',
                           ('ui.session_switch', 'test', int((now - 120) // 3600 * 3600), 100, count))
                db.execute('INSERT INTO hist_min VALUES (?, ?, ?, ?, ?)',
                           ('ui.session_switch', 'test', int((now - 120) // 60 * 60), 100, count))
            # Reuse the same physical pooled connection after migration so
            # restoration proves SET LOCAL, not a fresh online connection.
            with patch.object(mig_mod, '_load_pkg', return_value=pkg), \
                 patch.object(pg_mod, 'PgStore', return_value=self.pg), \
                 patch.object(self.pg, 'close'):
                first = mig_mod.migrate(sq.path, TEST_PG_DSN, now=now)
                self.assertEqual(first['latency_identities']['inserted'], count)
                second = mig_mod.migrate(sq.path, TEST_PG_DSN, now=now)
                self.assertEqual(second['latency_identities']['inserted'], 0)
                self.assertEqual(second['latency_identities']['pg_total'], count)
            with self.pg._connection() as conn:
                self.assertEqual(conn.execute('SHOW statement_timeout').fetchone()[0], '2s')
                self.assertEqual(conn.execute('SHOW lock_timeout').fetchone()[0], '2s')
            self.assertEqual(self.pg.view('ui.session_switch', now - 3600, now)['n'], count)

    def test_bulk_migration_failure_rolls_back_all_copied_rows_and_budget(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            sq = store_mod.Store(Path(tmp) / 'series.sqlite')
            with sqlite3.connect(sq.path) as db:
                db.execute("INSERT INTO identities VALUES ('valid-before-failure', 100)")
                # Fail in a later table, after the identity INSERT succeeded.
                db.execute("INSERT INTO hist VALUES ('bad', 'test', 0, 1, 'not-an-integer')")
            with patch.object(mig_mod, '_load_pkg', return_value=pkg), \
                 patch.object(pg_mod, 'PgStore', return_value=self.pg), \
                 patch.object(self.pg, 'close'):
                with self.assertRaises(store_mod.StoreUnavailable):
                    mig_mod.migrate(sq.path, TEST_PG_DSN, now=300)
            with self.pg._connection() as conn:
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM latency_identities').fetchone()[0], 0)
                self.assertEqual(conn.execute('SHOW statement_timeout').fetchone()[0], '2s')
                self.assertEqual(conn.execute('SHOW lock_timeout').fetchone()[0], '2s')

    def test_migration_preserves_partial_minute_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            sq = store_mod.Store(Path(tmp)/'series.sqlite')
            sq.meta_set('hist_min_since', 200)
            mig_mod.migrate(sq.path, TEST_PG_DSN, now=300)
            self.assertFalse(self.pg.view('m', 0, 300)['minute_coverage']['complete'])
            self.assertTrue(self.pg.view('m', 240, 300)['minute_coverage']['complete'])

    def test_unreachable_pg_is_sanitized_and_never_creates_sqlite(self):
        import socket
        import time
        with socket.socket() as held, tempfile.TemporaryDirectory() as tmp:
            held.bind(('127.0.0.1', 0))  # reserved non-listening port, no service
            dsn = f'postgresql://tester@127.0.0.1:{held.getsockname()[1]}/unavailable'
            with patch.dict(os.environ, {'HERMES_LATENCY_DATABASE_URL': dsn}, clear=True):
                started = time.monotonic()
                for _ in range(2):
                    with self.assertRaisesRegex(store_mod.StoreUnavailable, '^latency PostgreSQL unavailable$'):
                        store_mod.open_store(tmp)
                self.assertLess(time.monotonic() - started, 5)
                self.assertFalse((Path(tmp)/'cache/latency/series.sqlite').exists())

    def test_upgrade_marks_minute_coverage_and_query_timeout_is_retryable(self):
        import psycopg
        with self.pg._connection() as conn:
            conn.execute("DELETE FROM latency_metadata WHERE key='hist_min_since'")
            conn.execute("INSERT INTO latency_hist VALUES ('old','host',0,1,1)")
        with patch.object(pg_mod.time, 'time', return_value=200):
            upgraded = pg_mod.PgStore(TEST_PG_DSN)
        try:
            self.assertFalse(upgraded.view('old', 0, 300)['minute_coverage']['complete'])
            self.assertTrue(upgraded.view('old', 240, 300)['minute_coverage']['complete'])
            with self.assertRaises(store_mod.StoreUnavailable):
                with upgraded._connection() as conn:
                    conn.execute('SET LOCAL statement_timeout=1')
                    conn.execute('SELECT pg_sleep(0.05)')
            upgraded.meta_set('recovered', True)
            self.assertTrue(upgraded.meta_get('recovered'))
        finally:
            upgraded.close()

    def test_ingest_view_components_cursor_meta_and_prometheus(self):
        now = 1_800_000_000.0
        samples = [
            dict(id='s1', metric='turn_final', start=now - 120, dur_ms=1500, host='hub', gateway='hub', attrs={'session': 's'}),
            dict(id='s2', metric='turn_final~model', start=now - 120, dur_ms=1000, host='hub', gateway='hub', attrs={'session': 's'}),
            dict(id='s3', metric='turn_final~tools', start=now - 120, dur_ms=500, host='hub', gateway='hub', attrs={'session': 's'}),
            dict(id='s4', metric='turn_final~tool:kanban_show', start=now - 120, dur_ms=500, host='hub', gateway='hub', attrs={'session': 's'}),
        ]
        self.assertEqual(self.pg.ingest(samples, source='src1', cursor={'id': 42}), 4)
        self.assertEqual(self.pg.ingest(samples, source='src1', cursor={'id': 43}), 0)
        self.assertEqual(self.pg.cursor('src1'), {'id': 43})

        self.pg.meta_set('last_cycle', {'at': now, 'counts': {'aurora_state': 4}, 'errors': {}})
        self.assertEqual(self.pg.meta_get('last_cycle')['counts']['aurora_state'], 4)

        v1h = self.pg.view('turn_final', now - 3600, now)
        self.assertEqual(v1h['n'], 1)
        self.assertGreaterEqual(v1h['p50'], 1500)
        self.assertEqual(len(v1h['minutes']), 1)

        parts = {p['name']: p for p in self.pg.components('turn_final', now - 3600, now)}
        self.assertEqual(set(parts), {'model', 'tools', 'tool:kanban_show'})
        self.assertEqual(parts['model']['n'], 1)

        prom = prom_mod.render(self.pg, [{'id': 'turn_final'}], now=now)
        self.assertIn('metric="turn_final"', prom)

    def test_reconcile_bounds_hist_min_and_agrees_with_prune(self):
        now = 1_800_000_000.0
        old = [
            dict(id=f'old-{i}', metric='card_queue', start=now - 86400 * 3 - i * 60, dur_ms=400 + i, host='hub', gateway='hub', attrs={'card': f'o{i}'})
            for i in range(30)
        ]
        recent = [
            dict(id=f'new-{i}', metric='card_queue', start=now - 300 - i * 60, dur_ms=200 + i, host='hub', gateway='hub', attrs={'card': f'n{i}'})
            for i in range(3)
        ]
        changed = self.pg.reconcile(old + recent, ['card_queue'], 'kanban:pg', {'at': now}, [], now=now)
        self.assertEqual(changed, 33)
        with self.pg._connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM latency_contributions WHERE metric = 'card_queue'")
                self.assertEqual(cur.fetchone()[0], 33)
                cur.execute("SELECT COUNT(*) FROM latency_hist_min WHERE metric = 'card_queue'")
                self.assertEqual(cur.fetchone()[0], 3)

        self.pg.prune(now)
        with self.pg._connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM latency_hist_min WHERE metric = 'card_queue'")
                self.assertEqual(cur.fetchone()[0], 3)

        # Updating one recent card retracts old duration and updates both hist and hist_min cleanly.
        updated = dict(recent[0], dur_ms=9999)
        self.assertEqual(self.pg.reconcile([updated], ['card_queue'], 'kanban:pg', {'at': now}, ['new-0'], now=now), 1)
        v1h = self.pg.view('card_queue', now - 3600, now)
        self.assertEqual(v1h['n'], 3)
        self.assertGreaterEqual(v1h['p90'], 9999)

    def _hist_rows(self, table, col):
        with self.pg._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT host, {col}, bucket, n FROM {table} WHERE metric = 'card_queue' ORDER BY 1, 2, 3")
                return [(h, int(t), int(b), int(n)) for h, t, b, n in cur.fetchall()]

    def _drift_one_bucket(self, table, col, rows):
        """Rewrite one row's bucket to an unused one: row count and SUM(n) unchanged."""
        host, tval, bucket, _ = rows[0]
        with self.pg._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE {table} SET bucket = %s WHERE metric = 'card_queue' AND host = %s AND {col} = %s AND bucket = %s",
                    (bucket + 7, host, tval, bucket),
                )
        drifted = self._hist_rows(table, col)
        self.assertNotEqual(drifted, rows)
        self.assertEqual(sum(r[3] for r in drifted), sum(r[3] for r in rows))

    def test_reconcile_heals_same_total_hist_drift_on_unchanged_replay(self):
        # SQLite always compares hist to contributions; PG must too, even when
        # SUM(n) equals the contribution count and no identity changed.
        now = 1_800_000_000.0
        samples = [
            dict(id='d-fast', metric='card_queue', start=now - 120, dur_ms=100, host='hub', gateway='hub', attrs={'card': 'a'}),
            dict(id='d-slow', metric='card_queue', start=now - 100, dur_ms=9000, host='hub', gateway='hub', attrs={'card': 'b'}),
        ]
        self.assertEqual(self.pg.reconcile(samples, ['card_queue'], 'kanban:pg', {'at': now}, [], now=now), 2)
        good_hist = self._hist_rows('latency_hist', 'hour')
        good_min = self._hist_rows('latency_hist_min', 'minute')
        self.assertEqual(sum(r[3] for r in good_hist), 2)
        self._drift_one_bucket('latency_hist', 'hour', good_hist)
        self.assertEqual(self.pg.reconcile(samples, ['card_queue'], 'kanban:pg', {'at': now}, ['d-fast', 'd-slow'], now=now), 0)
        self.assertEqual(self._hist_rows('latency_hist', 'hour'), good_hist)
        self.assertEqual(self._hist_rows('latency_hist_min', 'minute'), good_min)

    def test_reconcile_heals_same_total_hist_min_drift_on_unchanged_replay(self):
        now = 1_800_000_000.0
        samples = [
            dict(id='m-fast', metric='card_queue', start=now - 120, dur_ms=100, host='hub', gateway='hub', attrs={'card': 'a'}),
            dict(id='m-slow', metric='card_queue', start=now - 100, dur_ms=9000, host='hub', gateway='hub', attrs={'card': 'b'}),
        ]
        self.pg.reconcile(samples, ['card_queue'], 'kanban:pg', {'at': now}, [], now=now)
        good_min = self._hist_rows('latency_hist_min', 'minute')
        self._drift_one_bucket('latency_hist_min', 'minute', good_min)
        self.assertEqual(self.pg.reconcile(samples, ['card_queue'], 'kanban:pg', {'at': now}, ['m-fast', 'm-slow'], now=now), 0)
        self.assertEqual(self._hist_rows('latency_hist_min', 'minute'), good_min)

    def test_turn_stages_roundtrip_on_pg(self):
        now = 1_800_000_000.0
        t0 = int((now - 10) * 1e9)
        trace_id = 'a' * 32
        root_span = '1' * 16
        rows = [
            dict(id='ts0', metric='turn.send', start=now - 10, dur_ms=500, host='desktop', gateway='hub', attrs={},
                 trace_id=trace_id, span_id=root_span, start_time_unix_nano=str(t0), end_time_unix_nano=str(t0 + 500_000_000)),
            dict(id='ts1', metric='turn.hub_accepted', start=now - 9.9, dur_ms=0, host='hub', gateway='hub', attrs={},
                 trace_id=trace_id, span_id='2' * 16, parent_span_id=root_span,
                 start_time_unix_nano=str(t0 + 100_000_000), end_time_unix_nano=str(t0 + 100_000_000)),
            dict(id='ts2', metric='turn.model_admitted', start=now - 9.8, dur_ms=0, host='hub', gateway='hub', attrs={},
                 trace_id=trace_id, span_id='3' * 16, parent_span_id=root_span,
                 start_time_unix_nano=str(t0 + 200_000_000), end_time_unix_nano=str(t0 + 200_000_000)),
            dict(id='ts3', metric='turn.first_token', start=now - 9.6, dur_ms=0, host='hub', gateway='hub', attrs={},
                 trace_id=trace_id, span_id='4' * 16, parent_span_id=root_span,
                 start_time_unix_nano=str(t0 + 400_000_000), end_time_unix_nano=str(t0 + 400_000_000)),
            dict(id='ts4', metric='turn.painted', start=now - 9.5, dur_ms=0, host='desktop', gateway='hub', attrs={},
                 trace_id=trace_id, span_id='5' * 16, parent_span_id=root_span,
                 start_time_unix_nano=str(t0 + 500_000_000), end_time_unix_nano=str(t0 + 500_000_000)),
        ]
        self.assertEqual(turn_mod.ingest(self.pg, rows, now), 5)
        latest = turn_mod.latest(self.pg, now - 3600, now)
        self.assertEqual(latest['trace_id'], trace_id)
        self.assertTrue(latest['complete'])
        self.assertEqual(latest['end_to_end_ms'], 500.0)

    def test_open_store_uses_pg_from_aurora_env_file_and_never_creates_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'aurora-cp.env').write_text(f'HERMES_AURORA_DATABASE_URL={TEST_PG_DSN}\n', encoding='utf-8')
            store_mod._PG_STORES.clear()
            with patch.dict(os.environ, {'HERMES_AURORA_DATABASE_URL': '', 'HERMES_LATENCY_DATABASE_URL': '', 'DATABASE_URL': ''}, clear=False):
                st = store_mod.open_store(root)
                self.assertEqual(getattr(st, 'backend', None), 'postgres')
                st.meta_set('zero_sqlite_probe', True)
                self.assertTrue(st.meta_get('zero_sqlite_probe'))
                self.assertFalse((root / 'cache/latency/series.sqlite').exists())
                st.close()
                store_mod._PG_STORES.clear()

    def test_migrate_sqlite_to_pg_preserves_counts_and_is_idempotent(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            sqlite_path = Path(tmp) / 'series.sqlite'
            sq = store_mod.Store(sqlite_path)
            sq.ingest([
                dict(id='m1', metric='ui.session_switch', start=now - 180, dur_ms=240, host='mac', gateway='hub', attrs={'session': 's1'}),
                dict(id='m2', metric='ui.session_switch', start=now - 60, dur_ms=480, host='mac', gateway='hub', attrs={'session': 's2'}),
            ], source='desk', cursor={'offset': 2})
            sq.reconcile([
                dict(id='c1', metric='card_queue', start=now - 120, dur_ms=1500, host='hub', gateway='hub', attrs={'card': 't1'}),
                dict(id='c_old', metric='card_queue', start=now - 86400 * 5, dur_ms=900, host='hub', gateway='hub', attrs={'card': 't2'}),
            ], ['card_queue'], 'kanban:local', {'at': now}, [], now=now)
            sq.meta_set('last_cycle', {'at': now, 'counts': {'kanban.0': 2}, 'errors': {}})

            first = mig_mod.migrate(sqlite_path, TEST_PG_DSN, now=now)
            self.assertEqual(first['latency_identities']['inserted'], 4)
            self.assertEqual(first['latency_contributions']['inserted'], 2)
            self.assertEqual(first['latency_hist_min']['pg_total'], 3)  # 2 ui + 1 recent card (old card excluded)

            # Second run is a clean idempotent no-op.
            second = mig_mod.migrate(sqlite_path, TEST_PG_DSN, now=now)
            self.assertEqual(second['latency_identities']['inserted'], 0)
            self.assertEqual(second['latency_hist']['inserted'], 0)

            self.assertEqual(self.pg.view('ui.session_switch', now - 3600, now)['n'], 2)
            self.assertEqual(self.pg.view('card_queue', now - 3600, now)['n'], 1)
            self.assertEqual(self.pg.view('card_queue', now - 7 * 86400, now)['n'], 2)
            self.assertEqual(self.pg.meta_get('last_cycle')['counts']['kanban.0'], 2)


if __name__ == '__main__':
    unittest.main()
