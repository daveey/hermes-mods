# Account-usage quota telemetry

`telemetry.py` is an optional standalone exporter, run through the installed Hermes
managed runtime. It binds only `127.0.0.1:9465`; `GET /metrics` is the only route.
No token is needed on loopback, and browser Origin / nonlocal Host requests are refused.

It reads the same inventory cache and requests the same asynchronous per-account usage
refresh as the picker, every 60 seconds. It never invokes inference, selects a route,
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
- `hermes_llm_quota_observed_timestamp_seconds{provider}`: last complete usage collection.
- `hermes_llm_quota_collector_up`: collection snapshot younger than 180 seconds. Stale
  snapshots expose no quota gauges. A fresh cache with unknown usage can still omit a provider.

A cold install needs at least two hours of usage history for runway. Existing forecast
history is reused; startup never invents a burn rate. `--once` is a diagnostic cache read
and may return no gauges on a cold process (refresh is asynchronous); normal service mode
retains the cache and observes completed refreshes. Run one exporter for the shared pool
rather than summing overlapping per-Mac pools. The telemetry deployment repository owns
its managed-runtime launcher, supervisor, scrape config and live seven-day parity gate.

Tests: `tests/test_telemetry.py` covers units, labels, unknown and partial samples, learning,
censoring and a deterministic seven-day comparison with the real forecast. That fixture
is NOT evidence of seven days of live production parity.
