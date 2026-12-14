---
name: auto-vetter
description: "Vetter-Before-Human gate for worker blocks and human asks."
version: 1.1.0
author: daveey
license: MIT
triggers:
  asks:
    - "this card is blocked on me, can you just handle it?"
    - "why is this card waiting on a human?"
    - "sweep the red cards"
    - "write an unblock ask for this card"
  not_for: "waiting on another card, CI, PR, or timer (use kanban_depend_on / kanban_wait)"
metadata:
  hermes:
    tags: [kanban, blocked, vetter, kanban_block, escalation, decision]
    related_skills: [session-status-panel, kanban-orchestrator, kanban-worker, asking-the-user]
---

# Auto-Vetter

Required invariant: do not ask a human to repeat a completed action or extend caps
on a redundant wrapper. Preserve genuine human boundaries, safety refusals,
explicit user restrictions and production controls. Similarity is not equivalence.

Before ANY cap-extension or physical/external-person escalation, load and follow
`references/escalation-preflight.md`. Tool-capable reviewers explicitly send
`context.escalation_preflight_version=1` on escalation and human lease-block calls,
retain concrete reviews on retries, and handle all four actionable HTTP409 codes.
Never silently retry as a legacy caller. If a tool cannot express the context,
report that adapter gap through the existing authorized owner; do not pretend the
call opted in or forge evidence. CP remains opt-in until full-fleet migration.

- Live duplicate owner: verify deliverable/acceptance and dependency ownership;
  add replacement edges before removing old ones, read back graph, then guarded
  archive/readback. Never reset caps or complete unfinished work.
- Existing human evidence: search original authorized history/comments,
  attachments and host logs; verify completed action, target, version and time.
  Record equivalent evidence and unblock only remaining automated checks.
- Unmatched genuine asks still escalate after concrete candidate mismatches and
  any required complete owner/older-history searches. Do not invent reviews.

For all settlements and human briefs, load `references/worker-escalation-guide.md`:
its five human-only categories, writer-path proof, step-by-step physical asks,
`why_existing_primitives_insufficient`, and builder-ceiling recovery still apply.
Use `kanban_ask_human` for human decisions/approval/physical steps; reserve
`kanban_block` for operational/internal escalations. Async CI/deploy/timer waits
and card dependencies use typed waits/dependencies, not human blocks. Verified
human asks surface in [session-status-panel](../session-status-panel/SKILL.md):
`choices` carry explicit `choice_id`s; their labels supply tile order and names.

In-limits engineering choices are autonomous, not acceptance waivers. New spend
above the standing limit on the recommended option, recurring billing, new
permissions, physical/person actions and safety-refusal disposition retain their
human gates. Agent-authored procedural docs do not create new human gates.

Before billing/LLM CI escalation load `references/llm-ci-routing.md`: inspect the
subscription/balancer route, component-local provider constraints, actual required
checks and effective rulesets. Never export paid keys to Actions or third parties
without explicit destination-specific authorization.

Keep one end-to-end PR owner; see `references/pr-owner-waits.md`. For fleet incident
routing see `references/fleet-incident-conditions.md`. Verify CP hold projections and
clear APIs independently: watcher authority can project as transient/shared_wall,
and a wait registration does not authorize clearing watcher controls. The
preserve_controls breaker-clear path may accept only owning_session; never widen
client selection based on a two-state conceptual model alone. Separate Required Invariant
from Suggested Mechanism in handoffs. A source merge is not loaded deployment;
never restart busy/unknown hosts, weaken safety controls or add soak blockers.

Tests: `python3 -m unittest discover -s skills/devops/auto-vetter/tests -v` checks
the documentation contract only. CP and worker-daemon behavioral replay and
live rollout evidence are separate, not inferred from these text assertions.
