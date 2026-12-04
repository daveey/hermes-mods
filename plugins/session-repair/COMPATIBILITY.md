# Current-core compatibility status

This is a partial source port, not an all-green compatibility release. Do not
publish or enable it from a passing subset. The integration owner retains source
review, full canonical verification, publication and deployment.

## Accepted shared-store limitation

Default acquisition from a shared Aurora session store is explicitly unavailable.
`Persistence.sessions.owns_session` establishes profile membership, not gateway
locality. The public host-local binding inventory is unbounded; missing local
sidecar/schema can return an empty list without completeness qualification. It is
not an authoritative bounded local-owner oracle. A zero-length result is not
proof that there are no local owners.

`open_canonical_sources` therefore refuses a shared-store scope before querying
remote session records. The scanner reports `coverage=unavailable`, a visible
source diagnostic and no findings. It does not force a SQLite backend, weaken
custody checks or invent a gateway-local producer. This is an accepted limitation,
not a reason to block subsequent local rule ports. A bounded, authoritative,
completeness-qualified local-owner producer would require separate core/Aurora
work. Trusted `CanonicalSources` with independently verified owner sets remains a
separate supported acquisition path.

## Acquisition publication fence

A failed inventory, later detail read, scope deadline/custody budget, history
completeness check, or source exception invalidates every earlier candidate in
that scan. Findings are published only after the acquisition finishes qualified.
A known-empty, complete inventory remains distinct from an unavailable source.
Retired paths stay retired regardless of source availability. Individual rule
refusals remain refusals, not proof of healthy progress.

## Source history qualification

Event identity/order/payload and run identity/chronology are validated when the
exact GET detail is acquired, before a selected rule or authority refusal can
short-circuit evaluation. Missing/malformed/future event or run timestamps,
duplicate identities, non-running runs without an end, and duplicate dependency
IDs invalidate the whole acquisition; an earlier valid diagnosis is discarded.
A held second card cannot conceal bad history and leave the first finding
published as a qualified scan. This extends the existing comment-history fence,
not the set of supported rules or any mutation authority.

Event order is the actual producer's ascending event ID, not monotonic timestamps
across separate event/run/comment producers. Run start/end/heartbeat and lease
chronology is checked within each run. GET serializes heartbeat and lease expiry
unconditionally; missing/null/malformed values are unavailable, not optional
history. Lease expiry may be in the past or future but cannot precede its run's
start. Existing current-wire fixtures include these actual producer fields so
that their original newer-admission and recent-activity controls still exercise
the intended guard rather than failing on an unrelated incomplete fixture.
The canonical GET is still sequential,
not an atomic snapshot; these checks do not upgrade observation into authority.

## Running board-report visibility port

`BS-no-progress` is PARTIAL: an exact currently running card may yield manual
`runtime_unverified` evidence after four hours without a captured board report.
It does not claim that a worker or session stopped making progress. Runtime
progress stays explicitly `unknown`; the fix has no commands or reclaim/wake
authority. It requires the same current run ID, nonempty worker identity,
matching card/run lease expiry and heartbeat, a heartbeat no older than five
minutes and an unexpired lease. Every existing hold, spend, breaker, admission,
dependency, metadata, decision and observation-freshness refusal still applies.

The source anchor is the latest run start, event or comment, never the age of a
local snapshot. Current CP `heartbeat_run` updates `card.updated_at` on every
automatic heartbeat, without an ordinary heartbeat card-event. That timestamp
is excluded only when it equals the exact current heartbeat; any unexplained
current update conservatively resets the anchor. This cannot establish the
history of bare card mutations later overwritten by a heartbeat. It measures
only captured board-report visibility, not absence of every possible mutation.

Current GET detail has a separate full ordered `comments` list. Missing,
malformed, unordered, duplicate or future comment history makes acquisition
unavailable; it is never silently treated as empty. All comments (including
system and repair reports) and all events conservatively reset visibility;
none is labelled semantic progress. The shared activity grace for review,
orphan, producer and dependency diagnoses also includes these comments rather
than inferring silence from card-events alone.

Semantic chat turns, background processes, noise classification, predictions,
miss/rearm snapshots and non-running progress remain unavailable, not retired.
Partial coverage always carries a visible diagnostic, fencing ordinary/recovery
ticks from model calls and writes. No progress snapshots are minted by this
narrow port. CP GET detail uses sequential statements on a pooled connection,
not a repeatable-read transaction. Client immutable evidence, card equality and
TTL do not establish an atomic server snapshot or mutation authority.

## Producer-wait port

The current-source `BS-long-wait` port is PARTIAL. It can report a manual
`producer_backstop_overdue` observation for one exact, unsatisfied, unpolled typed
CI/deploy wait with an explicit target, validated current wait-created event,
matching canonical metadata, no newer admission/lease, at least 30 minutes past
the backstop and 45 minutes of canonical silence. Its evidence explicitly says
`producer_state=unobserved`. A deadline is not evidence that the producer finished,
failed, stopped, or may be bypassed.

Rich GitHub/card/probe targeting, opaque predicates, producer liveness and other
legacy long-wait variants are unavailable, not retired. The rule reports partial
coverage and a visible diagnostic even when this narrow observation succeeds;
the tick therefore remains fenced from repair/model turns and writes. No probe is
executed, no producer endpoint is called, and no wake, release, reclaim or
satisfy command is generated. Missing/malformed/changed/stale/foreign evidence,
holds, decisions, budget, breaker, dependencies, authority metadata and fresh
activity remain conservative refusals.

## Terminal card-wait port

The GET card's `waits` list uses `state_projection`'s active waiting-row
projection, not `serialize_wait_row`'s fuller create-wait result. It omits
`satisfied_at`, `satisfied_by` and `satisfied_reason`. Rules require the exact
canonical `state=waiting` and all projected target/predicate/episode fields;
they do not require absent serializer-only columns. If a full row supplies a
non-null satisfaction field or a non-waiting state, it is still refused. This
distinction was verified on actual migrated PostgreSQL and the exact GET route,
including unchanged response replay through the pinned core HTTP client. A
fixture with null serializer-only fields had previously hidden the mismatch.

`BS-parent-done` also reads one exact current `card`/`card_state` wait through
its canonical target ID, predicate, metadata projection and matching wait-created
event. Default terminal predicates and explicit terminal `until_statuses` are
supported; `from_statuses`, nonterminal predicates, opaque probes, extra targets,
missing histories and uncertain target custody remain unavailable. A missing or
foreign target is not proof that a card does not exist. Every guard applies on
both the waiter and target. A terminal target that still has a live run or wait
is refused. The ten-minute grace starts after the latest waiter/target activity,
wait creation and target completion, not the age of a previous park.

This is a manual `awaited_done` observation with no wake/satisfy/release commands.
The real post-target-read clock rechecks both observations; fixed test clocks must
not hide a fresh target being incorrectly treated as future evidence. Clock
rollback or expired waiter evidence remains a refusal. Existing all-terminal
prerequisite diagnosis uses the same post-read freshness and recent-activity fence.

Wait rows and events are not stamped by one clock: current CP samples the wait's
Python time after entering the transaction, while event `created_at DEFAULT now()`
is PostgreSQL transaction-start time. An event may therefore predate its matching
wait slightly. Exact episode identity, payload agreement, future-time refusal,
new-admission and event-ID lease fences remain strict; no unsupported timestamp
ordering is used as a surrogate for those guards.

Current findings retain the established `rule:default/card` dedupe key. The original
clock, prerequisite, run and review regression cases are being moved onto the
authenticated current wire boundary, rather than made green with legacy imports.
A current CP cancellation satisfies dependencies (its real producer explicitly
includes `cancelled`), and read-only observations do not inherit the removed
scheduler's automatic dispatch/unblock authority.

## Unexplained-block port and canonical custody normalization

`BS-unexplained-wait` is PARTIAL. It can report only a manual
`orphan_dependency` observation: an explicit canonical dependency block, no unmet
or recorded prerequisites, no structural hold/wait, no reason/error, no active
or unterminated run/lease, and at least 30 minutes since the latest block, card
update, event, admission, run end or heartbeat. A complete empty dependency
history is required. Every existing authority/spend/metadata/decision/freshness
guard still applies. Findings have no unblock/retry/release commands. Partial
coverage remains a visible error so the repair tick stays fenced from writes and
model/repair turns.

Current CP `_card_to_dict` normalizes raw NULL blocked kinds to `human` when
unmet dependencies are zero, otherwise `dependency`. It also marks the former
human/red even without a typed hold. The wire does not preserve that raw NULL
distinction. Do not create a supposedly canonical blocked/NULL fixture or turn
projected `human` into an unowned block. Source acquisition rejects impossible
blocked/NULL projections. A real projected human block remains a custody
refusal, even with no question/choices or malformed ask. Human/owning-session
holds remain refusals regardless of age or ask validity. Their old automatic
`agent_owned_stalled` and `invalid_human_request` diagnoses are unavailable, not
retired or authorized by local wait-info heuristics. Triage diagnosis is also
unavailable; it cannot inherit an earlier schedule's age or ownership.

The original negative reason, ask/containment custody and latest-admission/run-end
controls now exercise authenticated current CP snapshots. The old untyped
no-reason positive is explicitly replaced with a projected-human refusal plus a
separate orphan-dependency positive; this is a source-contract change, not a claim
that its original NULL/agent-owned premise is still observable. An early
experiment with blocked/NULL wire data was rejected during source review; its
passing test run is retained as invalid-fixture evidence, not final validation.
The actual audited CP projection and its output passed through the real core HTTP
client independently prove both normalization and the explicit dependency case.

## Still outside or incomplete

The original broad fixture/source failures have not been repaired by adding
current-source tests. Retain their raw canonical results. Remaining conversions
include ready-worker capacity, richer unexplained waits, broken chains, no-progress and
the richer producer-wait variants; do not restore removed core helper modules.

The A3 seam is `scan.notice_findings`: legacy `sessions.muted`, `kanban_notice`
and notice-guarantee consumption must be reconciled with the sibling current
chat-closeout producer by its owner. Do not edit A3 or fabricate its schema here.

Generic atomic nudge authority is absent: a CP GET followed by POST unblock is
not equivalent to the old same-park/event/comment/hold guarded transaction.
Current observations cannot enter legacy atomic nudge revalidation. Keep refusal;
there is no babybear-specific producer-wake substitution.

Producerless outcome/live-work obligations, Board replica/rehome and
SessionState-v2 obligation/rehome paths remain explicitly retired, with behavioral
no-authority/no-I/O tests. Their retirement does not retire the live canonical CP
guards or excuse missing rule ports.
