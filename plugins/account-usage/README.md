# Account-usage quota telemetry

## Passive observation (best-effort)

The request-local observer and `post_api_request` hook capture identity in memory;
no file writes, Desktop notifications or CP transactions run in these hooks.
A lazy daemon coalesces the latest observation per home/provider and flushes every
15 seconds: one atomic `account_usage_last.json` update per home, then a throttled
Desktop notification. Background writers use a non-blocking file lock around the
read/merge/replace and retain newer persisted observation timestamps, so delayed
process batches cannot overwrite an already-recorded newer identity. It never waits
for credential-pool or buffer locks: contended
observations are dropped rather than delaying a turn. Unknown/custom pool layouts
without core's in-memory snapshot fields still trigger usage notifications, but
cannot supply the last-used identity.

The queue holds at most 256 home/provider keys and request deduplication retains
at most 1024 request IDs. Failed writes get at most three attempts on successive
15-second ticks; newer records supersede retries. Notifications are best-effort
and are not retried. Unload drops pending records without joining external I/O;
there is no exit flush, so short-lived processes may lose passive observations.
These records are display hints, not authoritative accounting or selection state.

Manual account selection is unchanged: ownership validation and one-shot consume
remain atomic and fail-closed. A CP outage may still refuse explicit selection;
that is intentional, not a passive-observation failure. Passive observation currently
persists local JSON, not CP; disconnect/503 tests inject failures at sink/notification
boundaries and are not evidence of a real CP outage.

Tests: `tests/test_passive_batch.py` (batching, bounded retry/drop, disconnect/503,
non-blocking slow I/O/locks, identity custody and unload), `tests/test_usage_push.py`
(write-before-notify/throttling), and `tests/test_execution.py` (selection integration).

## Audited core compatibility

Execution accepts only audited core-file hashes; unknown bytes still fail closed.
The [893a8b302f5c pool-llm audit](audit-893a8b302f5c.md) adds three hashes without
removing older rollout versions or changing request-local selection guards.

## Aurora-primary SQLite retirement

On exact live default/profile paths, `PendingStore` uses the CP `account_usage`
schema, and forecast pacing-history reads use `llm_pacing.samples` even when the
legacy SQLite file is absent. CP errors propagate instead of silently reading
stale SQLite. Arbitrary fixture paths remain local. Selection CAS/consume is
serialized across clients, including first writes to absent keys; revisions and
tombstones retain the existing no-ABA semantics. The three-part selection key
still includes the authoritative profile/session/provider ownership binding.

Configuration resolves process environment, `aurora-cp.env`, then `.env`;
live paths always select CP, irrespective of legacy primary/feature flags.
There is no live SQLite runtime fallback or opt-out. The adapter loads shared
source from `throughput/sqlite_cp.py` and `throughput/pg_bridge.py`; throughput
need not be enabled. Forecast's JSONL history is unchanged.

Backfill, committed key/count readback, the 24-hour no-write window and 14-day
quarantine are described in the throughput README. Historical pacing samples
are partitioned by default/profile source and retain duplicate readings and
NULL reset times. This change does not resurrect the removed core pacing writer.
Tests: `tests/test_sqlite_aurora.py` (dead-port/no-fallback boundaries), plus the
throughput optional local-CP integration tests (CAS races and real forecast reads).

`telemetry.py` is an optional standalone exporter, run through the installed Hermes
managed runtime. It binds only `127.0.0.1:9465`; `GET /metrics` is the only route.
No token is needed on loopback, and browser Origin / nonlocal Host requests are refused.

It reads persisted credential-pool rows and directly requests core read-only per-account
usage snapshots, every 120 seconds (collector tick 60s, four concurrent fetches maximum).
It does NOT use load_pool or the inventory refresh worker: those can heal credentials
or clear quota benches. Disabled-account state uses the same persisted overlay as Desktop.
The deployed reader covers persisted pools, not ambient singleton credentials. It never invokes inference, selects a route,
changes credentials or modifies pacing. The existing `forecast.py` stores its normal
weekly history. Only a closed set of subscription provider names is exported; no account
email, id, model, prompt, error text or credential appears in metric labels.

- `hermes_llm_quota_remaining_ratio{provider}`: ready weekly fuel divided by total enabled,
  available account-week capacity; unknown/partial usage is omitted, not zero-filled.
- `hermes_llm_quota_runway_seconds{provider}`: first projected exhaustion from the SAME
  weekly forecast used by the panel (`runout_h * 3600`). Missing while learning.
- `hermes_llm_quota_forecast_runout_hours{provider}`: temporary parity reference from
  account-usage forecast in native hours (168 for censored values). This compares the
  exported conversion to the SAME forecast, not an independently fitted burn model.
- `hermes_llm_quota_runway_censored{provider}`: 1 when the learned forecast never exhausts
  within 168 hours. In that case runway is a 604800-second LOWER BOUND, not an exact
  exhaustion time or an infinite claim. Use this flag when checking forecast parity.
- `hermes_llm_quota_observed_timestamp_seconds{provider}`: oldest contributing enabled account snapshot (`fetched_at`), not collection time.
  Missing, nonfinite, future or >300s-old source times omit the entire provider.
  Forecast/history recording uses this same observation time, so a failed refresh
  cannot turn retained cache into new observations. The projection is as of that
  bounded snapshot time (the same model as the panel, at most 300s behind collection).
- `hermes_llm_quota_collector_up`: collection snapshot younger than 180 seconds. Stale
  snapshots expose no quota gauges. A fresh cache with unknown usage can still omit a provider.

A cold install needs at least two hours of usage history for runway. Existing forecast
history is reused; startup never invents a burn rate. `--once` performs a bounded read-only usage refresh; normal service mode retains its
in-memory usage cache. Failed reads never rotate/refresh credentials or recover benches. Run one exporter for the shared pool
rather than summing overlapping per-Mac pools. The telemetry deployment repository owns
its managed-runtime launcher, supervisor, scrape config and live seven-day parity gate.

Tests: `tests/test_telemetry.py` covers units, labels, unknown and partial samples, learning,
censoring and a deterministic seven-day comparison with the real forecast. That fixture
is NOT evidence of seven days of live production parity.
