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
plugin graph (59 modules, below the installed loader's 128-file limit).
Cross-plugin sharing/session-panel migration is a separate slice; this
extraction does not change session-panel or its refresh behavior.

Required invariant: preserve behavior, registration/disposal, routing, and one
canonical store per registration. Static acyclic modules are the supported
mechanism, not permission to introduce another polling/store owner.

## Tests

    node --test desktop-plugins/inbox/test/ui-contracts.test.mjs
    node --test --test-concurrency=1 desktop-plugins/inbox/test/*.mjs

The fast contracts check the four public entries and their complete reachable
acyclic graph, per-file line limits, public reference identity, shared-store view
rendering, and actionable stale-ask retry. Existing
suites retain action, optimistic rollback, concurrency, routing, pane layout,
visibility/push refresh, and disposal coverage. `desktop-plugin-tests.yml`
collects these automatically; the fast contract suite must remain under 3s.
