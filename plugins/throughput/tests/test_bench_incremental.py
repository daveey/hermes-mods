"""Replay benchmark for card L (design t_01a1d563324d7e8e §3): ``sample_local_tokens`` on a hub-sized state.db must
cost <= 0.3% of one core (180 ms of thread CPU per 60 s tick, averaged over a replay that includes the
FULL_EVERY_S fallback reads), and the incremental passes must cost a small fraction of a full read."""
import os
import random
import shutil
import sqlite3
import time
import threading
from contextlib import contextmanager

from throughput_under_test import sampler as S
from throughput_under_test.store import Store

M = 1_800_000_000 // 60 * 60
BUDGET_CORE = 0.003  # the card's budget: 0.3% of one core
SESSIONS = int(os.environ.get("THROUGHPUT_BENCH_SESSIONS", "23000"))  # the hub: 23k sessions in 11 files
MESSAGES = int(os.environ.get("THROUGHPUT_BENCH_MESSAGES", "1281899"))
TICKS = 46
# Observed plugin reloads in a 46-minute failing live window.
RELOAD_TICKS = {0, 12, 33, 35, 39, 40}


def build(path):
    rng = random.Random(7)
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=OFF")
    c.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, started_at REAL NOT NULL, ended_at REAL, "
              "input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, cache_read_tokens INTEGER DEFAULT 0, "
              "cache_write_tokens INTEGER DEFAULT 0)")
    c.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, content TEXT)")
    c.execute("""CREATE TABLE session_model_usage (session_id TEXT NOT NULL, model TEXT NOT NULL,
        billing_provider TEXT NOT NULL DEFAULT '', billing_base_url TEXT NOT NULL DEFAULT '',
        billing_mode TEXT NOT NULL DEFAULT '', task TEXT NOT NULL DEFAULT '', input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0, cache_read_tokens INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (session_id, model, billing_provider, billing_base_url, billing_mode, task))""")
    c.executemany("INSERT INTO sessions VALUES (?, 'cli', 0, NULL, ?, ?, ?, 0)",
                  ((f"s{i}", rng.randint(0, 10**6), rng.randint(0, 10**5), rng.randint(0, 10**6))
                   for i in range(SESSIONS)))
    c.executemany("INSERT INTO session_model_usage(session_id, model, billing_provider, input_tokens, "
                  "cache_read_tokens) VALUES (?, ?, ?, ?, ?)",
                  ((f"s{i}", f"m{k}", p, rng.randint(0, 10**6), rng.randint(0, 10**6))
                   for i in range(SESSIONS) for k in range(1 + (i % 100 < 38)) for p in ("a",)))
    c.executemany("INSERT INTO messages(session_id, content) VALUES (?, 'x')",
                  ((f"s{rng.randrange(SESSIONS)}",) for _ in range(MESSAGES)))
    c.execute("CREATE INDEX idx_messages_session_id ON messages(session_id, id)")
    c.execute("CREATE INDEX idx_session_model_usage_session ON session_model_usage(session_id)")
    c.commit()
    return c


def turns(c, rng, n):
    for _ in range(n):
        sid = f"s{rng.randrange(SESSIONS - 200, SESSIONS)}"  # recent sessions are the active ones
        c.execute("INSERT INTO messages(session_id, content) VALUES (?, 'x')", (sid,))
        c.execute("UPDATE sessions SET input_tokens = input_tokens + 100 WHERE id = ?", (sid,))
        c.execute("UPDATE session_model_usage SET input_tokens = input_tokens + 100 "
                  "WHERE session_id = ? AND model = 'm0' AND billing_provider = 'a'", (sid,))
    c.commit()


@contextmanager
def busy_readers(path):
    """Model busy SQLite/GIL contention; measure only sampler thread CPU.

    A live native capture observed 4-7 SQLite-active serve threads in busy
    one-second bins. Four readers model a busy interval, with 50ms gaps.
    This is a concurrency stress replay, not an exact production trace.
    """
    stop = threading.Event()
    ready = threading.Barrier(5)
    errors = []

    def reader():
        c = None
        try:
            c = sqlite3.connect(path)
            ready.wait(timeout=10)
            while not stop.is_set():
                c.execute("SELECT id,input_tokens,output_tokens FROM sessions").fetchall()
                stop.wait(.05)
        except BaseException as exc:
            errors.append(exc)
            ready.abort()
        finally:
            if c is not None:
                c.close()

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        ready.wait(timeout=10)
        yield
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=10)
        assert not any(t.is_alive() for t in threads)
        assert not errors, errors


def replay(tmp_path, incremental: bool, monkeypatch, seed_db=None):
    root = tmp_path / ("inc" if incremental else "full") / "home"
    root.mkdir(parents=True)
    db_path = root / "state.db"
    if seed_db is not None:
        shutil.copy2(seed_db, db_path)
        c = sqlite3.connect(db_path)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=OFF")
    else:
        c = build(db_path)
    clock = [M + 2.0]
    store = Store(root.parent / "s.sqlite")
    if not incremental:
        monkeypatch.setattr(S, "read_incremental", lambda *a, **kw: None)
        # Keep the comparison arm as the legacy full-reader implementation.
        # Optimizing that arm too makes the O(change) ratio a moving target;
        # the absolute 0.3% budget above remains the acceptance assertion.
        if hasattr(S, "_batch_rows"):
            monkeypatch.setattr(S, "_batch_rows", lambda c, sql, width, parameters=():
                                c.execute(sql, parameters).fetchall())
    rows = []

    class Rows(S._NoAccounting):  # the sampler's own row accounting (loop_accounting.Pass.rows): work, not time
        def rows(self, n):
            rows[-1] += n
    monkeypatch.setattr(S, "accounted_pass", lambda name: Rows())
    rng = random.Random(1)
    cpu = []
    try:
        with busy_readers(root / "state.db"):
            for n in range(TICKS):
                clock[0] = M + 60 * n + 2
                turns(c, rng, 10)
                if n in RELOAD_TICKS:
                    smp = S.Sampler(root, store, registry=lambda: {"me": "hub", "machines": {}},
                                    clock=lambda: clock[0])
                rows.append(0)
                t0 = time.thread_time()
                smp.sample_local_tokens("hub", M + 60 * n)
                cpu.append(time.thread_time() - t0)
    finally:
        monkeypatch.undo()
        c.close()
    return cpu, rows  # live accounting includes initial/reload baselines


def timing_skip_reason():
    """Why the CPU-time asserts cannot mean anything here, or None to run them.

    Same convention as plugins/runners/INVENTORY-BUDGET.md: hosted GitHub runners (GITHUB_ACTIONS=true exactly;
    generic CI=true does not skip) and the pre-push gate are contended hosts. In plugin-suites this suite runs
    beside 3 other suites (-j4) on a 4-vCPU runner; on 2026-12-01 three runs of a PR that did not touch throughput
    failed the ratios (0.091 vs 0.0845, 0.0797 vs 0.0738, median 0.0215 vs 0.0188) while the row-count work
    checks passed. THROUGHPUT_BENCH_REQUIRE_TIMING=1 always runs them (hardware proof)."""
    if os.environ.get("THROUGHPUT_BENCH_REQUIRE_TIMING") == "1":
        return None
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return "CPU-time budget needs quiet hardware (hosted runner is not); row-count work checks passed"
    if os.environ.get("HERMES_MODS_PUSH_GATE") == "1":
        return "CPU-time budget needs quiet hardware (pre-push gate host is not); row-count work checks passed"
    return None


def test_sample_local_tokens_replay_budget(tmp_path, monkeypatch):
    seed_db = tmp_path / "seed.db"
    seed_conn = build(seed_db)
    seed_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    seed_conn.close()
    inc, inc_rows = replay(tmp_path, True, monkeypatch, seed_db=seed_db)
    full, full_rows = replay(tmp_path, False, monkeypatch, seed_db=seed_db)
    mean_inc, mean_full = sum(inc) / len(inc), sum(full) / len(full)
    steady = sorted(inc)[len(inc) // 2]  # the median pass is incremental
    steady_rows = sorted(inc_rows)[len(inc_rows) // 2]
    mean_full_rows = sum(full_rows) / len(full_rows)
    print(f"\nsample_local_tokens: incremental mean {mean_inc * 1000:.1f} ms/tick (median {steady * 1000:.2f} ms, "
          f"{steady_rows} rows), full-read mean {mean_full * 1000:.1f} ms/tick ({mean_full_rows:.0f} rows); "
          f"{mean_inc / 60 * 100:.3f}% of a core (budget {BUDGET_CORE * 100}%), was {mean_full / 60 * 100:.3f}%")
    # Work, not time: the change-keyed pass reads O(change) rows, not O(state). Deterministic, so it always runs.
    assert mean_full_rows > 0, "row accounting recorded nothing: the work checks below would pass vacuously"
    assert steady_rows <= mean_full_rows / 10
    assert sum(inc_rows) <= sum(full_rows) / 3  # including the FULL_EVERY_S ceiling reads
    # CPU time is a quiet-hardware contract (plugins/runners/INVENTORY-BUDGET.md convention): the hermes-mods
    # pre-push gate (scripts/pre-push-suites sets HERMES_MODS_PUSH_GATE=1) runs on whichever machine pushes, at
    # whatever load. On hermes-hub at load 30-45 (2026-11-21) origin/main itself failed the time ratio below
    # (median incremental 23.6 ms vs full/10 22.3 ms), on a change that did not touch the sampler. Thread CPU per
    # small operation rises on a contended host, so the timing numbers mean nothing there; the row counts above
    # still gate the work. THROUGHPUT_BENCH_REQUIRE_TIMING=1 runs them anyway (hardware proof).
    # Hosted GitHub runners are skipped for the same reason (timing_skip_reason).
    reason = timing_skip_reason()
    if reason:
        import pytest
        pytest.skip(reason)
    assert mean_inc / 60 <= BUDGET_CORE
    assert steady <= mean_full / 10  # the change-keyed pass is O(change), not O(state)
    assert mean_inc <= mean_full / 3  # including the FULL_EVERY_S ceiling reads


def test_timing_skip_policy(monkeypatch):
    # Synthetic environments only: the policy, not a benchmark. Require mode always wins; generic CI=true never skips.
    cases = [
        ({}, False),
        ({"CI": "true"}, False),
        ({"GITHUB_ACTIONS": "false"}, False),
        ({"GITHUB_ACTIONS": "TRUE"}, False),
        ({"GITHUB_ACTIONS": "true"}, True),
        ({"HERMES_MODS_PUSH_GATE": "1"}, True),
        ({"GITHUB_ACTIONS": "true", "THROUGHPUT_BENCH_REQUIRE_TIMING": "1"}, False),
        ({"HERMES_MODS_PUSH_GATE": "1", "THROUGHPUT_BENCH_REQUIRE_TIMING": "1"}, False),
    ]
    for env, skips in cases:
        for k in ("CI", "GITHUB_ACTIONS", "HERMES_MODS_PUSH_GATE", "THROUGHPUT_BENCH_REQUIRE_TIMING"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert bool(timing_skip_reason()) is skips, env
