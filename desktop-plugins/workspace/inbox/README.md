# Inbox modules

`plugin.js` is the registration/lifecycle entrypoint and backwards-compatible
named-export facade. Requires Hermes Desktop with static sibling-module loading
(core b3367008 or later). No bundler or dynamic import is used in production.

- `aurora-client.js`: canonical Inbox/Aurora store, normalization, gateway routing,
  refresh/action fences, layout helpers, and shared presentation constants/data.
  No imports from views and no React component rendering.
- `asks-list.js`: Attention Inbox, social/weekly drafts, discussion, stale-ask
  banner, and horizontal mail drawer.
- `lanes-sidebar.js`: sidebar lanes and titlebar navigation, consuming the store.
- `lane-deck.js`: lane detail, portfolio/loops, role log, and their view helpers.

The four named modules are public entry points, not monolithic implementation
files. Focused siblings keep every production file under the existing 1000-line
ceiling:

- `client-*.js` separate normalization/layout data, feed reads, lane navigation,
  controls, discussion, prompt submission, card decisions, and role logs.
  `aurora-client.js` composes their per-store factories with explicit shared
  atoms and lazy action dependencies; timers and mutable counters retain one
  owning closure.
- `asks-*.js` separate social/weekly drafts, discussion, provenance, interactive
  decision bodies, the attention page/detail, and the drawer.
- `deck-*.js` separate portfolio/detail rendering, lane health/progress/asks,
  policy/guardian controls, and role views. Plain render helpers receive explicit
  arguments; component hook order is unchanged.

Dependency direction: entry -> views -> client implementation; Lane Deck also
uses the shared stale-ask banner from asks-list. Supporting modules never import
their own public facade. Every store is still created by registration, not at
module scope. Sibling imports share their evaluated client module within one
plugin graph (below the installed loader's 128-file limit).


The Session Panel registration publishes a versioned canonical projection store
at `window.__sessionPanel.projection`. `client-canonical-store.js` attaches the
existing Inbox store by identity; `projection.get('inbox')` returns those exact
atoms, while `projection.get('session-panel')` exposes the owner-qualified model
cache. One service dispatches session-panel push events and visibility changes;
the two safety cadences remain distinct because global Inbox `/items` snapshots
and session-qualified model bundles are different contracts. No raw-card fallback
or global-ask-presence inference is permitted for panel model freshness.

Inbox works without Session Panel. Registration in either order, Panel disable
and hot reload transfer the same Inbox slice between standalone and shared
transport without refetching or copying its optimistic state. Unsubscribe is
identity-qualified and idempotent. Independent lane/loop reads remain in Inbox;
interactive decision receipt verification retains its owner-specific endpoint.

## Aurora push invalidation

`plugin.session-panel.aurora` gateway notifications with payload topics `cards`,
`lanes`, `workers`, `sessions`, or `null` (resync) invalidate Inbox items, the
loop portfolio, and the selected lane/campaign detail. `entity_id` is a hint,
not a reliable lane mapping: notifications refresh the aggregate rather than
patching rows. `client-aurora-invalidation.js` coalesces bursts on a 400ms
leading-edge timer and serializes push passes, retaining one trailing pass for
notifications received during a read. Hidden windows defer until shown.
Portfolio invalidation uses `revalidate=1`: return the cached snapshot while a
single background pass refreshes enrichment, without discarding in-flight view
writes. Explicit `refresh=1` remains synchronous. Selected detail uses its own
SWR refresh; older in-flight reads are awaited first. Cold lane reads overlap
fixed CP getters in a bounded four-thread pool; query-dependent card paging and
optional-read degradation remain owned by the upstream collector.
Disposal removes the subscription, cancels the timer, and fences queued reads.

The 5-minute Inbox poll remains for non-CP inputs. A healthy SSE lease (renewed
by health-only heartbeats every 10 seconds) suppresses redundant visible loop
polls, retaining a 60-second safety read. An unhealthy signal or a lease older
than 25 seconds restores the existing 20-second active / 60-second off-route
fallback. A route change cannot reuse the prior route's lease. Health packets
never enqueue reads. The Inbox backend also subscribes to the replayable CP SSE
stream (one captured request context per profile home), invalidating its item
cache and pushing `plugin.inbox.changed` without periodic CP watermark or asks
reads. Reconnect/resync invalidates the cache too; API writes push immediately.
Local-only stores retain file observation. SSE failures reconnect with bounded
backoff; the Desktop safety/fallback reads remain available.


Required invariant: preserve behavior, registration/disposal, routing, and one
canonical store per registration. Static acyclic modules are the supported
mechanism, not permission to introduce another polling/store owner.

## Sidebar sections

Lanes outside named sections remain a plain list without a heading or filled
container. Named sections use a subtle theme-relative fill, with the chevron and
title left of lane names and section actions on the right. Populated append
zones stay four pixels tall during lane drags: expanding them shifts collapsed
headers under the pointer. Empty named sections retain a visible drop hint.
Ordering, section membership and collapse persistence use the existing local
organization store; no lane policy is changed.

## Tests

    node --test desktop-plugins/workspace/inbox/test/ui-contracts.test.mjs
    node --test --test-concurrency=1 desktop-plugins/workspace/inbox/test/*.mjs

The fast contracts check the four public entries and their complete reachable
acyclic graph, per-file line limits, public reference identity, shared-store view
rendering, and actionable stale-ask retry. Existing
suites retain action, optimistic rollback, concurrency, routing, pane layout,
visibility/push refresh, and disposal coverage. `desktop-plugin-tests.yml`
collects these automatically; the fast contract suite must remain under 3s.

`test/aurora-push.test.mjs` exercises all topics/resync, burst coalescing,
selected campaign refresh, hidden/show, trailing invalidations, older poll races,
disposal fencing, actual plugin event subscription, health-only lease renewal,
expiry/disconnect fallback, route changes, and the 60-second safety poll.
