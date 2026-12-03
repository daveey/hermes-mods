# Rich producer compatibility slice

This is local source delivery, not publication or a complete repair release.
Only `producer_rules.py`, this document and `tests/test_current_rich_producers.py`
are owned here. No `producer_sources.py` is needed: the existing bounded
`CanonicalSources.detail(card_id)` is the only required narrow read adapter.
The integration owner must wire `diagnose`; this slice does not modify
`current_scan`, `canonical_sources`, legacy rules, shared fixtures or mixed tests.

## Pins and source audit

Recovered source: `61ee0ee069bb849d0c9621c3d89c5a2cae8de3b1` from the exact
hash-verified old-card source bundle. Integration context merges public mods main
`ea8c271f` and retains permanent deletion of coach, ask-gate, lanes, orchestrator,
risk-log and fast-rate-limit-fallback. The retired SessionState support fixture
stays deleted. No retired plugin is restored by this slice.

Public core: `1e58fa714a3e636bf6188e84c94cccf7ef845865`, Python 3.14.9.
CP source contract: `aef6f070535aea72c87715452c3e673248015596`, matching the
recovered current-source adapter's audited protocol. This is a source pin, not a
claim about deployed CP version or producer availability on a live service.

Audited original `scan.py`: `healthy_future_park`, `_healthy_park_receipt`,
`healthy_widened_ci_wait`, `healthy_producer_card`, `healthy_live_producer`,
`bounded_rollout_observation`, `bounded_local_ci_observation`, `rule_long_wait`.
Audited original suites: healthy_producer, rollout_conditions, completion_grace,
evidence_boundaries and pending_obligations. They remain unchanged.

Current contracts: CP `structural_state.py` wait specs (354-477),
`normalize_wait_payload` target/predicate assembly, `_project_wait_metadata`,
`create_card_wait`, `evaluate_card_state_predicate`,
`satisfy_card_state_waits_for_target`, `satisfy_card_waits`; `state_projection.py`
waiting rows; `leases.py:wake_due_scheduled_cards`; `producer_wake.py`.
Core has no `kanban_continuation` or external watcher receipt producer at this
pin. Repository searches found no current writer of `ci_wait_widened`,
`wake_check_alive` or legacy health `external_watch` events. CP compatibility
metadata can still contain those names; storing data is not a receipt producer.

## Finite mapping

`CAPABILITIES['BS-long-wait']` is always `partial`, with exact per-contract
status/reason entries. A source-qualified negative observation is not the same
as unavailable rich semantics. Never turn an unsupported predicate into healthy
producer or failed-producer evidence.

| Original contract | Status | Exact current behavior / boundary |
| --- | --- | --- |
| healthy_future_park legacy health exemption | retired | Legacy park/health writer absent; saved receipt has no authority. A current typed future deadline supplies pacing only. |
| _healthy_park_receipt shell/alive/watch receipt | retired | No current matching receipt writer. Never execute shell, infer receipt schema, or consume a saved receipt as health. |
| healthy_widened_ci_wait | retired | Same-head aggregate widening writer absent. Completed component does not establish aggregate completion. |
| healthy_live_producer external_watch branch | retired | No current GitHub/shell health receipt writer. Typed GitHub waits remain real and are handled separately below. |
| terminal_run_reserved / _reserved_for | retired | Continuation reservation writer absent; worker affinity is not a terminal-run reservation. Saved reservation metadata remains refused. |
| healthy_producer_card / healthy_live_producer card branch | partial | Independently read current typed target. Exact running run/card identity, worker, lease and heartbeat can explain a still-unmatched condition. A future exact typed clock park explains pacing, not health. |
| bounded_rollout_observation | partial | Typed deploy target, deadline and note are real. Future backstop yields no stall. Legacy opaque/batch/deploy_window annotations are not newly synthesized or allowlisted. |
| bounded_local_ci_observation | partial | Typed CI target/deadline provides pacing; local job state stays unobserved. |
| typed ci/deploy/github_run/github_pr_checks/merge_queue/release_sha/git_ancestor/named_probe | partial | Validate actual target fields, episode event, history and metadata. At 30 min overdue plus 45 min silence report producer_backstop_overdue, producer_state=unobserved. No deadline-as-completion. |
| current git_ancestor branch | partial | Actual branch predicate is retained as target refinement; ancestry remains unobserved. |
| card/card_state until/from/default predicate | supported read semantics | Use exact current level predicate. Nonempty until wins over from. From means current status outside the list, not a transition. Default includes done/archived/cancelled. |
| independently observed matching card predicate | partial | Manual card_condition_observed after 600 s since latest waiter/target activity, wait creation and terminal completion (when terminal). Matching running/wait-owned target is refused. Never satisfy/wake. |
| shell/wake_check/arbitrary rich predicate or probe arguments | unavailable | No qualified independent condition observation; no execution, guessed schema, shell receipt or negative finding. |
| remote producer completion / CI aggregate health | unavailable | Canonical card GET has no independently qualified remote completion observation. Generic satisfy API is caller assertion, not remote evidence. |
| dependency/hold/reservation protected diagnosis | unavailable or retired reservation | No bypass of canonical dependencies/holds/budget/breaker/admission/authority metadata. Receipt age never grants exemption. |
| canonical age reassessment / replica authority | retired outside slice | Existing retired refusal remains unchanged; no new receipt route. |
| rule_long_wait | partial | Only above read observations; every emitted fix has commands=[]. |

## Read and custody fences

API: `diagnose(e, source, wanted, now, *, clock=None) -> (findings, refusal)`.
Finding dictionaries use lazily loaded `current_scan.finding`; timestamps,
chronology and shared refusal logic are reused without importing legacy scan or
creating a load cycle. Selection without BS-long-wait performs no source reads.

`source` must be a still-open, complete qualified `CanonicalSources` acquisition;
no client facade, backend import, generic SQL or production source is opened.
Target reads consume its existing detail/deadline/owner budgets. The integrator
must discard all accumulated findings if any later acquisition fails, and run
the scanner's final freshness fence. This module is not a replacement for that
whole-scan qualification protocol. Sequential GETs are not repeatable-read or
atomic authority.

For richer typed metadata, validate only the actual structural projection and
its exact agreement with the wait before passing a projection-only immutable
view to the shared refusal helper. Unknown keys, stop/spend/reservation metadata,
human decisions, active execution, dependencies, holds and admission remain
refusals. No unknown authority metadata is stripped. Recheck waiter and target
freshness after an independent read; preserve clock rollback refusal.

Typed producer identity is carried by target_card_id/repo/run/SHA/probe fields.
The generic target label is optional except CI/deploy; direct typed producers
can omit it, and a card label need not equal target_card_id. Match the actual
conditional metadata summary without normalizing a label into authority.

Exactly one current waiting row is required: metadata.wait is merely a primary
summary, not proof of fan-in completion. Missing/foreign/stale/changed target or
incomplete history is unavailable, never absence or completion. Exact event ID,
wait ID, kind, target fields and deadline must agree; newer admission or lease
refuses the episode. Retired receipt events after the park are unsupported
semantics, not a healthy/negative observation. Historical receipts before the
current episode confer no authority.

PostgreSQL JSON timestamp output can elide trailing fractional zeroes while
Python event JSON uses six digits. Compare validated timezone-qualified instants,
not timestamp string bytes; preserve None versus present and all other episode
identity checks. Real disposable producer replay exposed this mismatch; its
initial failure is retained, and new regressions cover both formatting directions.
The existing unowned `current_scan.card_state_wait` still compares deadline bytes;
its integration owner should evaluate that separate seam rather than copying
this slice over their file.

## Verification and integration obligations

New tests cover every retired receipt path by name, each real typed producer
kind, exact card until/from/default precedence, producer run/clock custody,
completion/activity grace, unsupported rich semantics and every authority fence.
They use the existing authenticated loopback GET reader boundary, not a legacy
store fixture. No-core retirement/load tests execute without core; genuine
core-client tests retain the repository's recognized core skip contract.

A separate disposable PostgreSQL 17 cluster and pinned CP app exercise actual
POST wait producers, exact authenticated core-client GET acquisition and this
module. Zero-offset reads and a diagnostic clock advanced by two hours test
pacing/backstop observations without editing producer rows or waiting hours.
Readback must prove every typed row remains waiting. This is simulated elapsed
time over real producer records, not a claim about live elapsed behavior.

Retain RED, intermediate invalid-fixture failures, real-producer failure and
GREEN separately. Run both unchanged canonical repair core/no-core selections
on the immutable final commit with isolated absolute HOME and dead production CP
aliases; retain every unowned failure. Passing owned tests is not all-green
plugin acceptance. Parent owns final fixture integration, original tests, review,
CI and publication. No push, PR, deployment, live product read, restart, hold
release, automatic wake/satisfy or spend is authorized by this deliverable.
