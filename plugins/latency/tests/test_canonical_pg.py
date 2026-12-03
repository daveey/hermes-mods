"""Same canonical population contracts on a real disposable PostgreSQL."""
import importlib
import os
import tempfile
import unittest
import test_canonical as fixtures


@unittest.skipUnless(os.environ.get('HERMES_LATENCY_TEST_PG_DSN'), 'disposable PostgreSQL DSN not supplied')
class PgCanonical(fixtures.Canonical):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = importlib.import_module(fixtures.pkg + '.pg_store').PgStore(os.environ['HERMES_LATENCY_TEST_PG_DSN'])
        with self.store._connection() as db:
            db.execute('TRUNCATE latency_identities, latency_hist, latency_hist_min, latency_slow, latency_cursors, latency_metadata, latency_contributions, latency_turn_spans')

    def test_arrival_transaction_cannot_starve_150_canonical_ticks(self):
        import psycopg
        # Hold an actual concurrent arrival transaction for the entire probe.
        with psycopg.connect(os.environ['HERMES_LATENCY_TEST_PG_DSN']) as arrival:
            arrival.execute('SELECT pg_advisory_xact_lock(%s)', (74910283749200,))
            origin = None
            for i in range(150):
                snap = fixtures.canonical.snapshot(self.store, fixtures.UNTIL + i * 60)
                origin = origin or snap[0]
                self.assertEqual(origin, snap[0])
                self.assertEqual(fixtures.values(snap, 'complete')[0][1], 1)
        with psycopg.connect(os.environ['HERMES_LATENCY_TEST_PG_DSN']) as canonical:
            canonical.execute('SELECT pg_advisory_xact_lock(%s)', (74910283749201,))
            self.store.observe_export_histograms([])

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()
