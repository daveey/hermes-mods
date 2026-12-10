# Escalation preflight: live ownership and existing human evidence

Required invariant: never request a cap extension for a redundant wrapper or repeat an already-completed equivalent human action. Preserve safety refusals, explicit user restrictions, authorization boundaries and unfinished acceptance criteria. Discovery candidates are hints, not authority to mutate or accept work.

## Verify ownership before cap / circuit-breaker asks

Search authorized same-owner/lane cards, same PR references, title families and dependency targets. Read live status and acceptance/deliverable scope, not just matching text. A similarly named card is not necessarily a replacement.

For a verified replacement, use guarded APIs with version checks where supported:
1. Add replacement dependency edges for every affected dependent BEFORE removing old edges. Reject cycles and unrelated replacements; do not weaken remaining acceptance.
2. Read back the full affected graph, then remove obsolete edges and read back again.
3. Archive the redundant capped wrapper without resetting caps or breaker counters. Read back its archived state. Complete from evidence only when its own full acceptance is already fulfilled.

Archive is available without human cap-raise approval. A refused cap override is not a reason to ask for a cap raise when an existing owner can finish the work. If replacement or graph checks fail, retain the old edges and resolve the operational fault; do not claim auto-resolution.

Ask for extension only after verifying no live equivalent owner exists AND extension is the only path to a user-visible outcome. In-limits engineering decomposition is not a human decision.

## Verify prior action before physical / external-person asks

Search original owner messages (session history / chat_history_lookup), card comments and attachments, screenshots and server/adapter logs on authorized hosts. Page older history when recent windows are incomplete. Never broaden access beyond existing authorization.

Read originals and verify completed action, target, version and time meet the actual requirement. Requests, future plans, negated actions and evidence from another target/version are not completed equivalents. Screenshot descriptions alone are not screenshot inspection.

If equivalent action exists, comment the concrete source references and why they satisfy that action, then guarded-unblock the remaining automated work and read back the result. Do not ask the person to repeat it; do not complete unfinished acceptance. If the evidence does not match, record the specific mismatch and escalate the genuine human-only need normally.

## Migrated caller wire contract

On every agent-originated human escalation, including kanban_ask_human, POST /v1/cards/{id}/escalate-human and human POST /v1/leases/{run_id}/block, copy and preserve caller context and set context.escalation_preflight_version=1. Never retry a rejected migrated request through a legacy body or remove reviews/version fields. Operational non-human blocks keep their existing behavior.

Handle these exact HTTP 409 codes as discovery work, not lease loss or transient transport retry:

- escalation_live_owner_review_required: inspect every candidate and affected dependencies. Resolve a verified equivalent owner as above; otherwise context.candidate_reviews[ref] records its verified concrete mismatch.
- escalation_live_owner_search_required: bounded discovery exceeded 500 cards or 100 candidates. Perform the full authorized ownership/dependency search; context.owner_search_review records scope and concrete mismatch findings. Review returned candidates separately. Truncation is not absence.
- escalation_prior_evidence_review_required: inspect original candidate messages/comments. Record equivalent evidence and unblock; otherwise context.candidate_reviews[ref] records the verified mismatch.
- escalation_prior_evidence_search_required: search older authorized history; context.history_search_review records scope, evidence and concrete negative findings. Candidate reviews do not cover omitted history.

Each review must have at least 20 characters of factual findings, not padding or an invented assertion. Retain v1 and prior context when retrying a genuine unmatched request. Do not blindly acknowledge candidates to bypass discovery. Override short triage/no-history limits for this required authorized investigation, not safety/permission limits.

Keep exception/log strings code-only; consume bounded allowlisted structured hints explicitly. Server free-form messages can contain private request content. Never copy raw error bodies into durable notes.

## Verification and rollout boundary

Exercise both redundant-owner edge-move/archive and completed-action evidence/unblock replays without emitting an ask. Negative controls must still escalate when no equivalent owner/evidence exists. Include unrelated title/PR scope, future/negated/wrong-version evidence, truncated discovery, stale graph versions and human /block downgrade controls.

Separate source merge, deployed caller opt-in and default enforcement. Keep legacy compatibility during Expand/Migrate; default Contract enforcement requires verified full-fleet caller migration, not a merged PR or one canary. Do not claim live rollout from source-only tests.
