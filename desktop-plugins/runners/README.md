# Runners Desktop — machines and slots

Status-bar chip (order 6) and panel. The chip has one 4×4 px pip per card slot in two rows,
with the outlined hub group first and worker machines sorted by name. There are no text labels.
Busy pips are green, red when their hub/worker pool's usable slots are full; free pips are grey.
Throttled slots hatch amber at the end. Draining machines have blue busy pips and faint blue
outlines for leaving capacity; lost machines have red busy pips and a red group outline.
Launching workers pulse amber: pips fill by elapsed boot time / median launch-to-ready time in
the last 24-hour scaler ledger window (34 minutes without completed boots). They use the most
common registered worker slot count (six without registry evidence), but contribute no scheduling
capacity until ready. Registered machines under the scaler's enrolling hold keep the same amber
boot progress (from their ledger launch timestamp), not the blue draining/leaving state. Ordinary
holds remain draining; the popover's existing enrolling label is unchanged. The chip and each group have per-machine tooltips; the accessible name
retains hub/worker totals and names launching workers. Reduced motion disables the pulse.
A status dot appears only for warn/bad (stale data, lost machine). The popover layout is unchanged.

The Runners panel now contains **gateway workers only** (see the independent CI chip below):

- **Gateway workers**: machines that run Kanban card runs, from the Board machine registry. Slots are the
  registry's `max_card_runs` (this gateway falls back to its own `kanban.max_in_progress`; otherwise
  "slots not set" and only the busy count). Busy slots are live Board leases from the gateway's sync-shadow
  board replicas: hover shows card id, title, board and run time; click opens the card. The section header adds
  `· N waiting`: unleased ready cards assigned to profiles the machine-wide gateway dispatcher can spawn
  (existing profiles permitted by `kanban.dispatch_profiles`, evaluated under the Kanban home, not the UI profile).
  Each row splits this queue into `N waiting` (placement fits here) and `N can't run here` (labels, including
  skill labels, machine pins, creator/workspace restrictions, pinned-only policy, or another gateway's
  default-placement card that a machine with `explicit` pickup never takes). Hover either number
  for its meaning. Portable cards may fit multiple rows but count once in the header. Availability, holds,
  quotas and transient admission limits are separate: a fit does not promise immediate dispatch.
  The projection assumes the shared board's machine-wide dispatcher policy; it does not inventory remote
  profile configs. Older gateways and unreadable replica scans show no waiting count, never a false 0.
## CI (GitHub Actions)

A separate **CI** chip (order 7, right of Runners) opens its own panel. Mac then Linux each show a
2-row grid of round 4×4 px pips, one per observed self-hosted runner, and a green count of running
elastic jobs (hidden at zero). Busy pips are green, or red when all ready online runners in that
section are busy. Idle pips are grey, offline pips hollow, and readiness failures get a red ring
and a red status dot. Unknown runners are counted as not observed, never idle capacity. Stale
CI data dims the chip to 45% and shows an amber dot (readiness red takes precedence).
The tooltip names each OS's busy/online count, offline runners, running providers and observation age.

The panel lists **Mac**, then **Linux**: online self-hosted rows, one row per elastic provider with
busy counts by size, then a muted offline/unobserved line. Finished elastic registrations and
deregistered runners appear only as hidden counts. Provider identity and OS come from the fleet
projection's `os`, `provider`, and `size` fields; Blacksmith, Namespace and ephemeral hub CI VMs
never contribute fixed-capacity pips. Older gateway responses use a compatibility fallback.

Each runner retains its entity id (`runner_…`). Click or hover its pip (or its name in the offline
line) for **Repair in new session** / **Open repair session**. The captured owner route, enrollment
`features.repair_sessions`, incident checks, idempotency and epoch fencing are unchanged.
**Show CI** opens this panel; **Show runners** opens gateway workers only. Both chips observe the
same query cache, with Runners owning the single fleet polling interval.

Gateway workers stay a flat list. Each gateway machine is one line under a column header
(Machine, Slots, Waiting, Can't run, CPU, RAM, Disk free, Busy): rows hold bare numbers and bars, the
header carries the unit, and all rows share one column grid. Flags and reasons (pinned only, slots not set, on hold,
not seen, load N min old, load not reported) are a tooltip on a small ⓘ at the right end of the row,
shown only on machines that have any (drawn by CSS: native `title` tooltips do not appear in the Desktop popover). A stale load greys its cells and an unreported one shows "–". The panel is as wide as this table (at least 680 px, at most the window) and reserves a gutter for its scrollbar.

Load: each gateway machine reports CPU load, RAM in use and disk space to the Board every 30 s (core
`hermes_cli/machine_metrics.py` → `POST /v2/machines/me/metrics`, returned by `GET /v2/machines`). The row
shows a bar and a number under the CPU, RAM and Disk free headers (CPU = 1-min load ÷ cores; a bar at 90 % or more is
orange), "–" (hover: "load not reported") until the machine's core has the reporter, and grey cells (hover: "load N min old") after 2 min.
CI's panel is an activity/readiness view; host load telemetry remains in the backend but is not drawn there.

Slot styles: filled = busy, outline = free, dotted = offline/unknown, hatched = draining (registry `hold`; a held machine with nothing running that the Board has not seen for 10 min is "stopped": it has no row and no slots in any total, only its name in the "N off: ..." line under the grid),
red = lost (machine holds cards but the Board has not seen it for 10 min). An asleep machine with nothing
running is grey with "not seen for N min". A section the gateway cannot read says Unknown/Stale with the reason.

## Worker autoscaler limits

On the autoscaler's gateway, the panel shows **Min workers** and **Max workers** sliders
(0–5), their confirmed values, and the number of autoscaler slots in **ACTIVE** state
(not card execution slots). Raising min above max raises max; lowering max below min lowers min.
Dragging previews only. Pointer/key release or blur commits after a 200 ms debounce; saving disables
the controls. The returned CLI read-back replaces the draft. An unconfirmed write shows an error and
removes the controls until the next successful read; it is never retried automatically.

The authenticated `/api/plugins/runners/v1/scaler/limits` endpoint supports GET and POST
`{"min":1,"max":5}`. Both use the installed `hermes-workers` CLI: GET runs `status --json`, POST
runs `scale --min N --max M --json` (the CLI owns the tick lock and atomic configuration/ASG write).
Booleans, floats, extra/missing fields, min > max and values outside 0–5 are rejected. CLI exit 2
maps to HTTP 400 with its error; missing CLI or exit 3 means 404 unsupported; broken output,
timeouts and other failures mean 503. Successful responses carry `contract_version:1`, `ok:true`,
`min`, `max`, `active`, `asg_max`. Limits are machine-wide, not per UI profile.

The Desktop discovers one route per connection, preferring its default profile, ignores 404s,
and pins POSTs to the route that answered GET. Multiple responding autoscalers prevent writes
rather than guessing an owner. An unrelated unreachable gateway does not block a responding
autoscaler; when none responds, non-404 errors are shown. Older/non-scaler gateways show no controls.
The API inherits the fleet route's token/cookie authentication and mutation Origin checks.

Regression coverage: `plugins/runners/tests/test_scaler_limits.py` exercises authenticated HTTP,
validation, unsupported hosts, CLI argv/read-back and failure mapping;
`desktop-plugins/runners/tests/scaler.test.mjs` exercises the real panel slider-to-POST path,
release debounce, keyboard/zero bounds, owner routing, errors and unmount cancellation.

## Card slots per worker

Beside the worker-count controls, **Slots per worker** sets the default card concurrency
for managed workers (integer 1–32). Drag to preview; release the pointer/key or blur to
save after 200 ms. Explicit per-worker overrides are preserved when the default changes.

Click a managed worker's **BUSY** total (for example `4/16`) to open its number editor.
Choose 1–32 and **Save**, or **Reset to default** to remove the override. Overridden rows
show a subtle dot; hover the total for e.g. `16 default · 12 for this worker`. Only slots
returned by the scaler are editable; unrelated gateways have no editor. The BUSY total
and pips remain fleet-observed capacity, not a guess that a desired change applied.

The authenticated `/api/plugins/runners/v1/scaler/caps` GET runs `status --json` and returns
`{contract_version:1, ok:true, default:16, overrides:{}, slots:[{slot,cap,override}], apply}`.
POST accepts exactly `{"all":12}`, `{"slot":"worker-a2","cap":12}` or
`{"slot":"worker-a2","clear":true}` (booleans/floats/extra fields and values outside 1–32 are
rejected with 400; slot names are `worker-aN`, the CLI checks membership). Auth, Origin checks and
connection discovery match the limits endpoint.

**POST only starts the change.** `hermes-workers cap` writes the desired config first, then applies it to
each live worker over SSM in turn (about 25 s per worker), which is minutes for a full pool: far past any
request timeout. So the gateway runs `cap --all N --json` / `cap --slot S N --json` / `cap --slot S --clear
--json` in a background thread (up to 10 min), waits at most 2 s, and answers
`{contract_version:1, ok:true, apply}`. `apply` (also on every GET; `null` before the first change since the
gateway started) is `{state: running|done|failed, request, started_at, finished_at, error, slots}`, where
`slots` are the CLI's per-worker `{slot, cap, applied, error}` rows and `error` joins the failed ones
(`worker-a1: …`). Only one change runs at a time: a POST while one runs is 409. Nothing is retried.
Each POST snapshots its own job, even if a subsequent POST has replaced the GET's latest-job view.

Orderly router teardown closes cap admission (503 on the retiring router), then drains its mutation
thread before the lifespan exits. Cancellation is propagated only after drain; a CLI mutation is not
killed or retried because its outcome could be unknown. A replacement router must start after that
predecessor lifespan exits. The CLI timeout normally bounds drain to 10 min; an external hard-kill
can interrupt this policy and loses the in-memory receipt. This is not durable job history or a
cross-process ownership transfer. The CLI's own mutation lock remains a separate fence. Actual
production predecessor/successor ordering and hard-kill recovery have not been observed here.

The panel GETs the pinned owner right after the POST, so the new desired value shows at once. While
`apply.state` is `running` it shows **Applying to workers…**, disables every slots control and re-reads every
3 s; a `failed` apply shows `Not applied on every worker: …` until the next change. Requests time out
after 20 s, so "Saving…" can never outlive the request. Changes do not restart a worker or cancel its
running cards; a worker whose daemon predates live cap reload reports its slot as not applied.
Discovery, fast polls and post-write readback share an accepted-completion watermark. Starts allocate
sequence numbers but do not invalidate pending reads: even sustained 4–19 s replies (slower than the
3 s cadence, below the 20 s timeout) can end Applying. Once a newer completion is accepted, an older
running response cannot erase its failure or re-disable controls. Displayed discovery errors advance
the watermark too; ignored fast-poll transport failures do not. Client-generation/unmount and
write-revision fences remain authoritative; reads begun before a draft/write cannot replace readback.

Regression coverage: `plugins/runners/tests/test_scaler_caps.py` exercises HTTP auth, validation, CLI
argv, the background apply (POST answers before a slow apply ends, GET progress, 409 while running,
per-worker failures, refusals, broken output, overlapping POST attribution and normal/cancelled teardown
with admission refusal, drain and a subsequent fresh-router job); `tests/caps.test.mjs` exercises the real panel
slider/row-editor-to-POST paths, readback, the applying state and its re-enable, managed membership
and unmount cleanup, delayed fast/fast and both fast/regular orderings, transport-error recovery and
pre-write-poll versus readback ordering. Mounted real-client logical-clock regressions additionally
exercise sustained 4 s and 19 s DONE/FAILED replies with registered 3 s/15 s callbacks, variable/reversed
latency across all four read-path pairs, recovery, ignored fast-error non-acceptance and timer cleanup.
These use fictional transport; they do not measure production latency or native Desktop behavior.

## Token throttle and crossed-out slots

With the throughput plugin on the gateway, the panel shows its token throttle above the gateway table: the same
0-100 % level as the Throughput panel (`GET`/`PUT /api/plugins/throughput/v1/throttle`), the cap, the fleet rate
any subscription pool the pacing governor has paced or held, and how many card starts it held in the last
5 minutes. Pacing is text only: the governor's per-machine limits are not published, so no slot is crossed out
for it. Dragging previews; releasing sets the level.

Each gateway row then crosses out the slots a limit will not let run. The gateway answers with, per machine,
its token cost per slot and `allowed`: the slots its share of the token cap pays for
(`plugins/throughput/slots.py`). Slots are drawn busy first, then
free, and every slot past `allowed` gets an X: a free one "cannot start", a busy one "over the limit". The
reason is the slot's hover text and a line in the row's ⓘ. The **Tok/slot** column is in+out tokens per busy
slot per minute over the last 15 minutes (grey when it is the fleet median because the machine ran too little
to measure, "–" when unknown). A machine without a slot cap has nothing to cross out. The gateway serving the
panel shows the slot count its start gate enforces (`enforced: true`, from `plugins/throughput/slotgate.py`);
other gateways' counts are advisory estimates and their hover text says so.

Above the grid, **Token cap** is a person's cap for the whole fleet in thousands of tokens per minute (`150`,
`1.5m`): Enter or leaving the field sends `PUT … {"cap_per_min": N}` once, an unchanged or unreadable value sends
nothing, **No cap** sends `null` (the subscription budget alone then caps). The line beside it says what caps
the fleet (`Cap 60k tok/min (yours)` / `(budget)`, `No token cap`, `Cap 0 · holding every call`), the budget
when it differs, the fleet rate, this gateway's open slots (`here 4/6 slots at 3k/slot`) and pacing.

A machine the autoscaler holds while it enrolls (hold reason `worker-scaler: enrolling …`) is labelled
"enrolling", not "draining".

The chip hatches the final throttled pips per machine; busy pips turn red once the pool's
usable slots are taken, even if throttled ones are free.

Without the throughput plugin, with an older one that sends no `slots`, or when that request fails, there is no
cap field, no column value and nothing is crossed out.

Tests (`tests/throttle.test.mjs`): the limit maths, a rendered panel with a token limit, the panel without
throttle data, the cap field's single commit, refusal and No cap, the cap line, the estimate marker, the
"enrolling" label, and the chip summary. **Not tested**: the request to the
throughput API from a live Desktop (the tests pass the payload in), and the X drawing itself (CSS).

## Worker lifecycle timeline

Under the gateway machine grid (above the "N off" line) a one-row timeline shows what the worker autoscaler did
in the last 24 hours: the axis ends now (left is older) with local hour labels every 6 h, and each event is one
tick at its time: yellow = launched, green = ready for scheduling, blue = draining, red = removed, with a legend
under the axis. Hovering a tick shows `worker · what happened · reason · local time`, for example
`worker-3 · draining · consolidating spare capacity (4 cards finishing) · 03:41`; the same text is the tick's
accessible label, so the kind never depends on colour alone.

A worker keeps one lane (of up to 4) for the whole window, so its life reads left to right. Workers are placed in
order of their first event, then name, each in the lane where fewest of its ticks would land within ~5 px of a
tick already there: workers acting at the same moment stack instead of covering each other. Ticks of one lane
that are still closer than that (a worker launched and ready within minutes, or more simultaneous workers than
lanes) are drawn that far apart, later ones moved right (pulled back from the right edge), so every tick keeps
its own hover target; a nudged tick's hover text still carries the true time. The result depends only on the
events, not on their order.

Data: `gateways.events` in the fleet response, `[{at, worker, kind, reason, instance}]` oldest first (`at` in
epoch seconds, `kind` one of `launched`, `ready`, `draining`, `removed`, `instance` a string or null), plus
`gateways.events_since`, the window start in epoch seconds (now − 24 h). The gateway reads them read-only from the
autoscaler's sqlite ledger (`~/.hermes/state/worker-scaler.db`, or `HERMES_WORKER_SCALER_LEDGER`; table
`events(id, at, slot, iid, kind, reason)`): at most the newest 500 of the window, unknown kinds and malformed
rows left out. A host without that file or table, or with the ledger locked or unreadable, answers `events: []`
(the read waits under a second and never creates or writes the file). Only the autoscaler's host has events, so
the panel takes them from whichever connected gateway has any, independent of which one leads the section. No
events in the window, or a gateway older than the field: no timeline at all. It redraws with the panel's normal
refresh; there is no extra request.

## Data and load

`GET /api/plugins/runners/v1/fleet` (plugins/runners/dashboard/plugin_api.py, logic in plugins/runners/fleet.py).
The server builds one result per 5 s per profile, single-flight, so any number of open panels cost one
registry read (core caches it 60 s), indexed reads of each board replica (~30 ms on the hub) and one
inventory projection. A registry older than 3 min marks gateway liveness unknown (Board not answering).

**Push.** The gateway pushes instead (plugins/runners `plugin.runners.fleet`: its own profile's fleet when it changes,
checked every 15 s there, else a heartbeat every 60 s, while some client read `/v1/fleet` in the last 5 min; the
throttle comes in plugins/throughput's per-minute `plugin.throughput.snapshot`). A push is matched to a route by the
gateway's `feed` id (host:pid, on every `/v1/fleet` and `/v1/throttle` answer) and profile; a heartbeat makes the
data current again only when its `hash` equals the fleet we hold. While a route's gateway pushes (the last within
2 min), that route is not requested except for a safety read every 4 min (inside the gateway's 5-minute interest
window, so the pushes continue); the throttle query drops to the same 4 min. When pushes stop for 2 min, the 15 s
polls below resume on their own. A fleet too big to push (`changed: true`) is read on the next poll.

Without pushes the panel polls every 15 s, open or closed (so opening it always shows data at most 15 s old), and
not at all while the window is hidden. One poll
runs at a time; each request times out after 5 s. The React Query cache keeps the last view during refetches,
so an open panel updates in place. A failing gateway is retried after 15 s, 30 s, 60 s … capped at 5 min, and
its last data stays on screen marked "Stale: last update … · <error>". Each section comes from the connected
gateway with the best view of it (ready > stale > unknown).

Each poll sends one request per connection, not one per profile: the gateway section is machine-wide and only
the CI owner profile serves CI (the others answer `ci.state: unavailable`). The lead route is the CI owner, else
`default`, else the first. Every profile of a connection is fetched (a discovery sweep) until the owner is known,
every 5 min after that, and on the poll after the lead fails; while the lead backs off, one healthy profile
keeps the gateway section fresh. The transport lives per plugin ctx, not per mount: the status bar remounts
its contributions whenever the contribution list changes, and a per-mount transport re-swept on every remount.

## Tests

```sh
npm ci --prefix desktop-plugins/runners/tests --ignore-scripts --no-audit --no-fund
node --test desktop-plugins/runners/tests/*.test.mjs
python -m pytest plugins/runners/tests/test_fleet.py plugins/runners/tests/test_api.py
```

- registry → slots, pinned only, slots not set, draining: `fleet.test.mjs` "registry", `test_fleet.py`
  `test_registry_sets_slots_flags_and_drain`
- live leases → busy slots with card titles, click opens card: "live leases", `test_live_leases_fill_slots_across_boards`
- CI runners → machines, offline, warnings, hidden history, and the runner entity id on each slot: "CI runners",
  `test_ci_runners_grouped_into_machines_with_one_slot_each`
- repair popover → create a session, reopen the same session id twice, disabled without an incident:
  `repair.test.mjs`
- unreachable → backoff, stale last data, never red: "unreachable", `test_unreachable_registry_and_unseen_machines_are_unknown_not_failed`,
  `test_stale_registry_keeps_slots_but_not_liveness`
- REST route, section isolation, 5 s server cache: `test_api.py` `test_fleet_route_*`
- load meters reported / absent / stale, CI host probes: "load meters", `test_gateway_load_reported_absent_and_stale`,
  `test_ci_machines_take_load_from_collector_host_probes` (reporter and Board route: core
  `tests/hermes_cli/test_machine_metrics.py`, hermes-hub `worker/test/machines.test.ts`)
- open panel updates in place, one request per poll, no polling while hidden: "open panel updates in place"
- one request per connection, owner lead, sweep after a lead failure and every 5 min: "one request per
  connection", "the CI owner route leads", "when the lead fails", "discovery sweeps"
- a remount keeps the transport (no sweep per mount): "a remounted chip keeps the transport"
- pushes replace the poll (safety read only), polling resumes when they stop, foreign feeds/profiles ignored,
  heartbeat hash, oversize push re-read, chip and throttle updated from pushes, nothing while hidden: `push.test.mjs`;
  server side `plugins/runners/tests/test_fleet_push.py`, `plugins/throughput/tests/test_push.py`

- CI groups: categories + counts + health, collapsed by default, expand/remember/collapse: `groups.test.mjs`,
  `test_fleet.py` `test_ci_machine_categories_for_the_panel_groups`
- worker lifecycle timeline: `fleet.test.mjs` "timeline: …" (four kinds/colours and accessible labels; position
  proportional to time and out-of-window events dropped; hover text; lanes, spacing and determinism; nothing drawn
  without events or the field, legend with them; events taken from the gateway that has them); ledger read
  (window, order, known kinds, limit, missing file/table, malformed rows, locked database, never created or
  modified, failed `mode=ro` open): `test_fleet.py` `test_worker_events_*`, `test_gateway_section_carries_events_and_the_window_start`,
  `test_scaler_ledger_path_env_override_else_home_state`; REST path: `test_api.py`
  `test_fleet_route_gateway_section_carries_worker_events_from_the_scaler_ledger`. **Not tested**: the autoscaler
  writing the ledger (not part of this plugin), a ledger in WAL mode under a live writer, and the tick colours as
  drawn in the Desktop's light and dark themes (CSS).
- gateway rows are single grid lines under one column header (bare numbers, units in the header; flags and load age as hover text on an (i) marker only), no Investigate control: "gateway rows: one grid line", "waiting: header counts", "load meters"

Not covered: native Desktop rendering (checked by hand after hermes-sync).
