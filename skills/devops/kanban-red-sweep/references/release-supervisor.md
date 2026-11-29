# Dormant bounded release-supervisor collector

This is a **dry-run collector, not a release executor**. The existing red-card monitor
continues to run `red_cards.py list` unchanged. Nothing enables this command implicitly.
No grant/revoke/release/comment/card-creation/message/scheduler operation is implemented.
Keep the existing spend-stop watcher as the sole owner of its incidents; this command
must not file competing spend-stop cards.

## Manual isolated invocation

```sh
python3 scripts/red_cards.py supervise --config /private/config.json --state-dir /private/state
```

Use paths relative to this skill, or absolute paths in deployment. Config and state
must be private (0600 files, 0700 state directory); never commit actual bindings.
Config v1:

```json
{
  "version": 1,
  "policy_revision": "reviewed-policy-revision",
  "page_size": 100,
  "pages": 12,
  "route": {"gateway": "supervisor-home", "profile": "default", "session_id": "private-session"},
  "sources": [{"home": "canonical-home", "profile": "default", "argv": ["approved-read-transport", "reader"]}]
}
```

`argv` is trusted, pre-authorized read-only transport configuration, never source-supplied
shell text. Config is not authentication or authority. A source is an expected canonical
home/profile, not a replica or execution worker. Enroll every expected home/profile;
missing configuration, offline homes and unenrolled boards must remain coverage gaps.
The returned coverage describes **only configured sources**. It is not a fleet census.
No other profile's configuration or state is changed.

## Read protocol v1

One JSON request on stdin; one JSON response on stdout; a nonzero exit is unavailable.
All replies bind `version:1`, `home`, `profile`. The collector uses bounded subprocesses,
no shell, a shared 25-second read/decision budget, five seconds per call, up to 200
rows/page, at most 64 configured page calls (12 default). A 2 MiB decoded-response cap
protects RAM; subprocess output is file-backed. The filesystem still needs normal quota
and admission protection. No per-task subprocess fanout beyond five candidate decisions
per pass. The 30-second wall target includes a five-second state-publication reserve;
a blocked filesystem/fsync is an OS-level limit, not a hard real-time guarantee.

* `catalog {cursor,limit}` -> `{streams:[{board,kind:"tasks"|"sessions"}],next,more,gaps:[]}`.
  Follow all pages; `more`, not a non-null `next`, determines completion. Gap union is
  maintained across catalog pages. Catalog reconciliation is due hourly.
* `page {board,kind,cursor,limit}` -> `{board,kind,rows,next,more}`. Cursors are opaque
  and retained atomically with queue ingestion. A `more:true` cursor must advance.
  Task rows are `{task,episode,revision}`; `{task,terminal:true}` retires queued advice.
  An event hint `{task,episode:"unresolved",revision,invalidation:true}` is not an
  authority claim: a detail read resolves and rekeys the actual HOME episode before advice.
  Session rows contain only `{id}`. They establish listing coverage, not release custody.
* `detail {board,task}` -> `{board,task,episode,revision,facts}`. Facts include status,
  complete current holds, latest owner decision, dependencies, current run, stop kind,
  recurrence, identical-failure result, concrete continuation and native authority evidence.
  Complete means the adapter checked **current canonical provenance**, not that JSON
  happened to contain these names. Titles/body text are never treated as authority.
* `receipt {operation_id}` -> `{operation_id,outcome,receipt}`. `applied` means the adapter
  independently certified the exact native operation's authoritative receipt and original
  task/episode/revision/authority binding. Unsupported, missing, timeout, refusal or
  not-found remains uncertain. Receipt reads must not use any mutation/renewal API.

Adapters must invalidate candidates on policy-relevant owner decisions, revoke, hold,
dependency or episode changes even if the task row's public version is unchanged.
Authenticated transport/custody remains mandatory. A forged reply is not valid authority.
The classifier is advisory even with complete facts: no production release can follow
from booleans in this file alone.

## Shipped native read adapter and explicit limits

Run `release_sources.py --home <canonical-enrolled-gateway> --profile <active-profile>`
under the installed Hermes interpreter on that home/profile, through an existing
authorized transport. It uses supported Board `snapshot_page`, `changes` and GET
`execution-evidence`, plus `SessionDB(..., read_only=True).list_sessions_rich`.
It does not issue raw SQLite writes or session-resume calls. The installed CLI's TUI
`session.list` contract is not a paginated all-session API; do not fabricate `cursor`
or `scope` fields for it. Session metadata pages include child/subagent/hidden rows,
exclude archived rows and do not retain previews/transcripts. Offset listings can
change under concurrent history edits; no transaction-wide session snapshot is claimed.

The selected-board catalog is **not** the entire gateway/board registry. It always
reports that limitation as a gap. A first task snapshot pins its initial head and
replays the change feed from there, catching updates/deletes racing snapshot pages.
Task-comment/event/link changes invalidate old candidates without scanning full history.
Session pages reconcile hourly, not every unchanged tick.

The current GET inventory does not certify all current private holds, owner decisions,
dependency snapshots or standing delegated-spend reservations. Native detail therefore
sets `complete:false` and reports missing evidence; it cannot produce a release
recommendation from unsupported provenance. Native receipts are explicitly unsupported.
A later supported canonical HOME evidence adapter must supply these capabilities;
never silently replace them with replica values, title parsing or a made-up endpoint.
This is an intentional capability fail-closed boundary, not evidence that standing
release authority or $20/day enforcement is deployed.

## Durable state and future executor handoff

`state.json` v1 is the single commit unit (atomic replace, file fsync and directory
fsync). It includes:

* `sources`: catalog cursors, hourly deadlines, gaps, per-board/session cursors,
  coverage and source/stream round-robin turns. Failed sources/streams advance fairness
  custody but do not advance their data cursor or publish partially validated rows.
* `queue`: changed-candidate identity `[home,profile,board,task]`, actual episode,
  source/policy revision, detected/decided times, classification, reason, evidence
  revision and 30-minute verification deadline. Episode/revision changes supersede
  queued advice and unsent wakes. Policy changes rekey and rejudge without waiting for
  a source event. Completed/archived/deleted task deltas retire pending advice.
* `outbox`: stable hashed notification ID, exact private route, candidate keys,
  deadline and `pending|uncertain|delivered|superseded`. At most five pending notices
  are returned. This collector **never sends** them. `acknowledge_wake` persists the
  sender's native receipt; duplicate same-receipt acknowledgement is idempotent.
  Unknown delivery is `uncertain`, not permission to send again. A later sender must
  reconcile its exact native admission receipt before retrying.
* `operations`: future executor's frozen native operation IDs, source, state,
  expected episode/revision, verification deadline and next-check time. Native readback
  establishes `receipt_verified`, distinct from attributable `execution_state`
  (`released`, `queued`, `started`, `progress`, `completed`). Execution states require
  their own native execution receipt; a release receipt alone never suppresses the
  overdue-without-execution wake. Existing `in_flight` records restart as receipt-only
  `uncertain`; absence never permits resend.
  Receipt reconciliation shares the five-decision budget. After 30 minutes without
  confirmed execution, wake for admission/capacity/dependency inspection, not renewal.
* `audit`: last 128 compact transitions. This is bounded operational history, not a
  replacement for authoritative native release/grant/spend audit.

Status is the bounded command JSON plus state coverage/queue disposition. State and
outbox capacity refusal at 10,000 records retains history/cursors and backs off rather
than silently evicting dedupe evidence. Deployment must arrange reviewed archival, not
delete locks or truncate uncertain receipts. No unbounded audit file is written.

The nonblocking collector lock is shared with acknowledgement. Overlaps skip. Explicit
pressure backs off 30 minutes immediately; consecutive source timeouts/failures back off
10, 20, then 30 minutes, no busy retry. Successful recovery clears backoff.

## Explicit wake route (not cron ownership)

The future sender consumes `wakes[].route` and resolves exactly
`@session:<profile>@<gateway>/<session_id>` using the supported cross-session send API.
Use `dedupe_key="release-supervisor:" + wake.id`, one message containing the candidate
keys/current dispositions. Persist the native request/admission receipt before marking
delivered. Do not fan out to original chats or infer routing from `owner_session_id`.
Before send, reobserve current queue/source/policy; superseded notices cannot be sent.
Uncertain delivery requires receipt reconciliation. No sender is included/enabled here.
Isolated integration proof supplies the real private supervisor binding outside source,
verifies the exact outbox route, and makes **no production send**.

Unchanged waiting state produces no new notice, model call, comment or card. The JSON
status is not itself a model monitor fingerprint (it has timings); do not wire stdout
verbatim into a change-gated cron model job. Activation should use a no-agent invocation
and supported exact-route sender that consumes only pending changed-candidate IDs.

## Classification and activation gates

Release advice requires an existing wanted approved ordinary scope/run-budget goal,
a concrete changed continuation, complete current HOME facts and supported session-bound
not-revoked fixed-ten/third-stop/$20 UTC-day conservative-reservation/known-pricing evidence.
Reviewer/cache/spend holds additionally require exact-hold coverage. Unknown inputs wait.
Dependency/CI/review/scheduled waits remain waits; a satisfied non-review wake suggests
repair, not spend renewal. Ready/stale-claim and repeated-identical-failure cases suggest
owner repair. The third recurring stop withholds automatic renewal.
Approval/review, safety/provider refusal, containment/private safety, physical action,
credentials/permissions, new scope and explicit stop/abandon are never releasable.

A future executor must reobserve HOME immediately before mutation, preserve newer
owner/revoke decisions, use native CAS/revision guards and honest agent+grant custody,
release at most **two** candidates sequentially per pass with exactly ten runs, and
obtain canonical readback plus later attributable execution. The collector performs
**zero** releases; its `MAX_RELEASES=2` is the executor contract, not independent fleet
money enforcement. Existing Core+Board authority/spend owner remains the prerequisite.

No deployment/grant/schedule changes belong to this phase. Activation separately needs
reviewed canonical landing, required CI, enrolled complete roster/private bindings,
supported evidence/receipt adapter, proved canonical limits, one natural-stop canary,
and exact routing/pause/revoke readback. Pause the integrated action hook and revoke its
session-specific grant through authenticated support; never erase audit to stop it.

## Tests

`python3 -m unittest discover -s scripts -p 'test_release*.py'` runs the collector/adapter
matrix, including real monitor subprocess, nonblocking concurrent-process lock, deadline,
restart/dedupe/uncertain reconciliation, exclusions, owner/revoke changes, terminal feed,
all-source/board/session pagination, inaccessible streams, gap accumulation and fairness.
Full skill and repository guards: `scripts/test-all -k kanban-red-sweep` from repo root.
Mocks are at the external read/write boundary; no production messages or releases.
Measured subprocess and 1,000-candidate unchanged-tick overhead are captured separately
in the implementation evidence, not asserted as production behavior by fixture tests.
