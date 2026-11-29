# Session Tasks — canonical Desktop consumer

The composer-top `strip` contribution renders `sdk.sessionState.useView(scope, storedId)`.
The shared core cache owns publication lifetime, aliases, transport fencing, revisions and provisional
resolving state. This plugin owns compact chip layout and a display-only one-second age clock.
There are no raw HTTP/RPC status reads, lineage walks, local persistence, feed ingestion, TTLs,
execution projectors, or status-polling timers. An unsupported SDK or missing owner/publication
renders **Session state unknown**, never an empty authoritative answer.

Card navigation captures the publication/row's exact connection, profile, board and card ID.
Unresolved remote owners remain non-clickable; there is no ambient or bare-mention fallback.
Hierarchy title/detail/parent/depth come from canonical sections/groups, not parsed card scope.
The panel can suppress the strip with owner-qualified `ownsProgress`; the strip never feeds the panel.

## Contract gaps (not client-side fallbacks)

- Process chips remain non-clickable. The panel retains its existing explicit, owner-scoped read-only
  process viewer; this strip does not invent a second runtime inspector.
- The source can publish machine rows in canonical sections. These become machine chips and archive
  warning lines. There is no complete rental-inventory coverage declaration in SessionState v2;
  the archive guard always adds an **Unverified rented machines** line, including when no rows exist.
- Cross-gateway cards need row profile coordinates and either an explicit connection or the shared
  SDK's trusted gateway-to-connection mapping. No ambient connection or storage heuristic is used.
- Canonical runtime section rows supply rich title/detail/state when present. The compact runtime
  inventory supplies the fallback ID/state only, with no second status read.

## Tests

From the shared workspace root (Node >=26):

```sh
/home/ubuntu/.hermes/tools/node-26.12.1-linux-x64/bin/node --test mods/desktop-plugins/session-tasks/test/*.test.mjs
```

`test/canonical-support.mjs` resolves the sibling `core` by default, or `HERMES_CORE_SOURCE`.
It imports the actual core cache, public SDK and hook, then mounts React in jsdom. Only host atoms
and the action transport are test seams. Obsolete consumer-poll/projector suites were migrated to
owner/profile/lineage isolation, stale-socket fencing, canonical membership/text/revision updates,
provisional resolving/refusal, clock non-classification, and archive-coverage negative controls.
React's MessageChannel tasks and mounted roots are disposed explicitly, so the runner exits naturally.

Without shared core dependencies, mounted tests skip explicitly; `source-contract.test.mjs` still
checks unsupported SDK behavior and prohibits legacy production readers/caches/pollers. The historical
execution fixture/helper remain untouched for any external consumers, but are no longer production
classification inputs or part of this plugin's projector parity claim.
