# Plugin retirement audit

## Required invariant

Delete confirmed retired source and stop reinstalling it, without removing a shared dependency or
silently restoring UI that an installed plugin currently suppresses. Preserve user-owned directories
and keybind overrides. A repository inventory is not a measurement of loaded plugins, startup time,
or resident memory.

## Scope and baseline

Reviewed the eight candidates below at `64a49625a` (2026-12-09). The repository contains 22 backend
`plugins/*/plugin.yaml` manifests and 19 Desktop `desktop-plugins/*/plugin.js` entries, not the older
32 + 20 count. Top-level Python helpers are not independently discoverable plugins. Four candidates
had already been deleted by merged PRs; no additional candidate can be deleted safely on the
available evidence. This change closes remaining installer/catalog cleanup rather than claiming
another runtime reduction or an unmeasured startup improvement.

| Candidate | Decision | Evidence |
|---|---|---|
| `plugins/sqlite_ro.py` | Keep: shared library, not a loaded plugin | No `plugin.yaml`. Imported by account-usage (`forecast.py`, `selection.py`), runners (`fleet.py`, `receipts.py`), inbox (`store.py`), session-mentions, user-terminal and other readers. `tests/test_sqlite_ro_guard.py` exercises its WAL-safe read-only behavior. Deleting it breaks consumers rather than reducing plugin discovery. |
| `desktop-plugins/hide-date-dividers` | Keep: behavior not equivalent to a small CSS rule | `plugin.js:38–55` expands collapsed date groups before hiding them and preserves status dividers. Core's `session-date-groups.ts` omits sessions in collapsed groups. CSS-only hiding can strand those sessions. Core still offers date/project/status/profile grouping, not flat recency. |
| `desktop-plugins/hide-sidebar-nav` | Keep: supported preference contribution still consumed | `plugin.js:18–37` contributes hidden IDs to `sidebarNav.prefs`. Core's `simplified-global-nav.tsx:318–333` still applies those preferences to the global rail, including Library/Artifacts, Routines/Cron and plugin pages. Session Transfer still registers a matching `nav` contribution. Removal of the old session-sidebar navigation block does not retire the global-rail behavior. |
| `plugins/owner-recommendation-guard` | Already deleted | Merged PR [#782](https://github.com/daveey/hermes-mods/pull/782), commit `c42399c38a0f4b94ee86c65269b68d0d811db95c`. Neither backend nor Desktop source exists in this baseline. Installer already prunes historical links and disables backend registration. |
| `plugins/prompt-coach` | Already deleted; finish installer cleanup | Merged PR [#771](https://github.com/daveey/hermes-mods/pull/771), commit `656751acd366514e5570a74b74017684ae68a287`. Backend and Desktop source removed. Add both names to explicit legacy link cleanup, including valid links into old checkouts. |
| `plugins/compute-rentals` | Keep: active inventory and shared bridge dependency | Enabled in the synchronized backend inventory and linked on both inspected Desktop hosts. `plugins/session-panel/inputs.py` reads its inventory API; `plugins/runners/fleet.py` imports `compute-rentals/pg_bridge.py` for the worker-scaler ledger. Desktop also supplies an archive guard for sessions holding rentals. Removing the panel alone loses that guard. |
| `plugins/system-one` | Already deleted; finish installer cleanup | Removed by #771, same commit as prompt-coach. Add its backend name to explicit cleanup so a valid historical symlink is removed and old enablement disabled. |
| `plugins/spin-out` | Already deleted; finish documentation cleanup | Merged PR [#776](https://github.com/daveey/hermes-mods/pull/776), commit `c42fd38debbd2b677168507048578f92cb6d6ca0`. Backend and Desktop deleted; installer already prunes their links. Remove stale catalog/shortcut advertising. Historical search-key remaps remain user settings, not a reason to keep the deleted plugin. |

The core sidebar references above were checked at `530ef0c` under `apps/desktop/src/`:
`lib/session-date-groups.ts`, `store/layout.ts`, `store/sidebar-nav.ts`, and
`app/chat/sidebar/{sessions-section,virtual-session-list,simplified-global-nav}.tsx`.
Read-only host inspection found both hide plugins and compute-rentals linked on both Desktop hosts.
Link presence establishes installation, not an enabled-state or successful-boot claim.

## Full guard/shim follow-up audit

Re-inventoried at `f582a07fc6f872b51e84ded9aa80d6c48ab525b0`: 21 backend
manifests and 18 Desktop entry points. Count discoverable manifests/entry points,
not helper modules, installed third-party plugins, or empty directories. The earlier
28-backend request is historical; it is not a target requiring seven arbitrary deletions.

The six named guard candidates (`backend-restart-guard`, `branch-pin-guard`,
`evidence-clobber-guard`, `kanban-db-hint`, `kanban-pr-wake-guard`,
`kanban-wait-chain-guard`) were all deleted by
[`2a9681e31`, PR #746](https://github.com/daveey/hermes-mods/pull/746).
Later source retirements include `repo-loop` (#818, `1d085b237`),
`kanban-honest-done` and `session-repair` (#860, `78bbe8979`),
`core-update`, `push-guard` and `ship-only-guard` (#920, `ba97f6b7c`),
and `session-rotate` (#994, `b9660d1c4`). Do not resurrect their source to
perform the same deletion again.

### Remaining backend inventory

Every row is retained: each supplies an implementation responsibility not replaced
merely by enforcing card transitions in Aurora or branch rules in GitHub. Source
references are relative to this repository. A manifest describes responsibility;
it does not prove a particular host has enabled or successfully loaded the plugin.

| Plugin | Responsibility / reason not to delete | Source |
|---|---|---|
| account-usage | Per-credential attribution and usage/forecast data for the UI | `plugins/account-usage/plugin.yaml:3` |
| browser-focus | Native browser focus and Live Chrome assistance | `plugins/browser-focus/plugin.yaml:3` |
| chrome-recycle-guard | Host-local orphan browser/daemon cleanup; timer helper, not a CP transition guard | `plugins/chrome-recycle-guard/plugin.yaml:3` |
| compute-rentals | Read-only cloud inventory and session ownership registry; shared consumers above | `plugins/compute-rentals/plugin.yaml:3` |
| cpu-budget | Host CPU measurement library/one-shot CLI, not a card-state shim | `plugins/cpu-budget/plugin.yaml:3` |
| hub-status | Gateway state and transition history feed | `plugins/hub-status/plugin.yaml:3` |
| inbox | Inbox proposals, typed actions and associated application APIs | `plugins/inbox/plugin.yaml:3` |
| live-checkout-guard | Protects local deployment files and live checkout mutations before commit; git/CI cannot protect uncommitted runtime bytes | `plugins/live-checkout-guard/plugin.yaml:3` |
| llm-split | Quota/traffic visualization and routing-weight controls | `plugins/llm-split/plugin.yaml:3` |
| mac-ops | Explicitly enabled, owner-scoped native machine tools | `plugins/mac-ops/plugin.yaml:3` |
| merge-queues | Queue observation, bottleneck analysis and UI data | `plugins/merge-queues/plugin.yaml:3` |
| oauth-keepalive | Refreshes idle subscription credentials; CP card invariants do not refresh tokens | `plugins/oauth-keepalive/plugin.yaml:3` |
| pool-llm | Subscription routing, account selection and bounded inference service | `plugins/pool-llm/plugin.yaml:3` |
| remote-screen | Native remote screen capture/input tools | `plugins/remote-screen/plugin.yaml:3` |
| runners | Observed worker/runner inventory and authenticated cached API | `plugins/runners/plugin.yaml:3` |
| session-mentions | Cross-gateway session/task tooling and courier protocol | `plugins/session-mentions/plugin.yaml:3` |
| session-panel | Produces/pushes the panel model; CP storage alone is not this application feed | `plugins/session-panel/plugin.yaml:3` |
| slack-workspace | Slack engagement, context and action tooling | `plugins/slack-workspace/plugin.yaml:3` |
| tailnet | Broker-mediated remote execution/copy tools | `plugins/tailnet/plugin.yaml:3` |
| throughput | Metrics presentation and runtime throughput controls | `plugins/throughput/plugin.yaml:3` |
| user-terminal | Native terminal jobs and remote courier delivery | `plugins/user-terminal/plugin.yaml:3` |

### Remaining Desktop inventory

Every row is retained. Consuming a core API or SDK contribution area does not
make the consumer redundant: deleting it also deletes the user-facing behavior.
The two hide plugins' nontrivial core interactions are documented above.

| Plugin | Responsibility | Registration source |
|---|---|---|
| account-usage | Subscription usage chips, forecasts and account controls | `desktop-plugins/account-usage/plugin.js:1633` |
| browser-focus | Browser visibility toggle and interactive Chrome pane | `desktop-plugins/browser-focus/plugin.js:861` |
| compute-rentals | Inventory/ownership UI and archive protection | `desktop-plugins/compute-rentals/plugin.js:1355` |
| hide-date-dividers | Expands collapsed date groups before hiding their dividers | `desktop-plugins/hide-date-dividers/plugin.js:69` |
| hide-sidebar-nav | Contributes global navigation hiding preferences | `desktop-plugins/hide-sidebar-nav/plugin.js:32` |
| hub-status | Gateway uptime, restart and outage history chip | `desktop-plugins/hub-status/plugin.js:645` |
| inbox | Attention Inbox and lane/repository loop UI | `desktop-plugins/inbox/plugin.js:17784` |
| llm-split | Quota/traffic split chip and routing controls | `desktop-plugins/llm-split/plugin.js:375` |
| merge-queues | Queue chip and bottleneck panel | `desktop-plugins/merge-queues/plugin.js:927` |
| runners | Fleet slot chip and machine/runner panel | `desktop-plugins/runners/plugin.js:1991` |
| screen-share | Click-only transcript directive opening native Screen Sharing | `desktop-plugins/screen-share/plugin.js:51` |
| screenshot-mention | Composer screenshot attachment shorthand | `desktop-plugins/screenshot-mention/plugin.js:205` |
| session-mentions | Cross-gateway mention UI and request courier | `desktop-plugins/session-mentions/plugin.js:2032` |
| session-panel | Renders the backend-owned panel model | `desktop-plugins/session-panel/plugin.js:2672` |
| session-transfer | Export/import workflow UI across registered gateways | `desktop-plugins/session-transfer/plugin.js:411` |
| task-mentions | Live card references and inspection popups in transcripts | `desktop-plugins/task-mentions/plugin.js:692` |
| throughput | Throughput and budget metrics/control UI | `desktop-plugins/throughput/plugin.js:3448` |
| vetter | Vetter health, history and spot-check feedback UI | `desktop-plugins/vetter/plugin.js:1234` |

No additional whole-plugin deletion is supported by this inventory. Keep the
synchronized enabled policies free of retired names, but preserve explicit disabled
lists: a disabled historical name is not an enabled plugin. Verify installed source,
activation receipts and the running Desktop separately; neither this audit nor a
passing fixture suite is proof of live Desktop loading.

## Cleanup and verification

- `install.sh` explicitly disables retired backend names and removes their symlinks even if an old
  checkout still exists. Generic dangling-link cleanup remains as a backstop.
- Real directories from `--copy` or user installations are never deleted. Retired backend copies are
  disabled; a real Desktop copy must be moved outside `desktop-plugins/` by its owner if still used.
- Remove 29 stale README catalog rows that pointed to already absent plugins, and change the manual
  install example to an existing backend/Desktop pair. A catalog regression test rejects absent rows.
- `tests/test_desktop_plugin_ci.py` tests valid legacy links, repeated installation, backend disable
  calls, preservation of real copies and all four retained plugin installations. Its fixture uses a
  disposable OS home, explicit absent Claude settings and stubbed Git/Hermes/gitleaks; no live config
  or private hook settings are modified.

Suggested verification mechanisms (not additional authority or mandatory machinery):

    python3 -m unittest -v tests.test_desktop_plugin_ci
    scripts/test-all --no-core --exact -k tests -k repo-guards
    scripts/test-desktop-plugins

A clean Node test run is not a native Desktop boot. Report fresh isolated Desktop startup separately
from read-only observations of an existing user window. Do not restart the user's app or inject
input merely to create a boot receipt. No new plugin, hook, watcher or background poller is added.
