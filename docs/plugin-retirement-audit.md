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
