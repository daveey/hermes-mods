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

## G5b action and feed-boundary evidence

The SDK accepts explicit sessionless inventory actions (`inventory:true`, empty
`session_id`), validates owner/profile, revision and both outer/embedded request-bound
resolution receipts, and refuses unavailable coverage or a retired socket generation.
Late responses/snapshots cannot replace newer pushed inventory. Kanban controls share
its immediate resolving state and refusal rollback; there is no invented lineage.

`plugins/user-steps/tests/test_session_state_mounted_action.py` composes actual configured
production registration and the FastAPI endpoint with the shared SDK/cache and mounted
Panel plus Strip (`test/fixtures/configured-action-render.mjs`). It checks wrong-revision
refusal, real click, immediate provisional state, actual recorded pending response,
revision equality, exact binding and duplicate replay. This is an isolated loopback
owner fixture, not deployed transport or native Desktop proof.

### Legacy feed test migration map

`test/feed.test.mjs` tests the shared SDK boundary, not deleted panel transport APIs.
The former 31 feed tests are consolidated into nine behavioral cases; ownership changes
are explicit below, not a claim that the entire old panel glob is green.

| Former feed tests | Replacement / disposition |
| --- | --- |
| active/warm register, interest renewal, catch-up/peek/retry, stream re-register, unsupported endpoint | Removed transports. Mount/focus/push makes no legacy HTTP/RPC call; unavailable canonical source renders unknown and recovers by push. Core cache/runtime tests own socket reconnect/retirement. |
| composite cache keys, profile-route switch, aliases | Actual shared cache/SDK: distinct connection/profile owners, lineage/middle aliases, missing routes; no ambient/raw fallback. |
| overlapping responses, stable revisions, wrong shape/owner | Actual wire rejects malformed collections and foreign profile/gateway without replacing current state; older pushes lose, crossing snapshots retain newer state, removed lineages cannot resurrect. |
| cache trimming and warm eviction | Panel has no cache, persistence, warm entries or interest to trim. 220 source-owned lineages remain readable without focus registration; inventory bounds are producer-owned, not silent client truncation. |
| native-wait/diagnostic TTL expiry | Client TTL intentionally removed. Old timestamps stay canonical until producer unknown/removal or transport retirement; reducer expiry tests remain authoritative. Display ticks do not reclassify. |
| teardown/reset and cold-gateway old revision | Panel lifetime does not retire shared transport. New socket generations accept lower revisions; retired generations cannot publish. |

The canonical suite also covers group-only resolving, all wait categories with/without
ETA, retained last-known category, nested hierarchy and remote process navigation.
Core-dependent tests skip only when no core is selected; explicitly selecting a core
without its dependencies fails, rather than silently substituting another tree.

Latest configured full panel/tasks run: 390 tests, 273 pass, 116 fail, 1 skip.
An initial dependency-only-path run (347 tests, 232 pass, 102 fail, 13 skip) still
implicitly discovered the sibling core through the canonical helper; it is not a
core-free qualification. A subsequent committed-source `git archive` in a directory
with no sibling core, using only standalone React/react-dom/jsdom dependencies, runs
330 tests:183 pass,85 fail,62 skip. Both full qualifications remain RED. Focused canonical/feed/process/tasks
selection: 57 pass, zero fail/skip. The isolated configured endpoint/mounted composition
passes one selected case. Core selection: six files/91 pass; renderer typecheck and
22-check repository gate pass. These are overlapping selections, not additive totals.

## Remaining G5b exit work (not waived)

1. Migrate the old panel feed/expiry/decision tests to the canonical producer/cache boundary,
   retaining equivalent source-expiry, stale-owner, recovery, pending-receipt, hierarchy and
   rendered palette/ETA negative controls. The legacy configured panel glob currently fails;
   it is deliberately retained as outstanding, not silently skipped or called green.
2. Extend configured endpoint/mounted composition to remaining remote recovery/refusal cases;
   the local configured case and SDK inventory reply support now pass as described above.
3. Preserve the added group-only resolving, wait/ETA palettes and remote process custody
   regressions through the remaining legacy audit and decision-suite migrations. Historical
   uncertain user-steps intents remain locked with stable provenance, never abandoned.
4. After all callers move, remove replaced backend feed startup/status producers. Preserve raw
   source and turn-custody helpers and their negative tests. Do not remove a producer while G6
   readers still rely on it.
5. Run the full affected backend and dependency-only Desktop globs, then publish the completed
   G5b exit. G6 readers, G7 inventory/deletions, G8 cross-surface/latency and G9 final independent
   review/CI/paired landing remain separate unmet gates. No installed/native proof is claimed.
