# Escalation preflight v1 (CP Expand)

## Required Invariant

Do not reset caps for redundant wrappers or repeat completed human actions.
Returned candidate hints and title/PR similarity are discovery leads, not
identity, equivalence, authorization or proof of acceptance. Preserve genuine
human decisions, explicit restrictions, `safety_refused` holds and production
presence/drain/request/generation/maintenance controls. Never route around a
provider safety refusal. A genuine unmatched case still escalates.

Before cap/extension asks inspect live cards, PR custody and dependency targets
in the authorized owner/lane scope. Before physical/external-person asks search
original owner messages, comments, attachments/screenshots and authorized logs.
Discovery overrides short triage/no-history tool budgets, not authorization.
Do not stop at a truncated result. Page older sources as needed.

## Suggested Mechanism: tool-capable reviewer

1. Read the actual current card, candidate owner/PR and dependent cards; inspect
   acceptance and unfinished deliverables. Do not mutate from a stale comment.
2. For verified redundant work, use existing guarded APIs: add replacement edges BEFORE removing old edges;
   read back the graph to verify no dependency was lost. Preserve independent
   dependencies and avoid cycles/self-edges. If addition or readback fails, stop;
   do not remove old edges or archive. Then remove old edges, verify again,
   guarded archive the redundant wrapper and read back its archived status.
   Archive is not a cap override: never reset caps. Incomplete/partial ownership
   is a concrete mismatch, not authority to archive or mark acceptance complete.
3. For equivalent human evidence, verify completed action, target, version and time
   against current acceptance. Reject requests, negations and future plans.
   Record a minimal evidence reference, what it proves and remaining automated checks
   in a guarded comment. Read back that exact comment before guarded unblock;
   read back status/dependencies afterward. Do not copy raw private history into
   public repos or claim unfinished acceptance complete. A changed target/version,
   expired evidence or only a plan is not equivalent.
4. If still genuinely human-only, send `context.escalation_preflight_version=1`
   on escalation/human lease-block calls, preserving all existing context. If the
   adapter cannot represent it, surface that precise adapter gap to the existing
   integration owner; never silently claim v1 delivery. No invented evidence,
   no blind transport retry, no legacy retry or human-block422 downgrade.

### escalation_live_owner_review_required

HTTP409: inspect each returned live candidate and its PR/dependency ownership.
Resolve verified equivalence with the edge/archive sequence above, with no human ask.
Otherwise set `context.candidate_reviews[ref]` to actual concrete mismatch findings.
A candidate reference must match the returned reference exactly. Re-read before
mutation; a candidate that ended or changed custody needs fresh adjudication.

### escalation_live_owner_search_required

HTTP409: discovery exceeded the bounded owner scan (500 cards/100 candidates).
Finish the authorized ownership/dependency inventory; set
`context.owner_search_review` to search scope, pagination and concrete findings.
Truncation is not absence. Separately inspect returned candidates and retain
`context.candidate_reviews[ref]`; a global search statement does not review them.

### escalation_prior_evidence_review_required

HTTP409: fetch original candidate messages/comments/attachments/logs, not merely
snippets. Equivalent evidence follows comment/readback/unblock above. Otherwise
set `context.candidate_reviews[ref]` to concrete target/version/time/action
mismatches. Absence of a screenshot alone does not negate equivalent log evidence.

### escalation_prior_evidence_search_required

HTTP409: older authorized history remains outside the bounded discovery window.
Search it and set `context.history_search_review` to scope, sources and concrete
negative findings. Candidate reviews do not account for omitted history. If an
original cannot be accessed, state that limitation rather than inventing a review.

Every required review contains at least 20 characters of actual findings, not
padding or an unverified "none found". Retain v1 and prior context/reviews when
retrying a justified unmatched ask. If new candidates arrive, inspect them too.
All four codes are actionable nontransient conflicts, not lease revocation.

## Historical regression fixtures (retain both)

- `t_29cb607f43e74c98`: capped custody-monitor wrapper already had live
  implementation/landing owners. Verify the current landing owner, redirect
  dependents to that owner with replacement edges first, read back, then archive
  wrapper. Expected: no human ask and no cap reset; remaining live owner still
  owns delivery. If no equivalent owner exists, extension can remain genuine.
- `t_ebd92e9a5f234c9e`: reference-demo ask repeated an already performed client
  session. Verify original completed-action evidence, current target/version/time,
  comment its reference and unblock automated checks. Expected: no repeated human
  action and no premature completion. A future plan/negation or incompatible
  version remains a genuine mismatch and may justify a human ask.

These are acceptance replay scenarios, not permission to mutate the historical
production cards again. CP owns the real guarded API replay fixtures; daemon owns
client/prompt integration tests. This skill's tests guard documentation presence
and separation of the four outcomes, not LLM behavior or live CP effects.

## Migration boundary and delivery evidence

CP698 Expand is already merged; consume its contract, do not duplicate it.
The tool-capable daemon reviewer and `escalate_human` support explicit v1. Ordinary
finish reporting and frozen settlement replay intentionally preserve the caller's
original context/version; they are not tool-capable reviewers. Do not rewrite a
rejected frozen intent, mark it accepted, or opt it in by default. Core/native
adapters require separate version-aware migration. Keep default enforcement
(the later Contract phase) deferred until full-fleet migration evidence exists.

Read back installed and actually selected caller code on hub, pool and macOS,
verify v1 payload construction and all four-code handling, skill resolution and
fresh live health. Reuse existing native rollout receipts, verify current state,
and do not restart just to manufacture evidence. Enrollment-held/retired or
unknown hosts remain explicitly unmigrated with their holds intact. A merged
source, staged package or sync exit alone is not activation proof. No post-deploy
soak blocker; report consumer gaps and retain parent acceptance authority.
