# Attributed burn-rate strip (expansion)

The Throughput titlebar chip shows attributed USD/hour. Its popover adds total and per-lane monetary rows, the top burning card/model, and red unknown-model attribution.

The gateway proxies CP `GET /v1/usage/spend` through `GET /api/plugins/throughput/v1/spend`. This is the existing lease-owned monetary source, not a token-to-dollar conversion. There is no new collector. A known subscription zero displays `$0.00/hr`; missing, stale or incomplete cost displays `$/hr unknown`. Transport failure does not retain an apparently fresh monetary value.

The window is five minutes. Historical cumulative baselines are excluded. `known_usd_per_hour` is the observed lower bound when the complete rate is unknown. Model attribution is never inferred from token weights.

Total IO tok/min uses the existing CP-backed gateway series (five-minute observed minute average; nulls excluded, known zero retained, cache excluded). Per-lane tok/min uses CP `/v1/lanes` rolling `live_tokens_per_min`, explicitly marked `~` estimates because the API does not expose lane token coverage. A lane estimate is not a fully observed zero. Missing estimates stay unknown. No pool-llm metric, token-to-money allocation or new collector is used. Monetary responses older than 90 seconds or future-dated become unknown locally.

Tests:

- `node --test desktop-plugins/throughput/tests/*.test.mjs`
- `python -m pytest plugins/throughput/tests/test_api.py -k spend_proxy`

Rollout order: deploy CP support first, then the companion existing Worker reporter, then this gateway/Desktop expansion. Independent exact-head review, CI and warm-roll acceptance remain required before claiming delivery.
