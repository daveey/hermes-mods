# Typed terminal-job attachment and closed asks

Current limitation: new structural CP asks refuse BEFORE hold creation because
the public core has no idempotent creation / exact request-witness recovery /
witness-scoped nonexecuting compensation contract. See README.md. Descriptions
below of the earlier private-dispatch experiment and its positive flow tests
are engineering history, NOT a qualified current handler path. Those positive
tests remain unchanged and may fail; safe refusal is not behavior parity. Native
Mac qualification belongs to the parent integration owner, not this Linux gate.


## Authority

Core's public `persistence.authority.completions` owns the contract. The CP is
sole write authority; capability `terminal_reconciliations_v1` must be available.
SQLite/in-memory do not implement it. No retired `tasks.human_request`, private
classifier, generic SQL writer, broad unblock or dual authority is restored.

An explicit host attachment uses `enroll_terminal_job(job, enrollment)` or the
owner-authorized local tool action `enroll` with `job_id` and `enrollment`. This
operation neither opens a window nor executes a command nor creates a hold.
The exact required enrollment fields are:

    card_id, job_id, hold_id, originating_run_id,
    expected_card_version, expected_current_run_id

`expected_current_run_id` is required even when null. Real UUID run identity is
preserved, not coerced into a local integer. The job must name that exact card
and originating run and recorded profile home. The CP verifies actual matching
hold/ask/profile, nonrunning latest run, card version and explicit current run.
It does not derive provenance from text, job timestamps or a historical event.

The enrollment intent is saved/fsynced before the uncertain remote write.
Confirmed binding is separate. An exact retry of this original intent can recover
a lost response even after the job finishes; a new unbound final job cannot be
retroactively enrolled. An attempt journal records uncertainty before each send.
Only a first, definitively rolled-back `card_version_conflict` or
`current_run_conflict` from the enrollment endpoint permits refreshing those two
CAS fences while the same job remains pending. The concrete CP transaction checks
these before its INSERT; no generic authority exception proves noncommit. Hold,
origin, card, job, store, session and profile never change. An old intent without
this journal, timeout, parse/readback loss, or any previous ambiguous attempt
remains immutable even after a later CAS refusal. This is conservative crash
custody, not an enrollment-discovery or readback shim. Holding the attachment
lock serializes cooperating plugin callers.

Worker identity includes canonical `HERMES_CONTROL_PLANE_CARD_ID`, not only old
Kanban aliases. Conflicting card or run aliases refuse; a CP-only worker never
downgrades into a session-owned prompt that skips card authority checks.

## Coherent CP observations and authenticated first attachment

Core `5827701ab1771d2338e8c1541aebd7fd927c6be8` and CP
`9c482093cc25c089e4aeb49efb7c4505bc479f71` expose public
`store.completions.card_snapshot`, `attach_current_run`,
`current_run_attachment` and `transfer_current_run`. The plugin checks the
deployed capabilities and immutable CP store UUID, session, profile name/home,
card and originating run. It never uses `get_card_detail` or leftover local SQL
as CP authority. Complete snapshots are read through a read-only handle. Missing
scope, incomplete history, overflow, transport failure or backend changes refuse;
none means healthy empty history. UUID run ordering uses `(started_at, id)`.

New scoped jobs freeze the card-specific event cursor before file publication.
Lifetime decisions preserve terminal-card withdrawal, explicit later-run stop
outcomes, and earliest-event grace that polls never reset. Actual attachment uses
an authenticated current-run credential under the local decision lock and the
server's exact card-version CAS. Server readback precedes the fsynced local
sidecar; lost local publication retries the same binding. Lease tokens are never
saved in job metadata or attachment files. The server checks both actual card/run
leases and runtime deadline without extending them. A saved sidecar does not
authorize a window. Raw `create_job` remains refusal-only, even after marker
removal. The authorized local command handler additionally captures a structural
ask and starts a live supervisor; see CP-FLOW.md for the new path and its
qualification limits. A watchdog lock alone still cannot admit a runner. Both
opener routes require a live positive IPC response; no worker lease is given to
the signed opener or command descendants.

Pending jobs require `current_run_transfer_v1`. First admission remains mandatory
and preserves immutable origin. Reattachment reads the authoritative current lease
and supplies its full opaque witness plus the fresh actual card revision to
`transfer_current_run`; no job ID or version is fabricated. Same-lease replay keeps
its original acknowledgement revision. Missing routes and observation failures
refuse, distinct from an explicit qualified null initial attachment. Exact server
readback precedes local publication. A public-only fsynced observation intent
preserves the event cut across uncertain transfer responses; it is not a lease
credential and is useful only after matching authoritative origin/current readback.
Foreign tokens/scopes, expired leases and stale/ABA witnesses still refuse.

Remote card courier creation still refuses: local scope preparation is not a
transportable remote opening credential. Signed helper/consent retry processes
must reach the same live supervisor; persisting lease secrets in launchd plists
is not a repair. Old CP jobs missing exact scope
cannot be retroactively authorized. `create_job` by itself is only file staging.
The real structural ask -> ended originating run -> explicit host enrollment ->
result flow is tested. The new local handler creates an actual structural
user_terminal ask, records its exact response before the blocked exit envelope,
and defers opening until the origin settles and typed enrollment succeeds.
No hold is inferred from prose or a newly discovered matching job name.

## Result publication

Both `watch_once` and the host sweep use the same typed reconciliation path.
The committed `final.lock/result.json` must exactly match the supplied status.
The plugin freezes a structured payload and stable receipt identity, then calls
`reconcile_terminal(enrollment=..., receipt_id=..., payload=...)` and reads back
`get_receipt(card_id=..., receipt_id=...)`. All identities and digest must match
before a local success marker is saved.

The CP transaction conserves the current binding and atomically commits result,
audit comment, event and immutable receipt:

- `ran` clears only the enrolled hold and releases its matching ask, recomputing
  parking without resetting approval, failure/cap counters, budgets or unrelated
  holds/waits.
- `declined` audits only; it is not permission to rerun and does not release the hold.
- `failed`, `abandoned` and expiry (`expired-closed`) amend only the matched ask's
  presentation. Choices, state, unrelated asks and card controls remain unchanged.
- A newer/replaced ask, new run, changed card version, foreign profile or replaced
  hold refuses without a partial audit. Old unbound jobs explicitly refuse.

A lost result response/readback retries the identical frozen request. The server
returns original receipt/event/comment IDs before live-version checks. A valid
local receipt marker includes the original enrollment and payload; subsequent
passes validate these identities and perform no network requests. Changed or
malformed markers refuse rather than being treated as completion authority.

Worker identities do not publish card results; detached eligible host/watchdog
reconciliation owns that step. Core's in-process delegated ContextVar and
inherited delegated-child marker also prohibit both enrollment and publication.
No descendant fencing context is stripped by the mutation path.

## Retry and verification

Both closed and completed outcomes propagate failure to the watchdog's bounded
retry window (60-second interval, ten-minute window), then remain available to a
later host sweep. Reconciliation failure never changes the persisted job result.
A standalone watchdog lazily locates the selected core and preserves any already
loaded core module graph.

`tests/test_cp_proof.py` now runs the existing 28 real CP/PG cases inside the
canonical core suite, using `tests/cp_fixture.py`. It starts a fresh disposable
PostgreSQL cluster and authenticated loopback CP with reaper/vetter disabled.
Install PostgreSQL server tools and the CP package, or set `UT_TEST_CP_SOURCE`
to an immutable CP checkout with its own `.venv`. Missing infrastructure fails;
there is no opt-in skip or production URL override. The selected source pins are
CP `9c482093cc25c089e4aeb49efb7c4505bc479f71`, core `5827701ab1771d2338e8c1541aebd7fd927c6be8` and Python 3.14.9.
The fixture explicitly prepares its identity-checked disposable schema before
application startup, including the named incompatible receipt-codec migration;
this is not permission for a production rolling cutover.
`tests/test_cp_card_lifecycle.py` exercises real scoped reads, authenticated
attachment/transfer/replay, expiry and foreign-scope refusal, stale/ABA witness
conservation, response-loss recovery, UUID ordering and explicit ask-to-result flow.
The original positive resumed-run requirement remains a real CP acceptance test.
The legacy-inline matrix separates registered CP delivery/cold recovery from
unsupported SQLite controls; neither creates messages or epochs. Closed/completed
ask cases use explicit CP enrollment, actual transaction rollback triggers, exact
receipt readback and detached watchdogs. All four idle families now separate
current-schema read-only SQLite observations and unsupported mutation controls
from genuine typed CP enrollment/result positives; retired board/classifier
fixtures are removed. See IDLE-SWEEP.md for the exact observer/recovery boundary.
No source-only test authorizes production hold release, deployment or activation.
