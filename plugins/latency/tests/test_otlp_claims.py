"""Replay claims survive bounded projection eviction and arbitrate concurrent callers."""
import importlib
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from test_api import api
from test_turn_stages import complete

turns = importlib.import_module(api.pkg().__name__ + '.turn_stages')
store_module = importlib.import_module(api.pkg().__name__ + '.store')


def rows(trace='a', offset=0):
    base = time.time_ns() - 2_000_000_000 + offset
    result = []
    for row in complete():
        row: dict[str, Any] = dict(row, trace_id=trace*32, host='fixture', gateway='fixture', attrs={})
        for key in ('start_time_unix_nano', 'end_time_unix_nano'):
            row[key] = str(int(row[key]) + base)
        row['start'] = int(row['start_time_unix_nano']) / 1e9
        row['dur_ms'] = (int(row['end_time_unix_nano'])-int(row['start_time_unix_nano'])) / 1e6
        result.append(row)
    return result


class Claims(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = store_module.Store(Path(self.tmp.name) / 'claims.sqlite')
        self.second_store = store_module.Store(Path(self.tmp.name) / 'claims.sqlite')

    def tearDown(self):
        self.tmp.cleanup()

    def test_concurrent_split_arrival_claims_one_edge(self):
        batch = rows()
        accepted_a, accepted_b = [], []
        now = time.time()
        turns.ingest(self.store, batch[:1], now, accepted_a)
        turns.ingest(self.store, batch[1:2], now, accepted_b)
        barrier = threading.Barrier(2)
        original = self.store.turn_rows
        def snapshot(traces):
            result = original(traces)
            barrier.wait(timeout=5)
            return result
        self.store.turn_rows = snapshot
        self.second_store.turn_rows = snapshot
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda pair: turns.new_stage_observations(*pair),
                                    [(self.store, accepted_a), (self.second_store, accepted_b)]))
        self.assertEqual([x[0] for group in results for x in group], ['send_hub'])

    def test_capacity_eviction_does_not_forget_export_claims(self):
        now = time.time()
        a, b = rows('a'), rows('b', 100_000_000)
        observations = []
        for batch in (a, b, a, a):
            accepted = []
            self.store.ingest_turn_spans(batch, now, turns.RETENTION, 1, accepted)
            observations.extend(turns.new_stage_observations(self.store, accepted))
        self.assertEqual(len(observations), 8)

    def test_expired_rows_are_not_reintroduced_for_export(self):
        batch = rows()
        accepted = []
        self.store.ingest_turn_spans(batch, time.time()+turns.RETENTION+60, turns.RETENTION, 1, accepted)
        self.assertTrue(accepted)
        self.assertEqual(turns.new_stage_observations(self.store, accepted), [])


@unittest.skipUnless(os.environ.get('HERMES_LATENCY_TEST_PG_DSN'), 'disposable PostgreSQL DSN not supplied')
class PgClaims(Claims):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        pg = importlib.import_module(api.pkg().__name__ + '.pg_store')
        self.store = pg.PgStore(os.environ['HERMES_LATENCY_TEST_PG_DSN'])
        self.second_store = pg.PgStore(os.environ['HERMES_LATENCY_TEST_PG_DSN'])
        with self.store._connection() as db:
            db.execute('TRUNCATE latency_identities, latency_turn_spans')

    def tearDown(self):
        self.store.close()
        self.second_store.close()
        super().tearDown()
