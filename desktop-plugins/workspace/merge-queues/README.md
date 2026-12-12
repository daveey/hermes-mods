# merge-queues (Desktop)

Status-bar chip and popover for the `merge-queues` gateway plugin (`plugins/merge-queues`).

- **Chip** (right side, beside `CI`): `MQ <n>` (dimmed when nothing is queued), the oldest wait once something has
  waited a minute (`MQ 4 · 38m`), and a 4 px pip per queued item: green mergeable, blue awaiting checks, grey queued,
  red blocked/failing, amber stalled on a runner. A red dot for a poison pill or red main health, amber for a long wait,
  runner starvation or data older than 2 minutes.
- **Palette**: `Show merge queues`.
- **Panel** (760 px): range toggle `6h | 24h | 7d`, refresh, freshness and API-budget indicators; KPIs (backed up,
  throughput, cycle time median/p90, runner wait by pool); bottleneck banners with `Open ↗`; one card per repo
  (mode pill, `main ✓/✗`, depth and oldest wait, cycle time, runner pools; rows with position, PR, state, time in
  queue, a wait-vs-CI bar and the slowest or failing check); and "Where time goes": median runner wait vs run time
  by job and pool for the range.

Links open in the browser through `ctx.os.openExternal`. Tooltips are CSS (`data-tip`), not native `title`s.

Transport: one `GET /v1/status?range=…` per connected gateway. While that gateway pushes
`plugin.merge_queues.snapshot` (last push within 2 minutes) it is not polled, only re-read every 4 minutes; otherwise
it is polled every 30 s while the window is visible, with backoff (30 s → 5 min) on errors.

Needs the backend enabled and a `merge-queues.yaml` on the gateway; otherwise the panel says it is not configured.

Tests: `node --test desktop-plugins/workspace/merge-queues/tests/*.test.mjs` (set `HERMES_DESKTOP_PACKAGE` to a package.json
whose `node_modules` has react, react-dom, jsdom, @tanstack/react-query and radix-ui, as CI does).
