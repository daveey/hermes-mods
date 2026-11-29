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

## G5b mounted parity qualification

The configured full Panel/Strip glob now passes **335 tests, zero failures/skips**
(`g5b-full-v5.log`), including separately executed nested audit (3 cases) and
canonical custody/deadline (25 cases) fixtures. Do not sum nested and parent counts.
The real core SessionState suite passes **54 files / 542 tests**. Earlier red runs
remain retained in task evidence, not relabeled green.

Ported structural/golden tests retain hierarchy, consent, palette/ETA, exact owner
navigation, request binding, recorded-decision dedup and locked uncertain intents.
The old 31 feed cases and retired hub cache/TTL cases are consolidated at the actual
shared cache/SDK boundary; the real `SessionStateStore` produces source-deadline
publications. Display ticks no longer withdraw authority. Non-running reason tests
still exercise actual producer expiry; their render-only future-clock controls now
assert no client reclassification. Structured wait descriptions remain available in
the actual waiting-row tooltip, not duplicated as visible prose.

The shared 17-scenario fixture now uses actual source collection and core reduction.
Original goldens are unchanged. Explicit checked source-adapter deltas: the collector
publishes an empty observation list rather than omitting it; hydrated block reasons
add Details and supply primary clock wording; the separately landed historical
running-category correction retains `last_wait_kind: agent`. Every other golden
field, binding, palette, hierarchy and mounted membership is compared unchanged.

These controls exposed product gaps that are fixed, not waived: core's missing
structured `blocker`/`waiting_since` stage; coherent stale caller request-owner,
request-ID/revision/admission mutations; Strip display clocks; terminal-history chips;
and prefixed runtime IDs losing canonical metadata. Core port tests retain their
original captures while excluding only the two restored additive fields, whose
behavior has dedicated positive/negative and real collector regressions.

A core-free current-source snapshot without a sibling core, using standalone Desktop
dependencies, passes **212 of 275 cases, 63 explicit core-dependent skips**. The first
snapshot attempt omitted a shared plugin helper and failed; the complete source copy
passes. This is not core-backed or installed/native proof. The complete serial backend
qualification returned RED: panel exceeded the existing 1500-second suite bound after
assertion failures; user-steps completed with 2095 passed, 2 failed and 79 guarded skips.
The two user-steps failures exposed implicit presentation constructing a Mirror and
performing board discovery outside its closed two-database snapshot. Both implicit and
explicit readers now use captured Presentation, with a fail-fast discovery tripwire;
16 focused reader/presentation tests pass (8 guarded collection skips).

Panel's 12 reproduced shadow failures were historical expectations that the core port
omits `blocker` and `waiting_since`; G5b restored those display fields. The immutable
P2 manifest remains retained. The comparator now requires each restored historical
leaf to equal its exact legacy value on both sides, while preserving the shared-parent
resolved `then` omissions. Committed ordinary/group resolutions assert six exact added
leaves. Omission mutation controls reject either restored field disappearing; no wildcard
suppression or changed golden files. All 32 shadow/shared-golden cases pass. Separately,
263 model/non-running/needs-you tests pass; these selections overlap broad coverage and
must not be summed.

Guarded remote composed qualification passed with 38 required / 136 total PASS / 0 SKIP
using the seven-file real-core/courier runner and fail-closed manifest validator, at the
previous paired source heads. This remains isolated owner/courier proof, not native proof.
Public-source snapshots are task-owned test artifacts only. Full backend qualification
on the corrected source remains required; interrupted fail-fast discovery is not green.

## Remaining G5b exit work (not waived)

1. Run the complete affected backend suites with recoverable background ownership;
   do not repeat broad runs without retaining their per-suite results. Complete the
   configured remote recovery/refusal manifest qualification.
2. Recheck the configured endpoint→mounted composition after the current-binding
   guard, then publish both recoverable heads. Backend feed/startup deletion follows
   G6 callers: preserve raw source and turn-custody helpers until then.
3. G6 readers, G7 inventory/deletions, G8 all-surface/latency and G9 final independent
   review/CI/paired landing remain unmet. No interim landing or deployment.

