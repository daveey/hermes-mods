# Latency Ledger backend

Seventeen metric definitions for Using Hermes, Cards & workers and Ship. The
Desktop panel is separate. `span(metric, **identifier_attrs)` uses monotonic
elapsed time and appends a private bounded JSONL journal. No bodies, tool
arguments, queries or credentials are accepted in client spans.

## PostgreSQL / Aurora opt-in and outages

Storage stays in `cache/latency/series.sqlite` unless explicitly opted in via
`HERMES_LATENCY_DATABASE_URL` or `HERMES_AURORA_DATABASE_URL` (environment first,
then `$HERMES_HOME/aurora-cp.env`), or `HERMES_AURORA_PRIMARY=1` (local default
`postgresql://127.0.0.1:5432/hermes_local`). Bare `DATABASE_URL` and
`HERMES_CP_DATABASE_URL` never redirect latency writes. Install psycopg v3 for
PostgreSQL. Invalid explicit URLs fail closed, not back to SQLite.

Unavailable PostgreSQL never falls back to stale SQLite. The collector retries
every 60 seconds; store initialization failures have a 60-second cooldown and
single-flight admission. Connections use a two-second timeout in `open_store`;
SQL statements and lock waits have two-second limits for online operations.
The explicit offline `migrate_to_pg.py` import keeps the two-second lock wait
but uses a transaction-local five-minute statement budget for bulk COPY/INSERT;
commit or rollback restores the online limit. Imports remain atomic and
idempotent, and an expired bulk budget rolls back the whole import.
HTTP reads/writes return a
sanitized 503 with `Retry-After: 60` when storage is unavailable; the router can
start and `/ping` remains available without PostgreSQL. Existing report caches
may remain visible for their ordinary 15-second TTL, not as a SQLite fallback.
Aurora-primary replaces state/board collection but retains receipt-joined local
decision instrumentation; missing receipt sources cannot invent decisions.

On upgrade, old ingest-only samples have hourly aggregates, not reconstructible
minute timestamps. Short windows may have partial minute data during warm-up
(up to about one hour for the supported windows; minute retention is two hours).
SQLite and PostgreSQL expose `minute_coverage: {since, complete}` in short-window
views and the API labels incomplete metrics `Partial minute coverage after upgrade`.
Long-window hourly history is unaffected. Migrating both histogram tables preserves
available minute data; no fake minute distribution is synthesized.

## Setup

Install/link and enable `latency` with the normal Hermes plugin commands. The
long-lived serve/gateway/dashboard process starts a minute sampler; a root-local
flock permits only one collector. The dashboard router has a lifespan that starts
and stops its sampler. API requests never perform source collection. Shutdown
signals the owned thread; an ongoing source operation finishes before releasing
its cross-process lock. No model calls or paid API calls are made.

Repository names and deployment checkout paths are **local configuration**, not
public defaults. Create `$HERMES_HOME/latency/sources.json`, for example:

```json
{
  "gateway": "gateway",
  "profile": "default",
  "boards": [{"path": "/path/to/kanban.db", "gateway": "gateway", "profile": "default", "board": "work"}],
  "github": {
    "core": {"repo": "example/agent", "checkout": "/path/to/agent", "deploy_kind": "core"},
    "mods": {"repo": "example/mods", "checkout": "/path/to/mods", "deploy_kind": "mods"},
    "client": {"repo": "example/client"}
  }
}
```

Absent `boards` means this home's `kanban.db` only (not fixture boards or every
profile). Symlink aliases are deduplicated. GitHub needs the host's normal guarded
`gh api` authentication. API errors retain the cursor; no tokens are persisted.
Sources are read-only Python SQLite URI connections (`mode=ro`, `query_only`).
If the host SQLite build cannot open a WAL source read-only, collection reports
an error rather than silently changing the mandated read mode.

Slow samples in both series and Ledger responses carry a server-built `link`
only when their owner is known. Sessions use `{kind: "session", id, gateway,
profile}`; cards use `{kind: "card", id, gateway, profile, board}`. Desktop must
resolve `gateway` through its connection registry, never the active connection.
Span attributes may include safe `profile` and `board` identifiers (OTLP:
`hermes.profile` and `hermes.board`); paths, URLs and arbitrary text remain rejected.
The state collector preserves the explicitly configured gateway/profile. Board
entries accept legacy path strings or objects as above; only this home's own
`kanban.db` may inherit gateway/profile. External boards require explicit owners,
and board names are never inferred from filenames. Old samples with missing owner
identifiers remain readable but intentionally have no navigation link.
GitHub samples use the metric's `github.core`, `github.mods` or `github.client`
source alias and the corresponding configured repository to construct
`{kind: "pr", url}` or `{kind: "run", url}` links; no repository is hardcoded.

The shipped workflow selectors and initial targets are in `metrics.yaml`. Local
definitions/overrides live in `latency/metrics.local.yaml` under a `metrics:` list.
Local definitions win by ID. Changing a source's definition fingerprint starts a
30-day backfill next cycle without duplicating already-ingested observations.
An added board definition can use `source: kanban`, `start: decision_requested`,
`end: unblocked`, `kind: derived`, `unit: ms` and the normal registry fields.
Request journals support `source: request-stages`, stage names in `start`/`end`
and an optional exact sanitized `path`; spans use `kind: span`.
Only defined request-stage metrics scan the request journals: the 17 shipped rows
are transcript/tool, board and ship proxies, not endpoint request times.

## Add from chat

`latency_watch(describe="decision_requested -> unblocked")` proposes an inert
`::latency-watch` transcript card. A complete definition is also accepted.
The Desktop card lists start, end, p90 target and history; **Change target** edits
the proposed millisecond target. **Add** sends `POST /v1/watch` with
`{definition: {...}}` to the same explicitly routed hub/default profile as Ledger.
It never writes a local chat machine's registry by accident. Standard dashboard
authentication applies; malformed/oversized requests are 400, uncertain Add is
503 with a retry instruction. Rendering/streaming a proposal makes no request.

The endpoint validates a bounded definition, locks the local registry and
atomically adds it to `$HERMES_HOME/latency/metrics.local.yaml`. The file remains
YAML 1.2 (JSON representation); existing values are preserved, comments are not.
Repeated Add is a no-op; a changed definition/target under an existing id and
any attempt to replace a shipped metric are refused. Remove a watch with a
reviewed local registry edit if no longer needed. No historical cache is deleted.

New derived definitions change the existing source fingerprint, so the next
minute cycle backfills 30 days from real sources. The chat parser recognizes
three board pairs; complete definitions also support state turns/tool results.
Unknown projections must use `kind: span, source: spans`; arbitrary shell,
SQL, request bodies and extra definition fields are not accepted.

Span Add files one idempotent instrumentation card using the supported core
creation/publication API and stores its qualified reference on the definition.
The source config can set `instrumentation_board` and `instrumentation_assignee`
(default current board and the existing `default` profile); an unknown profile
or board refuses Add. Creation readback precedes registry publication. A crash
between card creation and file replacement adopts the same card on exact retry,
not a new card. Failed creation leaves the definition unadded. Its body contains
the metric and exact events; normal review/CI/landing remain required.

Until real samples arrive, the panel shows `collecting from today`, then the
Add date in the panel's America/Los_Angeles timezone. It never invents zeroes or
history. Data outside the selected range is not called uninstrumented. The
proposal result and expanded panel row link the instrumentation card. Because
these references are created on Ledger's hub, the button resolves that same
configured hub transport, not the currently focused chat connection.

## Gateway execution endpoint (`GET /v1/gateway`)

`GET /v1/gateway` returns a read-only, 10-second cached snapshot built off the
event loop from `$HERMES_HOME/run/loop-accounting/*.json` and a bounded tail
(at most 2 MiB) of the active gateway's `$HERMES_HOME/logs/request-stages-*.jsonl`.
It merges `execution_timings` histograms across active `gateway` and `serve`
processes when available (`http`, `rpc`, `turn_stages`, `api_server`, `control`,
and `slow_spans`), enriches HTTP routes with internal `request-stages` worker,
queue-wait, and `read_phase` breakdowns plus `http.routes` payload volume, and
exposes top background loops, unaccounted thread-family CPU, Python GC pauses,
and slow event-loop callbacks. Dynamic path IDs and query strings are normalized
out; SQLite is never opened on this route.

## Sources and limitations

* Interactive turn/tool history is Desktop-source only. Earliest message UID
  deduplication and any-user-row boundaries match the research method. Final
  output requires nonempty text and `stop`/`end_turn`; interrupted turns are
  censored, not zero. Changed sessions are revisited for late results.
* Board queue = first created event to first claimed event, including ineligible
  time. Completion = first created event to last completed event, in event-ID
  order. Task-row timestamps are not substitutes; missing event pairs stay absent.
  Neither is useful-work CPU.
  Decision pairs match the latest request preceding an unblock, once per episode.
* Actions runs are sliced daily and saturated slices subdivided until below the
  1000-result cap. Only completed success/failure runs count. Duration = updated
  minus run-start (falling back to creation); chart day = that start. Reruns revise
  one logical run ID, not another observation. Incomplete runs are retried by ID.
  One older creation-day is rescanned each cycle to discover reruns of completed
  runs (a complete 30-day sweep takes at most 30 successful remote cycles).
  GitHub runs/PRs refresh every
  ten minutes; transient 5xx failures retry with bounded exponential backoff.
  Failed scans also wait ten minutes; deleted pending runs (HTTP 404) are retired,
  while other failures retain the cursor. Lock contenders retry every minute so
  a slow prior reload generation cannot leave collection permanently stopped.
* PRs are paginated in merged/updated order, including all merged PRs in the
  backfill window. PR history day = merge day. Core activation requires an exact,
  unambiguous first-parent commit prefix from successful activation log markers;
  mods deployment uses checkout HEAD reflog ancestry. A disk checkout receipt
  is not proof every running process reloaded. Missing joins stay absent.
  Legacy core markers have no UTC offset: local parsing is ambiguous during the
  DST fall-back hour (up to one hour); source logs cannot recover that missing bit.
* Default ranges contain whole hourly buckets intersecting the interval. Daily
  bins use America/Los_Angeles, including DST, to match the research. Boundary
  hours/days are partial-window comparisons, not exact arbitrary-second queries.
* Log histogram upper-edge quantiles have at most 0.5% bucket approximation error
  before reference rounding. Histograms and dedup IDs retain 90 days; only the
  20 slowest raw samples per metric/UTC day are exposed. Mutable board/CI
  observations also retain minimal contribution records for 90 days so revisions
  can retract old buckets and recover the correct slowest twenty. Slowest results
  carry `attrs.session/card/pr/run` for native navigation; PR/run repository is
  identified by the metric's configured source alias.
* Source cursors and histograms commit transactionally. No full message text,
  PR title/body or raw tool payload is stored. Journals rotate globally across
  three 4 MiB files and expire after seven days. Best-effort local telemetry
  failures cannot mask the timed operation's exception.
* The event-semantics-v2 migration uses fresh source cursors for a real 30-day
  backfill. On the first successful projection, a single transaction clears only
  legacy board/CI metric aggregates, writes corrected contributions and its
  marker/cursor. Existing spans, state/tool, PR/deployment history and their
  identities remain untouched. No research/probe data is imported. Migration
  discards older affected aggregates whose raw contributions were not retained;
  corrected observations then accumulate up to the normal 90-day retention.
  All collection, including manual cycles, must hold `collector.lock`.
  Reconciliation verifies the complete per-metric histogram against retained
  contributions and repairs mismatches transactionally, including old-only
  hours and unchanged replay. This is linear in retained contributions and only
  rewrites histogram rows on a mismatch. Pruning keeps a partial boundary
  histogram hour while contributions expire at exact timestamps, so a boundary
  mismatch can legitimately trigger a full repair each cycle (linear scan and
  rewrite, not a constant-time incremental path). A pre-migration process can temporarily
  append stale values after winning the lock; the next corrected source cycle
  removes them, even when the legacy attempt has no corrected counterpart.
  Reload all collector processes normally before reporting rollout complete.
  Recent events on cards created 30–90 days ago can revise their retained
  last-completed duration; a mere archive/comment does not remove the sample.
* Optional request-stage joins keep at most 10,000 recent request IDs for one
  hour; excess in-flight requests can be lost. Retired definition cursors remain
  in this small local metadata table. Neither limit changes the shipped 17 rows,
  which do not use request-stage joins.

## Accepted decision → committed unblock spans

Local `kind: span, source: spans` watches with `start: decision.submit` and
`end: unblocked` use the durable canonical decision operation's `recordedAt`
(accepted submission, not the earlier UI click). The minute collector joins its
operation/request/session identity through the server-owned `kanban_projections`
binding to an **unblocked** event's `operationId` (or `decision_projection.operationId`), on the
same gateway and exact board/card. Partial answers, archive/release receipts,
unrelated unblocks and remote operations without local canonical evidence do
not produce samples. Missing joins are retried on later cycles for 30 days.

The first collector activation establishes a durable per-watch/per-board floor;
no decisions predating it are imported as instrumentation history. Replay is
idempotent across restarts. Board event timestamps have whole-second precision:
both endpoints are quantized to seconds and spans carry
`phase: seconds_resolution` (duration uncertainty less than one second;
same-second operations are zero). This is not subsecond UI latency. The existing
identifier-only span validator creates stable OTLP context; only safe card,
session, board, profile and phase identifiers enter the aggregate/slow samples.
Source JSON is projected to identifier/timestamp leaves in read-only SQLite;
prompts, answers, frozen requests and credentials are not copied. HTTP admission
limits are unchanged; internal durable-source replay may be older than one hour.
External board entries require an explicit board name, and only this home's
canonical action store is read. Definitions remain local, not shipped defaults.

`tests/test_decisions.py` exercises the real sampler, SQLite sources, series and
Ledger HTTP view, OTLP replay, restart deduplication, privacy and negative joins.
Live deployment is verified separately; fixture observations are never imported
into a production Ledger.

## API v1

The standard dashboard authentication applies to both routes.

`GET /api/plugins/latency/v1/series?range=24h|7d|30d|90d[&metric=<id>]`
returns `{api:1,range,at,timezone,bucket_seconds,quantile_relative_error,metrics,
collection}`. Each metric carries its registry fields plus `measured_since`,
`n,p50,p90,p99`, `series:[{day,n,p50,p90,p99}]`, `hours:[{hour,...}]`, and
`slowest:[{id,metric,start,dur_ms,host,gateway,attrs}]` and
`components:[{name,n,p50,p90,total_ms,share}]`. Components are stored as
`<metric>~<part>` histograms: `turn_final` emits `model`, `tools` (zero when no
tool ran) and `tool:<name>` per turn. Gaps between consecutive messages ending in
an assistant message count as model time, gaps ending in a tool result as that
tool's time, so model + tools equals the turn exactly; `share` is the part's
summed time over all turn time. All numeric durations and
targets are **milliseconds**. Empty percentiles are **null**, never zero.
The service caches reads for 15 seconds, single-flight; POST invalidates the cache.
`collection` reports the last collection time/counts/error classes, not raw errors.

`POST /api/plugins/latency/v1/spans` accepts `{spans:[...]}` (1–200 events,
256 KiB max). Event shape:

```json
{"id":"optional-stable-event-id","metric":"ui.session_switch","start":1795300000.12,"dur_ms":842,"host":"desktop","gateway":"gateway","attrs":{"session":"session-id","phase":"transcript_painted"}}
```

Only registered span metrics and safe identifier attrs (`session/card/pr/run/phase`)
are allowed. Unknown fields, malformed batches and events older than one hour
return 400 before journal writes. Missing IDs use a canonical-content digest;
retries are idempotent. The journal is durable before the response; if aggregation
fails, the minute collector can replay it. The Desktop sender owns offline
buffering/drop after one hour. This backend does not manufacture historical UI
samples: session-switch and new-session-ready stay null until instrumented.

## Grafana-ready transport

All existing legacy span clients remain supported. `POST /v1/spans` also accepts
OpenTelemetry spans under the same `{spans:[...]}` envelope:

```json
{"trace_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","span_id":"bbbbbbbbbbbbbbbb","name":"ui.session_switch","start_time_unix_nano":"1795300000120000000","end_time_unix_nano":"1795300000962000000","attributes":{"host.name":"desktop","service.name":"hermes-desktop","hermes.session_id":"session-id"}}
```

Timestamps are decimal strings (uint64 nanoseconds, no floating-point ID/time
loss). Trace/span IDs are nonzero lowercase 32/16 hex; `parent_span_id` is
optional. Permitted attributes: `host.name`, `service.name`, `hermes.gateway`,
`hermes.session_id`, `hermes.card_id`, `hermes.pr`, `hermes.run_id`, `hermes.phase`,
`hermes.profile`, `hermes.board` and `hermes.event_id`.
Only short safe identifier strings are accepted; unknown fields are rejected.

`POST /api/plugins/latency/v1/otlp/traces` accepts OTLP/HTTP JSON
`resourceSpans[].scopeSpans[].spans[]`, including resource-level string attrs.
It shares the same limits, validation, durable journal and aggregation path.
Sample IDs are `trace_id:span_id` for OTel clients, preserved across both doors.
Legacy IDs stay stable; missing trace IDs derive deterministically from event ID.
Export carries the admitted ID as `hermes.event_id` so legacy → OTLP → ingestion
preserves that same deduplication key, including subsequent legacy retries.
This field passes the ordinary safe event-identifier validation, not a free-text
attribute; native OTel clients without it continue using `trace_id:span_id`.
`latency.span(..., trace_id=..., parent_span_id=...)` yields the joinable context
and preserves it in the journal and slow samples.

`GET /api/plugins/latency/v1/metrics` returns Prometheus text exposition:
`hermes_latency_seconds_bucket{metric,host,le}`, `_sum`, `_count`, and
`hermes_latency_p90_seconds{metric,range="24h"}`. These reconstruct retained
rolling **90-day** histograms, not process-lifetime counters; retention and source
reconciliation can decrease them. `_sum` reconstructs bucket upper edges (at
most 0.5% error), because old histograms do not retain exact sums. Use the p90
gauge for dashboards, not `rate()` on this rolling projection. Milliseconds are
converted to seconds. Only metrics with samples are exposed.

### Optional exporter — off by default

Settings (empty URL means no outbound request):

| Key | Meaning |
| --- | --- |
| `latency.otlp_export_url` | OTLP/HTTP **traces** endpoint, e.g. `http://collector:8427/insert/opentelemetry/v1/traces`. Embedded credentials (`user:pw@`) are refused; use the token file. |
| `latency.otlp_export_ledger_window` | Boolean, default `false`. Publish canonical full-Ledger 15m window gauges from this persistent Ledger only; enable only after origin/population inventory. |
| `latency.otlp_export_state_file` | Optional absolute durable host-wide SQLite path for arrival counters AND replay claims (not canonical Ledger data). |
| `latency.otlp_export_token_file` | Absolute path of a file holding one bearer token. Sent as `Authorization: Bearer …` to both endpoints. |

Configure with `hermes config set latency.otlp_export_url <collector-url>` only
when you intend to send identifiers off-host. Spans go to the configured URL as
OTLP JSON. When that URL ends in `/v1/traces`, histogram metrics go as OTLP
protobuf to the sibling `…/v1/metrics`; VictoriaTraces' `/insert/opentelemetry/v1/traces`
maps to VictoriaMetrics' `/opentelemetry/v1/metrics`. Any other shape exports spans only.

The token file is read by the exporter worker thread for **every** request (so
rotation needs no restart; the token is never cached, logged or put in a URL).
The read is bounded (regular file, ≤ 4 KiB, one visible-ASCII token; symlinks
such as secret mounts are fine). A set-but-unusable path or file **fails
closed**: that export is dropped, never sent unauthenticated.

Delivery is bounded, lossy and has **no retries**: a queue of at most 32
payloads (≤ 256 KiB each), a 2-second timeout, no redirects. Overflow and
transport, serialization or thread-start failures drop export, never
ingestion; cache invalidation precedes export. No exporter credentials, URL
query, prompts or response bodies are logged. No OTel SDK dependency.

**Arrival-stream histogram diagnostics** (NOT canonical Ledger parity; OTLP protobuf, unit `s`, *cumulative* temporality, resource
`service.name=hermes-latency` plus a **persistent store** `service.instance.id`):

- `hermes_latency_seconds{metric,host}` — every duration newly admitted to the
  Ledger store (HTTP/OTLP spans, journal replay, state/board/GitHub collectors).
  Mutable reconciled sources (board completions, CI reruns) are not exported.
- `hermes_turn_stage_seconds{stage,host}` with `stage` in `send_hub`,
  `hub_admitted`, `admitted_first_token`, `first_token_painted` — each stage
  counted once, when its trace first makes it measurable.

Observations come only from rows the store reports as *newly inserted*, so
replays, retries and the HTTP ↔ journal double door cannot double count.
Counters, bucket counts, the admission list, start timestamp and resource ID
are persisted together under `otlp.histogram.v3` in the **authoritative Ledger
store**, not in Python process memory. For ephemeral run homes, configure
`latency.otlp_export_state_file` to an absolute, durable host-wide SQLite path
with `hermes config set`. All run/profile configs for that host must select the
same path and ingress source class; otherwise each home creates another stream.
This redirects histogram counters and export replay claims together, not the
canonical Ledger population. Copied cross-home journals with the same immutable
IDs cannot increment this shared counter domain twice. Distinct databases,
rewritten IDs, or changed ingress source classes are NOT a global exactly-once
guarantee. Split turn fragments still join in their authoritative Ledger;
fragments split across independent Ledgers are not magically joined.
An invalid configured path fails export closed. The state contains no token;
keep it in a protected persistent directory and preserve it across upgrades.
SQLite uses `BEGIN IMMEDIATE` (250 ms
lock budget); PostgreSQL uses a non-waiting transaction advisory lock. Every
worker sharing that store updates the same cumulative counters, even after
restart. Independent cumulative streams are never summed into one identity.
Clock recovery assumes one hostname per persistent store. If two hostnames
alternate faster than the 15m stability interval after an unwitnessed outage,
they replace the single candidate and can remain fail-closed indefinitely.
Same-host processes share the candidate; no unbounded per-host candidate map
is allocated. Configure distinct stores/origins only through reviewed inventory,
never reset existing state to escape this condition.
Committed snapshots have increasing millisecond timestamps during normal operation
and small wall-clock rollbacks. A >1h unexplained jump is quarantined; observations
in that tick are counted as range losses (including stage-only losses), never
silently stamped a day ahead. Delivery holds/extrapolates from the last trusted
wall/monotonic anchor. A stable 15m wall/monotonic candidate permits same-origin
re-anchoring after reboot/suspend; the re-anchor tick is also counted as loss.
A large backward correction may lower delivery timestamps, but never resets
counters/admissions/losses. This is stability detection, not UTC synchronization;
loss gates and the receiver-clock transport check below remain necessary.
An empty re-anchor tick increments both range gauges by one clock-discontinuity
event (not a dropped observation). Otherwise range losses count the rejected
observations. <=1h jumps are tolerated by the local clock policy, but not by
transport: e.g. +59m snapshots are refused before receiver ingestion, not shown
as an under-counted stage window. Transport refusal can outlast the wrong-clock
period: +59m for 40 minute ticks was refused for 98 ticks (40 wrong, 58 while
corrected time caught the retained high-water mark); these transport losses are
warnings, not observation-drop counters. A 30s rollback can refuse delivery for
26s; a producer over 5s ahead stays dark for as long as the skew lasts. Warnings
are per refused queue item, not rate-limited. A failed snapshot delivery is not retried;
every subsequent snapshot includes all rows, including idle sampler ticks,
so a later successful delivery repairs cumulative totals without new observations.
Stage quantiles remain hidden during the existing 15m loss/baseline warm-up.

**Receiver-clock admission (metrics only):** every queued metrics payload makes
one authenticated HEAD to the exact configured metrics URL before its POST.
Both run only on the bounded background worker, use a two-second socket timeout,
disable proxies and redirects, and never retry. HEAD must return 200 and one
timezone-aware HTTP Date; HEAD taking over 2.5 monotonic seconds is refused.
Every delivery timestamp must be within receiver Date -120s .. +5s. Missing,
invalid, ambiguous or naive Date, stale queue items, wrong UTC and failed HEAD
discard the entire snapshot and log a sanitized warning. No payload/URL/token
is logged. JSON remains inspectable until this check; unchecked pre-encoded
metrics are not accepted. Wire metrics are still protobuf.

This assumes the receiver or trusted authenticated front proxy has correct UTC
independent of the publisher and supplies a fresh Date (and supports HEAD at the
metrics path). A publisher on the receiver's host is NOT protected against their
shared clock going wrong: Date follows the same wrong clock and admits future
samples. This includes the loopback metrics_url mapping to local VM :8428;
loopback routing or authentication is not an independent time reference. The
stable-wrong-clock finding remains open on that path. Before enabling such a
publisher, the landing owner must establish an independent trustworthy time
reference or explicitly decide its unresolved clock-safety acceptance; this
source change grants neither acceptance nor an enablement waiver. The committed
shared-clock receiver regression pins admission and later resurrection, not
protection. With an independent correct Date only, bad future payloads are refused
BEFORE ingestion so they cannot resurrect when the receiver reaches their old
stamps, even if the publisher dies after correction. The Date check does not
repair already ingested poison from an older exporter; inventory/rollout must
exclude it or retain fail-closed panels until that historical interval passes.
No deletion of receiver data or local state is authorized here. The extra HEAD
doubles request count for metrics (not traces); parent must verify real proxy
compatibility and the unchanged 2% worker overhead gate before enabling it.
A crash or lock failure between Ledger admission and aggregation may lose an
observation; export is best-effort, not an atomic delivery/outbox guarantee.

**Per-store/churn budget:** **52 lifetime logical label sets**, partitioned into
**40 latency rows and 12 stage rows** (four stages x three stable host labels).
Latency-name churn cannot consume the stage reservation. At 25 physical series
per row, 1,300 histogram series + four loss gauges + 273 canonical series =
**1,577 physical series per database**, with 23 unused headroom under 1,600.
The allocations never borrow from each other. New names/hosts beyond either
allocation are visible cap losses; neither the full shipped latency registry
across three hosts nor arbitrary dynamic tool names are promised lossless.
A 13-latency/four-stage x three-host fixture fits in 51 rows, not a measured
fleet inventory. The parent must inventory origins and host labels. Admission
is lifetime first-come within each partition; no eviction or origin reset.

**Fixed grid, no adaptive scale.** Every labelset uses one immutable OTLP
**exponentialHistogram** grid: cumulative temporality, **scale 0** (factor-2
buckets), positive buckets `(2^k, 2^(k+1)]` for `k = -8..13` (22 buckets,
~3.91 ms to 16384 s) and `zero_threshold = 2^-8`. Exact zero and every value at
or below the threshold are counted in the zero bucket, which the wire declares
via `zeroThreshold`; their sum is still exact. Values above **16384 s** (and
negative/non-finite values and sum overflow) are **not** histogram members: they
increment `drops.range`, never clamp into a bucket. `hermes_latency_seconds` and
`hermes_turn_stage_seconds` therefore always show every admitted labelset with
`count == zero + sum(buckets)`.
Each labelset reserves the worst case (count, sum, zero and all 22 buckets = 25
series) when admitted, so a later duration spread can never censor an admitted
labelset, nothing is evicted or expired, and since the grid never changes the
receiver can never mint a series outside this finite set. Changing the grid would
mint new receiver series; that is a deliberate new generation, never in place.
The budget includes every resource/host labelset owned by this database; separate
databases multiply it. Deployment inventory must independently prove the number
of store origins before making a fleet-wide budget claim.

**Quantile quality is deliberately coarse:** factor-2 buckets with linear
interpolation. Measured on 200,000 lognormal (sigma 1.2) observations over 51
labelsets, tests report p50/p90 error against that exact population (fixture-only
ceiling 25%, not a universal accuracy promise). A degenerate point mass inside one bucket can be off by up to +90% at p90
(1.9x the bucket floor). Use the canonical Ledger gauges for exact quantiles.
Quantiles at or below 3.91 ms report as the zero bucket.

**Legacy state is refused, never rewritten.** The metadata key is still named
`otlp.histogram.v3`, but the payload now carries `version: 5`. Unversioned scale-5
state and experimental version-4 state are refused before replay claims, with a
warning. Direct aggregation raises `LegacyHistogramState` and rolls back; the old origin,
counters, buckets and drop totals are preserved untouched. There is no automatic
delete/reset/migration. Keep export disabled for such a store until an independently
reviewed, receiver-budgeted compatibility procedure exists. Archiving/deleting the
metadata to obtain a new origin is NOT an authorized remedy.

Preserve metadata during backups/migrations. Deleting it creates a new resource
UUID and counter generation.

Dropped observations are visible in persisted `otlp.histogram.v3` metadata:
`drops.range` counts invalid/non-finite/negative/over-16384s observations,
sum overflow, and observations refused during clock quarantine/re-anchoring; `drops.cap` counts new-labelset admission failures.
Drops do not change count/sum/buckets. Cumulative gauges
`hermes_latency_histogram_range_drops` and `hermes_latency_histogram_cap_drops`
export global losses in every independently lossy chunk and empty tick. Separate
`hermes_turn_stage_histogram_range_drops` / `hermes_turn_stage_histogram_cap_drops`
count only stage losses; the stage panel uses those, so unrelated latency losses
cannot hide clean stages. `increase_pure`, not ordinary `increase`, is mandatory
on this receiver to retain a first nonzero loss value or loss after a delivery gap.
The gauges are lifetime-cumulative: do NOT gate the whole origin on `== 0`, which
hides every healthy labelset forever after one stray over-domain value. Show the
histograms only with explicit loss context, or hide only affected windows using
`increase_pure(...drops[15m]) == 0` (missing status remains unknown), e.g.
`increase_pure(hermes_latency_histogram_range_drops[1h])` and
`increase_pure(hermes_latency_histogram_cap_drops[1h])` over the displayed window
(non-zero means the window's population omitted that many observations); a
missing gauge means unknown. Never assert Ledger parity
from the arrival stream, even when these gauges are zero; delivery can still fail.
Quantile tests apply to the **exported population** (`count`), not the Ledger.
This is a live-admission stream, not the 90-day reconstruction API.

Do **not** switch these metrics to delta temporality to remove identity.
VictoriaMetrics' inspected [OTLP decoder at c75a237](https://github.com/VictoriaMetrics/VictoriaMetrics/blob/c75a237ad22c784ea65b9ec4795c7afdf8cab19f/lib/protoparser/opentelemetry/pb/pb.go#L971-L1001)
ignores Histogram's temporality field; its
[`pushSamples`](https://github.com/VictoriaMetrics/VictoriaMetrics/blob/c75a237ad22c784ea65b9ec4795c7afdf8cab19f/lib/protoparser/opentelemetry/pb/pb.go#L1215-L1245)
only cumulates buckets **within one datapoint**, not delta points across requests.
That is not a delta-to-cumulative backend. Export remains OTLP **protobuf**
with cumulative temporality (2); tests decode the actual wire payload.

### Canonical Ledger event-window population

Arrival-time cumulative counters cannot retract a board completion/CI rerun or
put a late backfill into its event-start window. They are deliberately NOT used
by the canonical latency panel. With explicit
`hermes config set latency.otlp_export_ledger_window true`, each sampler tick
reads the authoritative Ledger's **entire** `hist_min` population (all metrics,
including reconciled mutable contributions and all hosts) in one database
snapshot. No newly-admitted-event filtering is involved. SQLite serializes
state/read/admission with `BEGIN IMMEDIATE`; PostgreSQL uses the same no-wait
advisory lock in a separate domain from arrival admission, plus a single statement snapshot of source
rows and metadata. No additional central DB credentials are needed.

For `end = floor(cycle.now / 60) * 60`, the canonical window is
`[end - 900, end)` in event-start minute buckets, exactly matching
`Store.view(metric, end - 900, end)` when minute coverage is complete. This is
NOT an arbitrary-second or ingestion-time window; compare the exported
`hermes_ledger_window_end_seconds`, not the Grafana wall clock. Minute data
retains two hours; warm-up/incomplete coverage is refused rather than using an
hourly fallback. This 15m proof does not establish 24h/7d/30d/90d panel parity.

Gauge metrics (resource `service.name=hermes-latency-ledger`, persistent
Ledger-owned `service.instance.id`, promoted as `service_instance_id`):

No canonical receiver bucket series are emitted: the full Ledger histogram is
read locally and exact count/p50/p90 have fixed receiver cardinality regardless
of latency spread or elapsed lifetime. All hosts are included, not filtered.

- `hermes_ledger_window_count{metric}`: full window observation count.
- `hermes_ledger_window_quantile_log2_seconds{metric,quantile}`: p50/p90 from
  the same complete Ledger histogram and `_stats` as `Store.view`, encoded as
  finite log2 seconds. Decode with `2 ^ gauge`; exact zero uses -1075, while
  the smallest positive float is -1074. Raw subnormal gauges round to zero in
  VictoriaMetrics storage; this encoding preserves them. Require count > 0 to
  suppress empty-window tombstones. Quantiles are per-origin, never summed.
  Count plus both quantiles cost three physical series per metric within the
  same 1600 cap. Quantized Ledger edges may exceed the raw 90-day arrival cap;
  canonical snapshots do not reject those legal upper edges. Positive ms values
  too small to represent as float64 seconds make coverage incomplete, not zero.
- `hermes_ledger_window_complete`: 1 only if minute coverage and admission are
  complete. `hermes_ledger_window_dropped_series` counts metric admissions denied
  in the current window; parity requires zero. Denied metrics leaving the window
  recover without changing origin. `..._end_seconds` identifies the window.

Persisted `ledger.canonical.v1` admits at most 90 lifetime metric names of at most
512 UTF-8 bytes and at most 1026 bytes as a JSON string including its quotes,
costing three series each plus three status gauges (273 total). The encoding
bound accounts for C0 controls expanding to six bytes; rejected names count as
current-window dropped series and do not consume lifetime name slots. Previously
admitted names exceeding either encoding bound are refused with a sanitized
operator-review warning, without changing persisted state or origin; there is no
authorized reset or automatic migration here.
The 20 shipped names from metrics.yaml have permanently reserved slots; custom
names have 70 lifetime slots. Custom churn can therefore never deny a shipped
metric first seen later. Custom slot exhaustion remains explicit current-window
incompleteness, not an overflow population silently relabelled as a shipped metric.
This supported bounded domain intentionally does not promise arbitrary unbounded
custom names. No name eviction, receiver-series churn, or origin reset is used.
Oversized/new-over-cap metrics mark the current window incomplete explicitly.
Zero count/quantile tombstones clear empty windows. The maximum admitted-name
snapshot is tested below 256 KiB and sent as one queue item. Lost deliveries have
no retry; the next complete recomputation repairs them. Backdated windows are
rejected without changing origin/state when the caller requests historical bounds
against a current clock. A forward jump over one hour is quarantined: publish
complete=0, retain the previous end, and log `canonical clock leap quarantined`.
A matching elapsed monotonic witness from the same host permits actual long idle.
Without it (reboot, suspend, host change), one fixed-size candidate must show
15m of wall/monotonic agreement within 60s; the re-anchor tick stays incomplete,
then current complete windows resume. The same bounded recovery handles a large
backward wall correction after an accepted leap, without hand-editing metadata.
Origin, admitted names and loss totals are retained; `clock_reanchors` counts
recoveries and each logs a warning. One or two transient 24h spikes recover
immediately on normal time; <=1h steps remain within the explicit tolerance.
A stable but incorrect UTC clock can be accepted after 15m: stability is not clock
synchronization. The worker's receiver-Date admission rejects these payloads
before ingestion ONLY with an independent, correct receiver/proxy Date. A
publisher sharing the receiver host's clock (including the local VM loopback
path) is unprotected; the stable-wrong-clock finding remains open for it and
requires an explicit landing-owner acceptance decision or an independent time
reference before enablement. Source stability plus a future-end query gate alone
cannot stop old future samples reappearing a day later. Receiver gates also require
end <= time()+60; backwards/future
request refusals are logged. No origin reset is authorized.
Legacy canonical state with nonempty retired bucket admissions or over 90 names is
refused untouched. Compatible fixed-gauge predecessors retain origin, names and
loss totals; version=2 removes only the empty vestigial admission map.
The canonical reserve is independent of arrival's 1300 histogram series and four
drop gauges, so an exhausted diagnostic stream cannot starve complete Ledger
quantiles. Never turn population admission loss into an accepted parity waiver.

The histogram state-file option MUST NOT redirect canonical population reads:
a shared counter DB is not the Ledger. Enable canonical publication only on
inventory-confirmed persistent authoritative Ledger publishers. Ephemeral
worker Ledgers must not publish canonical windows. The dashboard keeps origins
separate rather than summing potentially duplicated collections/profiles. Before
claiming fleet coverage, inventory each actually configured publisher/store,
its population ownership, persistent identity and ingress source class; verify
no gaps/overlap, complete coverage, zero drops and receiver series budgets.
Independent databases, reinstallation/deleted state, profiles and source-class
splits multiply origins. A per-DB cap is not an unbounded fleet/churn bound.
The dashboard hides stale (>180s window age), incomplete or any-drop origins;
the extra minute tolerates normal minute-phase/cycle jitter, not an unlimited outage.
a missing configured origin is a deployment failure, never a zero population.

`test_canonical_vm.py` sends production queue/encoder output to a real disposable
VM, compares p50/p90 and exact counts to actual full Ledger `view` across 17
metrics and matching windows, late arrivals, rerun/retraction, a lost snapshot
and zero tombstones. `test_canonical_pg.py` repeats canonical store semantics on
real PostgreSQL. Set `HERMES_LATENCY_TEST_VM_BINARY` and
`HERMES_LATENCY_TEST_PG_DSN`; explicit skips are not proof. These are source
proofs, not deployment, fleet coverage or stage2 acceptance.

`GET /v1/ledger?range=24h|7d|30d|90d` is the Desktop view model: server-owned
ordered groups/statuses plus `chip.over_target_count`, eight calendar days of
first-reply history and five worst-by-target metrics. Authenticated
`/v1/events?range=...` pushes changed views and reuses canonical dashboard WS
authentication, failing closed when it is unavailable.

## Tests

Run on a pool worker: `scripts/test-all -k latency` (includes repo-guards), then
`--no-core --exact -k plugins/latency` for public CI parity. Tests exercise real
fixture SQLite collectors, late completions, definition-triggered backfill,
replay, runtime boundaries, Actions saturation splitting/5xx retry, ancestry,
HTTP malformed admission, empty metrics, cache, histogram bounds, zero, DST,
retention, concurrent spans/SQLite, rotation and exception preservation.
Live deployment, full 30-day GitHub backfill and research comparison are separate
acceptance gates; passing unit tests alone does not establish them.
