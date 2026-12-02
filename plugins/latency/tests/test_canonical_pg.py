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

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()
