# Finite ready-worker / dependency-chain compatibility

This is an unwired read-only implementation slice, not a green plugin, deployment,
claimability proof, or publication approval. Integration/publication belongs to the
parent task. Only ready_rules.py and tests/test_current_ready_chain.py are new
code; no current scanner/source, original fixture, sibling plugin or core changed.
No ready_sources.py is necessary: these diagnoses consume only existing qualified
canonical card detail. No client forwarding, SQL or fallback was introduced.

## API and capabilities

`diagnose(e, source, wanted, now, *, clock=None)` returns the existing finding
format plus a refusal string or None. Importing the module loads no core or
scanner; helpers stamp/refusal/chronology/finding are loaded lazily under the
same module identity as scan.current_scan. CAPABILITIES has exactly:

- BS-ready-worker-free: partial. Only an aged ready card with the exact fresh
  current pending_worker_claim diagnostic can produce pending_claim_observation.
  It reports the diagnostic, not matching worker eligibility, spare slot
  allocation, competition/queue order, failed dispatch, future poll or claim.
- BS-broken-chain: partial. A bounded fully qualified directed prerequisite cycle
  containing this card can produce cycle. Missing, foreign, malformed, changed,
  held, stale or unreadable targets are unknown, never proof of nonexistence.

Every finding uses existing manual `fix.kind=card`, `fix.commands=[]`. No hold
release, unlink, nudge, reclaim, repair execution or automatic command is minted.

## Exact producer audit

Source inspected offline: CP aef6f070535aea72c87715452c3e673248015596;
public core 1e58fa714a3e636bf6188e84c94cccf7ef845865; Python 3.14.9.
The initial local CP clone defaulted to older 0b8830ee. Its audit was explicitly
superseded by checkout of aef6f070 before implementation/real-producer proof.
Read prior HANDOFF-qualified-history.txt and nested next-ready-worker-audit.txt;
the latter's aef6f070 groundwork is retained, not treated as runtime execution.

CP paths below are relative to hermes_control_plane/ at that exact commit:

- routes/workers.py:_serialize_worker 155-174 and list_workers 341-346 expose an
  unpaginated advertised worker inventory, not a dispatcher decision. Identity,
  capabilities, slot counts, drain and heartbeat/readiness fields are real.
- routes/workers.py:read_worker_maintenance 146-152 and
  routes/legacy_bootstrap.py:read_legacy_bootstrap 63-84 are real GET producers.
  Their existence is not retired. maintenance.py's readiness fence is not
  a promise that a future claim poll will occur or consume this card.
- leases.py:_expand_worker_capabilities 352-381, claim_cards 500-539 checks
  identity/maintenance/bootstrap/drain. Candidate SQL 628-654 checks ready/lease,
  dispatch-owner, caps, requested lanes, lane pause/approval/daily/concurrency,
  and prerequisites. Affinity/order 655-694 and breaker/hold/cap checks 747-810
  differ from the old oldest-ready allotment. Main claim does not directly use
  advertised active_slots/max_slots or last_seen/readiness as a universal gate;
  affinity-peer and maintenance conditions are distinct. routes/cards.py's claim
  request carries lanes/capabilities/slots/max_claims; /workers does not publish
  a daemon's next request or intent. Owner-local cards do not enumerate all
  global contenders. No slot subtraction or oldest-ready reservation is valid.
- admission_holds.py:evaluate_admission_hold 95-379 is a live pure diagnostic
  producer. The pending_worker_claim branch 344-379 observes cached advertised
  headroom; it is not the complete transactional claim predicate. _make_hold
  64-92 gives a card-specific diagnostic with 180-second validity. This slice
  accepts only that exact envelope, within the source's stricter 30-second TTL,
  and only to report its continued presence after >=600 seconds of conservative
  canonical inactivity. Every event/comment/update/run heartbeat/end resets that
  grace. No prose parsing or summary-derived worker selection is performed.
- routes/lanes.py:list_lanes 113-151 exposes pause/approval/cap/usage/running
  counts. Live lane gates remain admission refusals, not retired paths.
- routes/cards.py:get_card 1296-1392 includes direct prerequisite ID strings,
  full histories and actionability fence. Dependencies are not hydrated status
  dictionaries. Direction is dependent parent_id -> prerequisite child_id.
  add_dependency permits multi-card cycles; sql/001_initial_schema.sql's
  card_dependencies check prevents only self edges, with target foreign keys.
  Therefore absent targets cannot be manufactured from an owner-local omission;
  qualified multi-card cycles are a genuine current read-side equivalent.

## Guard and bounded-work contract

Ready reporting interprets only the exact pending_worker_claim diagnostic. A
read-only dataclass view masks that diagnostic to rerun ALL subsequent existing
refusals; it neither changes evidence nor releases admission. Unknown envelope
fields/codes/types/references/expiry are refused. Holds, spend, breaker,
dependencies, decisions, metadata, lease/current/live-run ownership, waits,
history completeness and source freshness remain independent fences.

Cycle reporting interprets only dependency gating for traversal, never a human
or unknown blocked custody. Block-kind checks are independent of unmet count:
sequential CP reads must not let zero unmet erase human ownership. All other
refusals apply at every node. Traversal captures every reachable nonterminal
branch before emitting a root-containing cycle. Bounds: 32 distinct nodes,
128 edges, one read per new target, plus unchanged CanonicalSources detail,
owner, elapsed and inventory budgets. Reverse reachability is linear, not
exponential path enumeration. Every captured node is revalidated after all
reads. Terminal nodes end traversal but still require qualified guarded reads.
Unknown unrelated branches discard an already observed positive cycle too.
GETs are sequential observations, explicitly not one atomic producer snapshot.

The caller MUST buffer the entire scan and discard ALL provisional findings on
any later inventory/detail/owner/elapsed/history qualification failure. This
module does not own or weaken current_scan's whole-acquisition publication gate.
Shared Aurora local-owner unavailability stays accepted; no local SQLite escape.
Generic same-episode atomic nudge remains refused.

## Precise source limitation requiring parent integration

CanonicalSources.detail compares the entire current GET card to the inventory
card. Actual admission_holds._make_hold regenerates observed_at, valid_until and
source_revision on each GET even without a durable card mutation. Real sequential
pending_worker_claim observations therefore normally fail equality before these
ready rules execute. The offline real-producer proof reproduces this refusal
through the actual authenticated core client; it is not classified as healthy.
A frozen equal-wire snapshot proves only the diagnostic consumer and transport.

The parent owns canonical_sources.py and must settle a narrow timed-diagnostic
qualification policy before advertising ready-worker support. Do NOT simply
ignore admission_hold equality, remove all admission guards, cache its authority,
or infer eligibility from /workers. This slice does not make that source change.
Until then current deployed ready-worker coverage remains unavailable, and the
new helper's partial capability is not an integrated production-support claim.

## Legacy path disposition (no blanket retirement)

- leftover_claim: CP lease/run custodians are live; do not reinterpret a leftover
  legacy SQLite claim as reclaim authority. Current rule refuses lease fields.
- pool_could_run: current CP claim/lane/identity routing is live; unavailable as
  the old local-pool reroute conclusion, not retired to satisfy old fixtures.
- free_slot: legacy local skip/capacity evidence cannot be inferred from workers;
  no automatic local dispatch or host-capacity exemption is supplied here.
- free_worker: old _allot_free_workers oldest-waiter algorithm conflicts with
  current claim routing. Advertised worker producers remain live. Only the
  weaker current diagnostic observation above is implemented.
- missing_parent / missing_awaited: owner-local or bounded omission means unknown.
  No global-absence, cross-board-replica or prose-awaited inference is implemented.
  Direct current dependencies/cycles remain live; neither whole rule is retired.

No new producer retirement is declared: the finite owned contract cannot prove
these live or globally unobservable paths producerless. Existing explicit
outcome/live-work, Board replica/rehome and SessionState-v2 retirements remain
unchanged. Each legacy label has a behavior/no-authority control showing that
metadata cannot reactivate its old inference or any non-GET operation. Original
fixture ports belong to the parent, not a no-finding rewrite in this slice.

## Verification and integration delivery

The new tests use existing authenticated loopback wire and actual canonical
source/core client, not removed helpers. They exercise precise diagnostic fields,
activity boundaries, independent guards, changed/foreign/malformed/missing
histories, cycle graph shapes, inclusive node/edge bounds, one-read-per-target,
late freshness refusal, root attribution and commands[]. A fresh isolated
interpreter proves import laziness without core. Real pure CP producer proof
runs outside plugin source, no DB/application/live calls; four real lane gate
controls retain their diagnostic codes. It also retains the timed GET equality
failure above. This is not a claim to have run PostgreSQL claim dispatch.

RED/GREEN and unchanged full canonical core/no-core results, complete raw failure
IDs, commands, exact head and hashes are delivered in the separate evidence
archive. Existing broad failures are retained, not skipped or claimed green.
The three-file implementation commit can be cherry-picked onto the parent's
recovered/integrated source; do not publish the recovery/merge ancestry wholesale.
## Newer committed CP source audit and unresolved owned contract

The authoritative newer available CP source is
3711f87ef7f672ed8036086fe16fd1a8ae6efb38 (2026-12-03 20:52 UTC).
It was recovered as a committed `git archive` from the local repository mirror's
origin/main, never from another owner's uncommitted tree. A shared-clone fetch
failed on an unrelated missing promisor blob; scoped archive recovery succeeded.
The earlier line references above remain explicitly the aef6f070 historical
baseline, NOT a claim that no newer producers exist. The exact newer audit is:

- routes/scheduler.py:24-107 adds live GET /v1/scheduler/eligibility,
  /v1/leases/eligibility and pressure aliases. The route uses a read-only
  repeatable-read transaction, explicit worker/capability envelopes and schema
  scheduler-pressure/v1; unsupported/incomplete/stale responses are not zero.
  _combine_template_evaluations:110-152 selects each card's best independent
  envelope (no capability-union fabrication) and conserves distinct counts.
- leases.py:scheduler_pressure:577-694 reads canonical running slots,
  maintenance/bootstrap/control/affinity/hold/budget/shared predicate exclusions,
  then emits per-card eligibility and ready_episode_age_seconds. It is a REAL
  eligibility-observation producer, not absent or retired. It explicitly grants
  no execution/admission credential. Claim inputs, scheduling competition and a
  future daemon poll/claim remain unobserved. Source 485-546 shares canonical
  predicate SQL; claim_cards starts at716. No /workers spare-slot arithmetic may
  substitute for this producer.
- routes/workers.py:list_workers:433 and existing maintenance/bootstrap GETs
  remain real. Worker controls/metadata and actual canonical running slots matter;
  advertised active_slots alone is insufficient. routes/lanes.py still owns live
  lane pause/approval/cap observations; concurrency caps now carry set-by/reason/
  expiry metadata, and admission_holds.py:205-260 observes expiry rather than
  retiring the producer.
- admission_holds.py:_make_hold:64-92 is unchanged; the pending branch moves to
  380-415 with identical timed envelope. The actual newer pure producer was also
  exercised offline through the real authenticated core client: equal snapshot
  gives one manual diagnostic; regenerated timestamps still correctly refuse
  canonical inventory/detail equality. Four actual lane-gate controls remain.
- routes/cards.py:get_card:1447-1542 retains qualified complete direct ID lists,
  run/event/comment histories and actionability fence. add_dependency:1715-1734
  now calls _insert_card_dependency_checked:652-703 under the DAG advisory lock
  (637-649), rejecting NEW cycles/self edges with409. This supersedes the earlier
  aef6f070 insertion behavior. Existing historical/migrated/corrupt bounded cycles
  are still readable diagnoses, not a claim that the current API creates them.
  Missing/foreign/unqualified targets remain unknown, not nonexistence.

UNRESOLVED: a full current ready-worker read-side port must acquire the live
scheduler-pressure producer with an explicit authorized worker/capability scope,
strict schema/freshness/completeness/row/time bounds, and retained per-card
source fences. Owner-session identity is not that worker scope. This slice does
not invent it, hide a raw-client forwarding shim in ready_sources.py, declare
this surviving producer retired, or claim that its weaker pending-only helper
finishes that contract. The parent was asked to settle this precise acquisition
scope/source-equality integration seam; no shared Aurora locality decision was
reopened. The bounded existing helper/cycle implementation and canonical logs
are delivered, but unresolved ready-source coverage must not be called complete.