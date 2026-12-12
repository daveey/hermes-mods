# Throughput Desktop plugin

`view.js` is this view's registration module and compatibility facade (the Desktop entrypoint is `../plugin.js`, the Workspace shell). It preserves
all original named exports and the default registration object. No build step is
required: install/link this entire directory, not just the entry file.

Requires a Desktop/Webapp core with static sibling ES-module support (core PR
#5764). The module graph is acyclic and uses only sibling JavaScript modules,
React and `@hermes/plugin-sdk`. Sibling-only edits need an explicit plugin reload;
reloading the entry recreates its graph in the core runtime.

## Module ownership

- `view.js`: registration, titlebar/status-bar placement and compatibility exports.
- `constants.js`: polling, view, event and shared presentation constants.
- `fleet.js`: hub discovery and safe read/watch fallback routing.
- `snapshots.js`: query keys, payload validation and pushed snapshot cache updates.
- `series.js`: view persistence, rate/stack math and chip summaries.
- `efficiency.js`: historic efficiency, scorecards and gateway/model breakdowns.
- `throttle-model.js`: pure limit, subscription, runway, budget and burst models.
- `charts.js`: shared chart primitives, throughput and efficiency charts.
- `value-chart.js`: value flow chart and calibration queue.
- `throttle-controls.js`: limit/burst controls, subscription tiles and forecasts.
- `breakdowns.js`: concurrency guidance and breakdown tables.
- `sweeper-chart.js`: compression and sweeper charts.
- `panel.js`: tabs, filters and chart/control composition.
- `throughput.js`: query/push lifecycle, mutation handlers and chip UI.
- `session-value.js`: focused-session summary and composer calibration pill.
- `grafana.js`: local Desktop Grafana configuration and dashboard links.
- `styles.js`: shared styles.

## Tests

Run `scripts/test-all -k throughput` from the repository root. For the standalone
Desktop suite, install `tests/package.json` dependencies (or set
`HERMES_DESKTOP_PACKAGE`) and run:

    node --test desktop-plugins/workspace/throughput/tests/*.test.mjs

The harness evaluates the static module graph with mocked SDK and real React,
React Query, Radix and jsdom. Contracts cover the original export inventory,
registration/disposal, shared module identity, acyclic/confined dependencies and
the 800-line production-module ceiling, alongside existing UI/data tests. These
are isolated tests, not evidence of activation in a user's live Desktop.
