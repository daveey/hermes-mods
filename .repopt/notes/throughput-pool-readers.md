# Throughput pool reader cutover

Required invariants

- Token totals and resolved-model breakdowns come only from existing pool counters; scraper labels never attribute callers to gateways.
- CP workers/usage supplies occupancy weights, not tokens or historical slot occupancy. Missing historical member coverage cannot become a measured slot estimate.
- A missing model observation remains unknown even when another model is sampled. Coverage for each model and IO/cache union is computed for that model; fleet aggregation remains fleet-wide.
- Malformed or duplicate CP worker identities invalidate allocation rather than silently shrinking membership. A zero share holds explicitly governed manual/provider calls without division-by-zero falling through the generic read-error pass path.
- Production cap settings, locks, expiry, chat exemptions, deployment and CI/review interlocks remain unchanged.

Verification mechanism

Use canonical scripts/test-all --no-core --exact -k plugins/throughput, focused pool/HUD/slotgate/throttle tests and the Desktop Node suite. Regression tests distinguish missing/zero samples, disjoint model coverage, malformed membership, and manual/provider holds. Independent review remains required at the final committed head; test evidence is not live deployment evidence.
