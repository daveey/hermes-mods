# Attributed burn-rate strip (expansion)

The Throughput titlebar chip shows attributed USD/hour. Its popover adds total and per-lane monetary rows, the top burning card/model, and red unknown-model attribution.

The gateway proxies CP `GET /v1/usage/spend` through `GET /api/plugins/throughput/v1/spend`. This is the existing lease-owned monetary source, not a token-to-dollar conversion. There is no new collector. A known subscription zero displays `$0.00/hr`; missing, stale or incomplete cost displays `$/hr unknown`. Transport failure does not retain an apparently fresh monetary value.

The window is five minutes. Historical cumulative baselines are excluded. `known_usd_per_hour` is the observed lower bound when the complete rate is unknown. Model attribution is never inferred from token weights.

IO token observations now read only existing Aurora CP stored minutes through `/v1/burn-tokens`, using the same authenticated, namespaced throughput-store transport as the existing sampler. No pool endpoint, pool counter, new collector, token-to-money allocation, or client-side historical interpolation is used. The last complete minute excludes cache and provisional current-minute rows. Empty, missing, null, malformed, failed or stale reads remain unknown; an explicit stored zero remains an observed zero.

The existing CP minute response supplies the numeric observed fleet subtotal, not a complete-fleet coverage claim. Two fixed CP reads add lane inventory and a bounded recent session page, with no per-card/per-session detail fanout or pagination. Explicit session lane metadata (or an exact repo-manager cron title) attributes measured counter-pair deltas wholly inside the last complete minute. Synthetic start anchors, lifetime counters, boundary interpolation and CP rolling estimates are excluded. If minute observations are unavailable, measured session subtotals supply the observed fleet fallback; overlapping sources are never added. Numeric partial rates are labeled `observed`; missing lane/session reporting remains unknown. A page limit means incomplete coverage, not idle reporters. Monetary and token responses older than 90 seconds or from the future expire to unknown.

Tests:

- `node --test desktop-plugins/throughput/tests/*.test.mjs`
- `python -m pytest plugins/throughput/tests/test_api.py -k spend_proxy`

Rollout order: deploy CP support first, then the companion existing Worker reporter, then this gateway/Desktop expansion. Independent exact-head review, CI and warm-roll acceptance remain required before claiming delivery.
