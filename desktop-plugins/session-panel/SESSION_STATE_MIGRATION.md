# SessionState v2 consumer migration (integration draft)

**Not ready to land or deploy.** The paired core and mods integration must pass the original
acceptance gates; a focused mounted test is not full consumer parity.

## Moved entry points

- `session-panel/plugin.js`: the mounted Panel reads `sdk.sessionState.scopes/actions/view`.
  The canonical sections/groups feed the existing renderer, hierarchy, collapse, consent details,
  right-click navigation and explicit read-only process viewer. Only elapsed/ETA text ticks locally.
  The plugin feed subscription, warm registrations, catch-up/peek/focus retries, status cache,
  status-expiry/diagnostic TTL classifier and independent decision-refresh POST are removed.
- Panel choices call `sdk.sessionState.act`, with exact request owner/revision/choice, card,
  episode and retained idempotency key. Shared request-bound resolving applies before the first await.
  Recovery uses the identical frozen operation, never a new choice or raw card write.
- `session-tasks/plugin.js`: shared canonical SDK hook replaces raw HTTP/RPC readers, all
  status polls, lineage caches/TTL, execution projectors, plugin persistence and feed ingestion.
  Display colors map the producer's section/wait category, never elapsed source time or prose.
  Missing publication/SDK is explicit unknown. Missing complete rental coverage is an archive warning.

## Focused coverage

`session-panel/test/canonical-state.test.mjs` and `session-tasks/test/*.test.mjs` mount the actual
shared core cache/SDK/selector in React. They exercise canonical push revisions and removals,
owner/profile/lineage collision, retired socket refusal, exact click binding, <100 ms provisional
withdrawal, failure rollback, returned canonical receipt/pending history, same-key recovery,
later block, collapse control presence, hierarchy fields and unknown-versus-empty behavior.
The action HTTP response is a controlled seam here, not a deployed production-handler claim.

Run from this repository with a compatible isolated core and its Desktop dependencies:

```sh
HERMES_CORE_SOURCE=/path/to/core node --test \
  desktop-plugins/session-panel/test/canonical-state.test.mjs \
  desktop-plugins/session-tasks/test/*.test.mjs
```

## Remaining G5b exit work (not waived)

1. Migrate the old panel feed/expiry/decision tests to the canonical producer/cache boundary,
   retaining equivalent source-expiry, stale-owner, recovery, pending-receipt, hierarchy and
   rendered palette/ETA negative controls. The legacy configured panel glob currently fails;
   it is deliberately retained as outstanding, not silently skipped or called green.
2. Exercise real configured user-steps handler -> endpoint -> mounted consumers, not only the
   shared cache with a controlled HTTP result. Inventory/sessionless action replies still need
   the shared SDK's `object:null + inventory` support.
3. Verify group-only resolving, all wait/ETA palettes and remote navigation/process custody.
   Migrate old user-steps intents rather than abandoning uncertain historical decisions.
4. After all callers move, remove replaced backend feed startup/status producers. Preserve raw
   source and turn-custody helpers and their negative tests. Do not remove a producer while G6
   readers still rely on it.
5. Run the full affected backend and dependency-only Desktop globs, then publish the completed
   G5b exit. G6 readers, G7 inventory/deletions, G8 cross-surface/latency and G9 final independent
   review/CI/paired landing remain separate unmet gates. No installed/native proof is claimed.
