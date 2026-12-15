"""Summary reads must not multiply remote SQL round trips."""
from contextlib import contextmanager

from throughput_under_test import value_store


def test_stats_single_read_preserves_empty_and_mixed_results(tmp_path, monkeypatch, sqlite_stores):
    store = value_store.ValueStore(tmp_path / "value.sqlite")
    original = store._conn
    reads = []

    class Traced:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, params=()):
            reads.append(sql)
            return self.conn.execute(sql, params)

    @contextmanager
    def traced(**kwargs):
        with original(**kwargs) as conn:
            yield Traced(conn)

    monkeypatch.setattr(store, "_conn", traced)
    assert store.stats(100) == dict(pending_scores=0, scored_items=0, overhead_items=0,
                                  avg_score=None, inflight_items=0, inflight_value=0.0,
                                  calibration_count=0)
    assert len(reads) == 1
    with original() as conn:
        for iid, kind, status, model, completed, created, updated, settled, estimate in [
            ("pending", "card", "pending", "llm", 100, 50, 100, None, None),
            ("score", "card", "settled", "llm", 101, 50, 101, 7.125, None),
            ("nullmodel", "card", "settled", None, None, 50, 102, 2.0, None),
            ("overhead", "session", "delegated", "deterministic", None, 50, 103, None, None),
            ("flight", "card", "estimated", "llm", None, 100, 104, None, 3.25),
            ("old", "card", "settled", "llm", 99, 50, 110, 99.0, None),
        ]:
            conn.execute("INSERT INTO value_items (item_id,kind,title,gateway,status,scorer_model,"
                         "completed_at,created_at,updated_at,settled_value,est_value) "
                         "VALUES (?,?,?,'local',?,?,?,?,?,?,?)",
                         (iid, kind, iid, status, model, completed, created, updated, settled, estimate))
    reads.clear()
    assert store.stats(100) == dict(pending_scores=1, scored_items=2, overhead_items=1,
                                  avg_score=4.56, inflight_items=1, inflight_value=3.2,
                                  calibration_count=0)
    assert len(reads) == 1
