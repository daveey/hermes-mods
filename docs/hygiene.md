# Fast unused-code checks

CI's `hygiene / unused-code` runs on every PR and main push on GitHub-hosted
runners with read-only repository permissions. No core checkout or private
credentials are needed. Locally, use Node 22.23.4+ and Python:

```sh
python -m pip install ruff==0.17.6
ruff check .
npm run lint
python scripts/test-hygiene
```

The npm scripts fetch exact top-level tool versions (ESLint 10.16.0 and Knip
6.55.0) via npm exec. Like the existing desktop CI dependency installation,
transitive dependencies are resolved by npm, not locked. There are no runtime
npm dependencies at the repository root.

## Required invariant

Unused Python imports in the audited modules, unused JS bindings/imports, and
unused non-entry JS helper exports and orphan modules must fail CI. Removing unused bindings must
not remove calls with initialization/validation side effects, runtime host
entry points, compatibility probes, or pytest fixture exports.

## Scope and suggested mechanism

- Ruff F401 initially covers the eleven standalone files explicitly listed in
  `ruff.toml`. This is a bounded first sweep, not a claim of whole-tree Python
  cleanliness. Expand the list after auditing each module's loading contract.
  In particular, dashboard fragments composed with `exec(..., globals())`,
  deliberate compatibility-import probes, and fixture imports need manual review.
- ESLint checks all JS/MJS under `desktop-plugins/` and `plugins/`, including
  tests. Only `no-unused-vars` is enabled; unused callback arguments, caught
  exceptions, and object-rest siblings are allowed. This avoids mixing a
  browser/global/style migration into the dead-code gate.
- Knip checks helper exports through the same JS project graph. Host-loaded
  `plugin.js` files and executable tests/browser harnesses are entries, including
  string-based bundler entry points and SDK aliases. Entry exports remain public
  host APIs; exports used inside their own module are allowed. Update `knip.json`
  when adding a genuinely external loader, rather than suppressing a helper.
- Dependency/unresolved checks are not enabled: SDK modules come from the host,
  and several test packages are resolved through `HERMES_DESKTOP_PACKAGE` or
  explicit harness-dependency paths. The existing test manifests' declared
  dependencies were checked and are still used; none were removed speculatively.

`scripts/test-hygiene` uses isolated source fixtures and the real tools/configs
to demonstrate all three rejection paths and corresponding passing controls,
including preservation of host entry exports. Behavioral coverage stays in the
owning plugin suites and the existing desktop-plugin-tests workflow.
