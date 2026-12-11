# Attributed burn-rate strip (expansion)

The Throughput titlebar chip shows attributed USD/hour. Its popover adds total and per-lane monetary rows, the top burning card/model, and red unknown-model attribution.

The gateway proxies CP `GET /v1/usage/spend` through `GET /api/plugins/throughput/v1/spend`. This is the existing lease-owned monetary source, not a token-to-dollar conversion. There is no new collector. A known subscription zero displays `$0.00/hr`; missing, stale or incomplete cost displays `$/hr unknown`. Transport failure does not retain an apparently fresh monetary value.

The window is five minutes. Historical cumulative baselines are excluded. `known_usd_per_hour` is the observed lower bound when the complete rate is unknown. Model attribution is never inferred from token weights.

Total and per-lane IO tok/min read the existing authenticated pool-llm `/v1/usage/minutes` export through `/v1/burn-tokens`, independently of CP spend availability. The last complete minute is summed once per snapshot, excluding cache and provisional current-minute rows. A process that started after that minute, malformed/oversized/failed reads, and missing lane attribution remain unknown; a fully observed empty pool minute is known zero. No collector, CP token-rate fallback, token-to-money allocation or historical interpolation is added. Monetary and token responses older than 90 seconds or from the future expire to unknown.

Tests:

- `node --test desktop-plugins/throughput/tests/*.test.mjs`
- `python -m pytest plugins/throughput/tests/test_api.py -k spend_proxy`

Rollout order: deploy CP support first, then the companion existing Worker reporter, then this gateway/Desktop expansion. Independent exact-head review, CI and warm-roll acceptance remain required before claiming delivery.
