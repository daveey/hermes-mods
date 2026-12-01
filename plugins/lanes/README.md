# lanes

Hub-computed view model and push stream for `desktop-plugins/lanes`. Core's
`hermes kanban lanes` remains the authority for classification, shares and policy;
this plugin adds presentation projections, not scheduling behaviour.

| Route | Contract |
|---|---|
| `GET /api/plugins/lanes/v1/lanes?hours=1\|6\|24\|168&window=1h\|6h\|24h\|7d&expanded=false` | Full strip view: per-lane running, not_ready, blocked_on_you, open, ready, held, done, share, target, actual, drift; `totals`, scope and planner notes |
| `GET /api/plugins/lanes/v1/lanes/flow?window=1h\|6h\|24h\|7d` | Same view model, expanded. Also preserves top-level `cards`, `window` and per-lane limits/usage for older Desktop renderers |
| `WS /api/plugins/lanes/v1/lanes/stream?hours=6&window=6h&expanded=false` | Initial `{version, view, params}`, then changed views only. Client may send `{hours, window, expanded}` (any subset) without reconnecting |
| `PUT /api/plugins/lanes/v1/lanes/<lane>` | `{share, paused, admit_per_day, max_workers, cards_per_day, usd_per_day}`, any subset; last three accept null to clear on supporting core |
| `GET /api/plugins/lanes/v1/lanes/steering` | Cheap policy-only `{configured, steering}`; true when a local lane is gated. No board/replica/projection reads; usable while full views warm. Older backends fall back to full-view discovery. |
| `GET /api/plugins/lanes/v1/held?lane=x` | Cards at the lane gate |
| `POST /api/plugins/lanes/v1/held/<card>/admit` | Release one: `{reason: "..."}` |

## Aurora adapter

When core enables Aurora, reads and steering use its adapter instead of legacy
SQLite. PUT supports only integer `share` (0–100), boolean `paused`, and
nonnegative integer/null `admit_per_day`; unsupported limits/invalid values
return 422 before writing. Every PUT verifies a fresh lane readback (409 on
mismatch). Aurora panel admission fails closed with HTTP 409 and
`aurora_admission_unavailable` / `admitted: false`, without any CP operation.
CP's available `approve` is a broad human root override, not equivalent to
legacy `budget=False`: it can revoke a run claimed after a client-side check,
and does not bypass lane pause. Re-enable panel admission only when an atomic
conditional/narrow server API exists; another GET cannot fence that race.
Legacy panel admission remains unchanged.

Until core exposes a revision feed, Aurora streaming is a bounded polling
stopgap, not change-driven: a monotonic 30-second cursor and a single-flight
process cache share each exact `(hours, window, expanded)` full view across REST
and viewers. At most one successful fetch per key per bucket (three adapter
list calls, excluding adapter pagination) is made, independent of viewer count;
failed fetches may retry. Different keys and backend processes remain separate.
Local writes invalidate immediately; external updates can lag up to 30 seconds.
The cache holds at most 32 keys and returns copies. No idle background warmer
runs in Aurora mode. Tests disable enrollment during collection and each test,
and Aurora routing tests install only an in-memory fake adapter.

## Occupancy and spend projection

Every lane row now carries `ticks: {window, bucket_s, cap, cells}` and
`spend: {hour, day, week}` in both REST and stream views, collapsed or expanded.
The requested window determines 48 occupancy cells; the normal 24h view has
30-minute cells. Each cell preserves `{t, state, running, cap, rejected}`. Core
samples are dispatcher observations, not rerun admission checks. Historical run
occupancy has unknown rejection (`rejected: null`, `rejection_unknown: true`);
missing telemetry never becomes zero activity. Fleet cells carry equal-height
`components` per named board: each observed source keeps its real state and
only missing-source bands hatch, with the reason in the tooltip. The whole
series is unavailable only if every source lacks a series. Independent board
bucket peaks are not simultaneous fleet occupancy, so aggregate running and
rejected stay unknown and no exact aggregate cap forecast is made.
The slider range is active, nonheld **shared-pool** slots from the fresh registry;
pinned-only and unknown-capacity hosts are excluded. Unavailable registry
capacity disables the slider.
An existing cap above that range stays intact; the final stop still writes null.
Caps are included in collapsed views so a compact control cannot mistake an
omitted limit for unlimited.

Spend uses exactly the same worker-result receipt source and per-task/run MAX
aggregation as core `kanban_lanes.usage` / `lanes flow`, separately applying the
60-minute, 24-hour and 7-day cutoffs before deduplication. The top-level `spend`
is the all-lanes total. Independent boards add accounting; an unavailable board
invalidates totals instead of displaying a partial number as the whole fleet.
A flow-only failure may retain independently acquired summary metrics. These
values are reported usage estimates, not billing invoices.

Tests: `test_metrics.py` covers receipt cutoffs, repeats, unknown multi-board
observations and both presentation variants. `test_metrics_core.py` runs real
`dispatch_once` fixtures for empty/partial/full/rejecting through the production
hub view and compares all three spend windows to real core `usage()`.

## Governor/sidebar projection

The view adds `governors` from persisted `kanban_governors.snapshot` receipts
across every active board on this gateway. `scope[]` identifies source, gateway,
board, age and availability. Exclusive dispatcher-first-stop counts conserve the
snapshot idle total; overlaps and capped card-ID samples never inflate counts.
`llm_pool` is one subscription-pool row, with provider breakdown only in details.
Governors are folded into LANES, not a separate section. Presentation-only
`GROUPS` maps lane dials to lane hold chips, fleet dials and firing safety stops
to fleet lines, and fault/card-budget charges to red decision chips. The heading's
`held_total` includes lane and fleet dials only, never dependency/schedule waits
or fault/budget charges. Lane rows carry `holds`, `fleet_stop` and `waits`
(parents, scheduled, deploy/CI, triage); waits stay in tooltips and expanded
details so the compact row remains two lines. `stale_sources` names each source
once and only affected lanes become unknown. Safety stops disappear when cleared.
The expanded controls expose admit/day and mark a dial that is holding cards.
Missing/stale core sources remain unknown. The optional
`state/governors/mac-mini.json` adapter is a device-only lane footnote, not fleet
accounting; it expires after three reported cadences.

`GET /api/plugins/lanes/v1/governors` exposes the same governor projection.
Independent governor sidecars use the CLI reader without opening SQLite;
flow reads use read-only snapshots, without DB initialization,
and share one PR-observation scope so one board cannot evict another's results.
Source notifications include board metadata, DBs and governor files; clock expiry
invalidates freshness without polling admission checks. All numbers remain
server-rendered. The Desktop sidebar supports persisted collapse, lane details,
existing lane-control PUTs, unknown state and last-known offline values. Older
SDKs without sidebar sections retain the original strip.

Integration tests create real temporary boards and run the core dispatcher,
then feed actual producer output through `view.py` into the React/jsdom sidebar.
Install `desktop-plugins/lanes/tests/package.json` to exercise those DOM checks.
Above-Pinned placement and exact multi-board held-card navigation require the
companion additive Desktop SDK seams; an unhandled browser event is not a filter.

## Shared human-attention coverage

With the companion core API, `needs_you(card)` classifies both lane cards and
session-panel attention. Historical block kinds alone are not current asks.
The lane snapshot carries `attention.rows` from the same card evidence as
`status.you`, including active chat subscriptions. Each attention key and target
carries the source board before aggregation, so secondary-board asks match exact
`board/id` references. The Desktop's **Asks outside chats** section shows red,
read-only card links for headless asks and for cards whose linked chat is not
represented by a visible red `needs_you` card entry on its exact gateway/profile.
Muted chats remain muted, but their uncovered asks stay red here. Offline cached
rows cannot suppress asks: their stored canonical payload is not live red paint.
Coverage reads core's committed `useRenderedSidebarSessions` presentation, not
`useSidebarSessions`'s recent-page candidates. That includes project-tree rows
outside the recent page and excludes collapsed Background owners, collapsed
projects and filtered rows. A qualifying envelope must also actually paint red;
local/offline stripe overrides do not count. The pre-plugin candidate hook keeps
its existing semantics for lane filtering, avoiding a coverage/filter feedback
loop. Older SDKs without committed row evidence keep every ask in explicit
fallback (`Chat visibility unavailable`), never silently infer visibility.
Each fallback names why it remains outside visible chat coverage. This last
coverage partition is necessarily client-local (sidebar filters are local); it
does not reclassify or change the server total. It never creates decision
requests, restores retired consent controls, or grants permission to execute.

The sidebar and strip hold one refcounted subscription, so the section works
without a mounted strip and does not add an independent poller. Blue pill
numerals show **total running**; `+N over` is a separate borrowing annotation,
not a subtraction from the blue count. Companion-core or membership failures
leave attention unavailable rather than fabricating card coverage.

## REST stale-while-revalidate

GET keeps the newest completed view for each exact `(hours, window, expanded)`
key (at most 32 legal keys). Revision changes and ten-second expiry start one
background refresh per key, without making readers wait behind it. Responses
include `stale_seconds`, the nonnegative age since that snapshot completed;
refresh failures retain the previous view and permit a later retry. A parameter
combination with no completed view waits for its own initial computation; it
never borrows another window or presentation variant. This is a delivery cache,
not fresh admission evidence, and does not change the Desktop request timeout.

The mount lifecycle refreshes only the default `(6, 6h, false)` REST key every
60 seconds after completion, even when no clients request it. This avoids a cold
first GET after five minutes of inactivity. It shares exact-key single-flight
serialization with request-driven refreshes; other parameter keys remain lazy.
The existing 120-second validity ceiling is unchanged: stalled or failing refreshes
still produce `warming` after expiry, never an arbitrarily old lane payload.
Shutdown stops future refreshes and retains the lifecycle handle until any active
computation actually drains. Tests: `test_rest_idle_warm.py` exercises idle delivery
through the REST router, blocked refresh expiry/close, retries and default-key bounds.

## Reversible load mitigation

`HERMES_LANES_CHANGE_ONLY` defaults on: native file notifications admit source
reads, semantic board revisions (not WAL stamps or heartbeat events) admit
projection, and starts remain at least three seconds apart with a trailing run.
Set it to `0` to restore timer cursor reads and the one-second projection floor.
`HERMES_LANES_IDENTITY_STAT_CACHE` defaults on: unchanged dev/inode/size/mtime/ctime
reuse a content digest, while changed/missing/racing files still fail identity.
Set it to `0` to rehash every checked file on each identity check.

## Render-only rule

**All counts and grouping live on the hub.** `lane_view(hours, window, expanded)`
returns the strip totals and, when expanded, `floor: {columns, names, cells}` and
`flow.graphs: {project, source}`. Every Floor cell carries `lane`, `step`, `count`,
`piling`, `summary`, and `cards`. Graphs carry `sources`, `lanes`, `sinks`, `edges`
and `total`; sink nodes include dam hints. The server asserts conservation of
open cards through Floor cells and each Flow node/edge layer. Done is a separate
window-throughput count, not an open-card layer.

Desktop renders these numbers even when card lists disagree. It may calculate
pixel geometry, percentages for presentation, and edit PUT payloads; it never
recounts cards, recomputes drift/targets, groups sources, or infers dams. Target
and drift reflect the saved policy until Apply has reached the hub. During a cap
slider drag, Desktop may recolour the hub's per-cell running peaks against the
draft cap and count affected/unknown periods as pure presentation; it never
invents historical rejections or live card counts. Previews are not duplicated
per cap on the wire. Missing lane limits show an unknown, disabled slider, not
unlimited; only an explicit `max_workers: null` means no cap.

## Push and compatibility

The stream uses core's canonical WebSocket authorization (ticket/token/internal
identity), failing closed with 1008. Native notifications admit source reads; idle
0.25-second stream wakes do not query boards. Semantic activity revisions exclude
heartbeat and claim clocks, so WAL write stamps alone never request projection.
Older/non-Linux cores use filesystem metadata admission instead. Changes during
or just after a projection keep one trailing run after a minimum 3-second
start-to-start gap; new events do not reset that deadline. Counts
are computed on the hub by core, using request-local evidence shared by the strip and
expanded flow; no cross-request card history memo is retained. Legacy read caches are
invalidated once per revision, and a frame is sent only when the view/parameter hash
differs. `&debug=true` adds a `timing` object to view frames (wall-clock epoch seconds:
`project_start`, `project_end`, `sent`; change-triggered frames additionally carry
`cursor_poll`, `detected`, `released`). Timing is outside the view hash and absent
otherwise. Debug frames also include `load: {pid, stream_viewers}`: accepted
lanes stream connections in that backend process, including non-debug viewers.
This is a point-in-time connection census, not a count of projection builds;
HTTP request traffic is recorded separately by the request tracer.
An unchanged board produces
only `{type: "heartbeat", version}` every 30 seconds. Time-window/age values are
snapshots at board/config changes, not a separate clock-driven feed.

Desktop performs one GET on mount and one on reconnect, then uses pushed views.
Expanded/window changes use stream messages. There are no interval GETs on a live
stream. If sockets are unavailable (including OAuth/browser-hosted Desktop), a
60-second GET fallback displays **not live** (it reads nothing while the window is hidden;
test: `push.test.mjs` "fallback poll reads nothing while the window is hidden"). A 45-second heartbeat timeout marks
a stalled connection unavailable. Apply and Reset retain their PUT/draft semantics;
a successful live write is reflected by the next hub push.

The plugin discovers the steering gateway (gated lanes/planner notes), then pins
reads, writes and the stream to that connection, independent of the active chat.
The current SDK `ctx.socket` has no connection/send/status API: unscoped older
hosts use it; native connection-pinned hosts use the same `getPluginWsUrl` ticket
bridge as core, with bounded lookups and reconnect backoff. OAuth stays on REST.
The render-only push interface needs no Desktop restart. Fast expanded projection
requires core's additive `snapshot(..., reader=...)` seam; older cores remain
compatible but use the previous synchronous PR reads until upgraded naturally.

A core exposing `Evidence(conn)` also shares one request-local ordered history
between PR-context invalidation and flow classification. Each payload is decoded
once, and dependency parent reads are reused within that view; no classified card
cache survives into the next request. Older cores retain the existing projection
path until upgraded naturally.

On core with `kanban_lanes_sources.read_view`, strip and expanded panel share one
short, read-only pair of local/fleet snapshots and one whole-card source choice.
Primary-mode local rows (including picked-up copies) win until pending edits are
answered; otherwise strictly newer fleet revisions win, with ties local.
Tombstones on either source suppress deleted cards; missing parents stay missing
rather than trusting an older remote-parent mirror. Each card keeps its chosen
source's complete history and child-owned edges, including empty unlink sets.
PR context revisions include the chosen database identity, never bare cross-file
event IDs. Run/cost/done/admission usage stays on the canonical fleet connection,
so copies cannot double-count it. Held-card provenance is local to its source;
daily-cap usage remains canonical. Shadow/off modes keep the prior behavior.

GET viewers share the existing bounded view cache keyed by invalidation generation
and parent PR-observation cursor. Streams share in-flight projection RPCs by parameters
and requested revision, not retained views. No per-card classifier evidence is retained.
A changed cursor or successful write invalidates the next view; work already started may
finish with its original revision, while the first detected follow-up stays pending.
Tests exercise three real sockets with 40,000 history events and an unchanged stale
replica, plus separate cache-race and write-invalidation controls. Real deployment
latency still needs a live proof.

### Dedicated projection process

After authorization and parameter validation, the first stream viewer starts one
on-demand managed-runtime child using private stdin/stdout pipes. The parent still
owns board/config/planner/PR change detection, leading-edge scheduling, the 1 s
burst gap and socket versions/hashes. It polls the child's lightweight observation
cursor too; the child has no source watcher or autonomous projection loop. REST
refreshes and the default warmer submit to that same supervisor, sharing its
single-flight jobs and revision fence instead of computing in the backend.

Both paths call the same borrowed-evidence projection. Each child job freshly opens
tracked `mode=ro` local/fleet handles, registers the existing sync mode without
installing schema, checks it against the parent's mode, and rolls back/closes before
publishing. This preserves primary-board local overlays, including archive before
replica convergence, and reopens rebuilt source files between jobs. Evidence/history
is request-local. SQL has a 250 ms busy timeout and 2 s progress budget.

RPC commands carry a fixed-size cursor digest, never PR URL lists. JSON framing,
size limits (16 KiB commands, 8 MiB replies), session/request/revision/parameter checks,
and captured plugin/core code hashes fence malformed or mixed-deployment replies.
After code identity movement, the supervisor recaptures current disk hashes and
retires the old child. The new child must report the parent's loaded wire protocol
VERSION and match the captured identity, including before/after every job. A wire
version change remains unavailable until natural backend rotation; it never falls
back into mixed-generation parent computation. One projection runs globally,
with at most one pending revision per hours/window pair (16 pairs) and 128 viewers.
Collapsed and expanded viewers share that source job: the hub runs the existing pure
presentation projection twice on its one snapshot/raw result and fans out the exact
requested variant. Opposite variants no longer each consume a global burst gap.
One completed successful result may satisfy a same-revision late joiner within the
existing gap, after another code-identity check on the supervisor thread. This never
extends the gap deadline; it is discarded on expiry or replacement, and fallback
results are never retained. Generation AND cursor digest must match; no mutable
SQLite evidence/history survives the job.

Startup/job failure bounds are 5/10 s, not latency promises. Initial manifest
transfer and the ready reply share the same five-second startup deadline: a cold
child can import before draining a config larger than the pipe buffer. Subsequent
command writes retain their one-second bound. A stalled startup is terminated and
reaped, without retaining or logging child stderr. Enabled child failures
stay unavailable (REST retains its bounded stale/warming behavior), never moving
projection back into the backend. Only old cores without projector support use the
bounded in-process compatibility slot, held through actual completion with no
executor queue. Retry backoff is 1/2/4/8/16/30 s;
backoff does not reuse stale successful frames. Socket receive/heartbeat tasks remain
independent of compute; writes have a 3 s timeout and a latest-only pending frame.
An idle child stops 90 s after both its last viewer left and its last job ended
(`IDLE_CLOSE_S`, longer than the 60 s REST warm), so a viewerless warm keeps one
child and its PR observer can finish a fill; EOF exits even during hung work.
No service/unit or forced restart is added.

Debug frames add `projector: {mode, projector_pid, source_current}`. Mode is
`projector` or `fallback` (PID null for fallback); `source_current=false` means a
source change was detected during that revision's computation and a follow-up is
pending. `timing.project_start/end` come from the actual compute process. Neither
these diagnostics nor load/timing fields affect the view digest. The real subprocess
fixtures test sync-primary overlay without mocking `board_mode`, byte-identical
projection, source rebuild, identity/session fences, no-spawn auth, EOF during a
hung projection, independent heartbeats, live code replacement, protocol-version
refusal and child-only REST/warming. Fixture children use the test interpreter's
already-prepared runtime, not dependency installation in a new temporary home;
the production managed-runtime launcher is unchanged. Private captured
board backups are tested separately and never checked into this repository.

PR network observation runs in a bounded background worker per process,
not the stream or GET request. A report consumes an immutable published reader.
Independent gateway, mounted API and projector processes also share successful
observations under `$HERMES_HOME/cache/lanes-pr-observations-v1`. A private stable
file lock serializes fills across those processes; atomic data replacement and
bounded lock waiting preserve crash recovery without blocking request threads.
This cache is home-scoped, capped at 1024 URL/context entries and 4 MiB; a reusable
staging file bounds crash leftovers to one file. It stores hashed URL/context
keys and display flags, not board payloads. Separate homes never share it.
Entries expire 600 seconds after the original network read **start** for OPEN PRs
and 3600 seconds for
MERGED/CLOSED PRs (CLOSED recognition requires the additive core Reader state seam).
Expiry/publication wakes the stream's normal hash-deduplicated path; all-failed
batches retain exponential retry backoff. Failed reads are not cached as observations.
A shared hit retains the original age rather than renewing the local TTL. Exact
board context changes cannot consume an old-context shared entry. Lock timeout or
unsafe/unwritable storage uses the existing observer backoff, never an unshared
network fallback; safe malformed content is replaced under the fill lock.
A best-effort diagnostic ring at `$HERMES_HOME/logs/lanes-pr-observations.json`
retains at most 256 records (256 KiB). It records process/cache identities, hashed
URL/context identities, cold/retry/expiry fills, invalidations and outcomes. It
contains no raw URLs or board payloads, skips filesystem errors/contention and
runs outside the observation lock. This diagnoses cross-process duplication and
context churn without adding a watcher or changing refresh/error policy.
Each URL binds to its cards' explicit PR/head evidence, contract and selected source;
local card status changes, comments, dispatch skips/holds, wake bookkeeping and plain
heartbeat/watch ticks do not evict it. Local status is recomputed and rendered on the
next projection without a provider refill (including running → scheduled).
A changed PR/head event on an owning card invalidates its old observation immediately on
projection. Results completing after invalidation cannot resurrect old approval.
Missing/expired/failed observations stay unknown under the existing classifier.
External GitHub changes not yet reported to the board are bounded by that TTL;
these display observations never authorize shipping. Core's fresh head confirmation
and all ship/review gates remain unchanged. No share/planner policy changes.

Floor/Flow, lane/card navigation, window/tab persistence, per-lane valves, explicit
null clearing, multi-parent dependency hints and the compact collapsed strip are
preserved. Unsupported cores return a reason; failed expanded reads retain strip
counts and an unavailable-flow explanation. Cost remains estimated reported usage.

Enable `lanes` on the gateway holding the board. Tests:

```sh
scripts/test-all -k plugins/lanes
node --test desktop-plugins/lanes/tests/*.test.mjs
```

The Desktop regression fixtures execute the actual Python producer before
rendering; a separate deliberately inconsistent fixture proves numbers are not
recounted on the client.
