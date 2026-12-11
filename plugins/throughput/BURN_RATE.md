# Attributed burn-rate strip (expansion)

The Throughput titlebar chip shows attributed USD/hour. Its popover adds total and per-lane monetary rows, the top burning card/model, and red unknown-model attribution.

The gateway proxies CP `GET /v1/usage/spend` through `GET /api/plugins/throughput/v1/spend`. This is the existing lease-owned monetary source, not a token-to-dollar conversion. There is no new collector. A known subscription zero displays `$0.00/hr`; missing, stale or incomplete cost displays `$/hr unknown`. Transport failure does not retain an apparently fresh monetary value.

The window is five minutes. Historical cumulative baselines are excluded. `known_usd_per_hour` is the observed lower bound when the complete rate is unknown. Model attribution is never inferred from token weights.

IO token observations now read only existing Aurora CP stored minutes through `/v1/burn-tokens`, using the same authenticated, namespaced throughput-store transport as the existing sampler. No pool endpoint, pool counter, new collector, token-to-money allocation, or client-side historical interpolation is used. The last complete minute excludes cache and provisional current-minute rows. Empty, missing, null, malformed, failed or stale reads remain unknown; an explicit stored zero remains an observed zero.

The existing CP minute response supplies a numeric observed subtotal, not a complete-fleet coverage claim. One fixed `/v1/usage/spend` read supplies lane names only: neither known-zero monetary cost nor an incomplete spend projection establishes token coverage. The current bounded CP response does not expose measured lane token intervals. Per-lane token cells therefore remain unknown; missing observations do not prevent delivery and never imply idle/zero. No invented session sample series, title-based lane inference, lifetime-counter rates, detail fanout, historical interpolation or new CP producer is required. Numeric partial totals are labeled `observed`. Monetary and token responses older than 90 seconds or from the future expire to unknown.

Tests:

- `node --test desktop-plugins/throughput/tests/*.test.mjs`
- `python -m pytest plugins/throughput/tests/test_api.py -k spend_proxy`

Rollout order: deploy CP support first, then the companion existing Worker reporter, then this gateway/Desktop expansion. Independent exact-head review, CI and warm-roll acceptance remain required before claiming delivery.
