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

Dependency direction: entry -> views -> client; Lane Deck also uses the shared
stale-ask banner from asks-list. Every store is still created by registration,
not at module scope. Sibling imports share their evaluated client module within
one plugin graph. Cross-plugin sharing/session-panel migration is a separate
slice; this extraction does not change session-panel or its refresh behavior.

Required invariant: preserve behavior, registration/disposal, routing, and one
canonical store per registration. Static acyclic modules are the supported
mechanism, not permission to introduce another polling/store owner.

## Tests

    node --test desktop-plugins/inbox/test/ui-contracts.test.mjs
    node --test --test-concurrency=1 desktop-plugins/inbox/test/*.mjs

The fast contracts check the four-module acyclic boundary, public reference
identity, shared-store view rendering, and actionable stale-ask retry. Existing
suites retain action, optimistic rollback, concurrency, routing, pane layout,
visibility/push refresh, and disposal coverage. `desktop-plugin-tests.yml`
collects these automatically; the fast contract suite must remain under 3s.
