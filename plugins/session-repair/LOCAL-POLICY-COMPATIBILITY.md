# Local policy integration and acquisition boundaries

This integration preserves local policy separately from CP predicate evaluation.
Every finding is a read-only manual investigation with `fix.commands == []`.
Authenticated CP GETs are sequential statements, not an atomic snapshot and not
observation-to-mutation authority. The generic atomic nudge remains refused.

## Acquired current contracts

- `current_scan.unmatched_target_investigation`: retain the original four-hour
  waiter and one-hour independent target quiet limits. A default terminal CP
  predicate remains unmatched on ready/triage/scheduled targets. A qualified
  manual stall investigation is not `condition_met`. Preserve the original
  future 86400-second waiter backstop. A current future target clock paces the
  target; an overdue clock or a qualified empty wait projection does not prove
  activity. An empty structural wait list on a scheduled target is a visible
  refusal for that card, not an invented wait or a failed acquisition. Missing
  histories, foreign identities, malformed episodes and read failures still
  invalidate every finding in the acquisition.
- `current_scan.local_checkpoint_investigation`: exact generic deploy episodes
  preserve the original short opaque-target observation limit of two hours,
  strict future deadline, URL distinction and due-now boundary. Generic CI and
  deploy checkpoints may be manually investigated at due-now or 600 seconds
  overdue after 2700 seconds quiet, without claiming producer completion.
  Existing qualified module backstop findings keep their original shape.
  Rich Git/probe refinements retain `producer_rules` semantics.
- Both adapters retain source scope/completeness/freshness, full history,
  holds, budget, breaker, admission, dependency, authority metadata, decision,
  worker/lease, residual-running and episode fences. No dependent execution is
  admitted by the adapters. The separately guarded dependency-held manual
  condition path remains distinct.

## Policy retained but not acquired

`checkpoint_pacing` is a pure machine-checked policy reducer. Its complete shape
keeps owner note, independent rationale, explicit batch declaration and window
state/observed_at separate. Exact original 2h/8h/24h caps, due-now boundary,
900-second observation freshness, URL/clock-only/rationale negatives are tested.
Pure reducer success is NOT current-wire coverage or producer-health evidence.

The following narrow capabilities remain `unavailable`, never retired:

- `BS-long-wait:batch-declaration`: CP structural_state wait requests and the
  state_projection waiting row do not acquire legacy
  `scheduled.payload.clock_only` plus `awaiting.why`. A timer or `wait.note`
  cannot establish that declaration. Eight-hour policy is retained, not waived.
- `BS-long-wait:deploy-window-observation`: no qualified
  `awaiting.deploy_window.state/observed_at` plus rationale acquisition.
  `wait.created_at` is not `observed_at`. Twenty-four-hour policy is retained.
- `BS-long-wait:local-ci-rationale`: typed `wait.note`/`schedule_reason` is not
  independent `awaiting.why` or an exact external `not_resolvable` observation.
  The existing typed future-deadline pacing observation is not equivalent to
  the historical local-CI rationale exception.
- `BS-long-wait:legacy-prose-target`: no current acquisition of
  `scan.wait_producer/_core_wait.wait_state/waiting_on/waiting_since` proves an
  identity inferred from prose or an opaque script. Current explicit typed
  targets remain supported independently.
- `BS-long-wait:resource-target`: the live local
  `hermes_cli.kanban_wait_info.LIVE_PRODUCER_KINDS/next_actor` resource producer
  has no corresponding qualified CP resource-kind/target/probe acquisition.
  Resource production is not retired and a timer is not a resource observation.

Original tests for these premises retain exact source/assertions and parameter
IDs in the delivered evidence's pending-acquisition manifest. Their executable
replacements assert the exact old pure policy when representable and the closed
no-I/O/no-write/no-authority refusal. Passing replacements do not restore those
historical live positive contracts. Existing external-result, semantic progress,
worker eligibility, subscription and legacy receipt/link acquisitions remain
separately unavailable as documented in their capability reasons. The #814
chat-closeout retirements remain limited to their already-settled exact paths.

## Tests

`tests/test_current_local_policy.py` exercises authenticated current-wire age
boundaries, future clocks, default/explicit predicate separation, both-card
custody guards, whole-acquisition positive-prefix discard, combined/default-rule
scheduled-target handling, due-now/600s boundaries, closed capability refusal and
pure policy shape/bounds. The retained original mixed test functions exercise
current-wire equivalents or explicitly documented non-equivalent contracts.
The full canonical core and no-core results belong to the exact-head evidence
manifest, not this source document. Parent owns independent review, advancing
main/deletion integration, hosted CI and publication; this is not deployment.
