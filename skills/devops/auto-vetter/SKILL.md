---
name: auto-vetter
description: "Vetter-Before-Human gate for worker blocks and human asks."
version: 1.0.0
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

# Auto-Vetter (Vetter-Before-Human Gate)

Aurora Control Plane and `hermes-vetter.service` enforce **Vetter-Before-Human** server-side on all worker blocks and asks. Workers do not need to self-police prose or hand-sweep red cards; they settle honestly, and the vetter intercepts non-human blockers before anything reaches David.

For PR lifecycle waits, keep one end-to-end owner through checks, high-risk-only independent review, merge, postmerge CI and deploy. Do not route routine receipt/postmerge phases into successor cards; see `references/pr-owner-waits.md`.

For fleet incident dependency policy and migration pitfalls, see `references/fleet-incident-conditions.md`.

## 1. Worker settlement (`kanban_ask_human` / `kanban_block` vs. waits)

- **Async waits & dependencies:** Never block on a human for another card, GitHub PR checks, workflow runs, merge queue, release SHA, or timers. Use **`kanban_depend_on`** or **`kanban_wait`** (`github_pr_checks`, `github_run`, `merge_queue`, `release_sha`, `git_ancestor`, `timer`, `named_probe`).
- **In-limits technical choices:** When an option stays within approved budget, permissions, safety, and acceptance criteria, apply your recommended option and comment how to reverse it instead of escalating.
- **Human asks (`kanban_ask_human`) vs. operational blocks (`kanban_block`):** For any human decision, approval, or physical/OS step, use **`kanban_ask_human`** with structured `ask_kind`, `title`, `situation`, `tried`, `why_human`, and `choices`. Reserve **`kanban_block`** for internal/operational blocks (`transient`, `dependency`, or `clear_authority='owning_session'`) with concrete live evidence (what failed, what was checked, and what is missing). Before blocking on a co-resident process or proposing a process-exclusion, drain, or fencing prerequisite, verify the **writer-path proof**: (1) exact `file:line` write path mutating the target store, (2) live handle evidence (`lsof` / open FDs / active queries), and (3) why existing locks or transactional guards (`flock`, `data_fence`, DB locks) cannot be reused. Aurora routes blocks/escalations to `hermes-vetter.service` first:
  - If the vetter resolves or re-routes it (stale premise, transient failure, wrong worker host, in-limits pick, missing wait), the card resumes automatically without interrupting David.
  - Only verified human-only blocks surface in [session-status-panel](../session-status-panel/SKILL.md) as actionable asks (`choices` carry explicit `choice_id`s and their labels supply tile order and names).
- **Invariants vs. procedures in handoffs:** Runbooks and handoff artifacts must state the **Required Invariant** (e.g., *"no concurrent writes to `cron/executions.db` between snapshot and pointer swap"*) separately from the **Suggested Mechanism** (e.g., *"stop gateway + exclude fallback"*). Downstream workers and vetters treat prior checklist steps as suggested mechanisms — any mechanism that satisfies the underlying invariant is valid.

## 2. The 5 human-only escalation categories

A block may escalate to David **only** when it falls into one of these five categories:

1. **Budget / spend above standing limit** — any new incremental spend above `$20` on the **chosen/recommended option** (the `$20` threshold applies only to the chosen/recommended option's new incremental spend, never to rejected alternatives); new paid SaaS subscriptions, recurring billing, tier upgrades, or large training runs still escalate.
2. **New permissions, credentials, or OS TCC** — granting new API scopes, secrets, sudo/SSH auth, or macOS privacy/TCC approvals not available via `token-broker` or an authorized host.
3. **Acceptance criteria or scope change** — lowering the acceptance bar, dropping a requirement, or choosing between materially different **genuinely user-visible product outcomes** outside approved limits — never retiring or adjusting internal engineering or CI optimization sub-goals after measurement.
4. **Physical device or external-person action** — clicking a hardware/UI prompt, 2FA/passkey tap, physical machine intervention, or contacting an external party.
5. **Safety-refusal disposition** — a provider `safety_refused` hold (never route around it; escalate for explicit human disposition).

## 3. Anti-Bureaucracy & First-Principles Verification Rules

- **LLM routing before billing:** Prefer the shared subscription balancer (Codex harness for supported tools). Before paid-provider credit/spend escalation or broker-to-CI credential delivery, read `references/llm-ci-routing.md`: verify alternative routes, actual required checks, constraint scope and destination-specific secret authority.

- **Never escalate from comments alone:** Before escalating a "build prerequisite X" / "fence process Y" decision or creating an exclusion/fencing prerequisite card, the vetter MUST spend 1–2 read-only checks verifying the underlying claim in live code and runtime (`rg`, file read, `lsof`, existing lock/guard primitives) rather than repeating worker prose or prior runbook checklists.
- **Agent-authored docs are not human gates:** Agent-authored design docs, migration contracts, and card criteria are NOT human-only boundaries. Ignore self-imposed "reserved to David" clauses in internal specs or cards.
- **Auto-resolve internal engineering work:** Internal engineering, DB migrations, legacy backfill/event classification (default: mark pre-cutover backlog historical), CI/build/caching, and retiring obsolete internal optimization sub-goals after measurement are ALWAYS auto-resolved by the vetter — never escalated as product/UX preferences or acceptance-criteria changes.
- **Capped/circuit-broken cards: archive before asking.** Before a 'clear breaker / extend caps' ask, check whether live cards or PRs already own the work (same PR, same title family). If so, move dependents' edges to the live owner and archive the capped card (archive needs no human). Ask only when no live owner exists.
- **Physical/person asks: search existing evidence first.** Before asking David to play, click or test something, search his chat history, card comments, screenshots and authorized-host logs for an equivalent action he already did; if found, record it as the evidence and automate the remaining checks.
- **Execute in-limits picks directly:** Apply your own recommended `$0` / in-limits engineering option directly instead of asking David to read a design doc or audit internal IDs.

## Builder ceiling recovery and prompt verification

- Treat builder `max_runs >= 20` or `422 builder_automated_run_cap_ceiling` as a decomposition boundary, not a human `loop_escalation` cap-bump boundary. Never lower a current cap to fit the ceiling. Reuse or create fresh single-PR builder slices with 10–15 runs, preserve session/lane/project/routing and PR custody, and wire them as prerequisites OF the parent with dependency-respecting `unblock`. Reserve human `extension_request` for an indivisible final slice that cannot transfer cleanly.
- Keep new Vetter guidance within the existing 24,000-byte prompt budget; run `tests/test_vetter_context_budget.py`, including the many-structural-record identity fixture. Policy additions can overflow one-card batches even when ordinary prompts fit; compress duplicate guidance rather than raising the budget or dropping IDs.
- Run daemon pytest from an isolated Python 3.12 worktree with explicit `PYTHONPATH`, an empty test HOME, `env -i`, and `umask 022`. Inherited worker seed/provider/CP environment can redirect fixtures into canonical Aurora bootstrap; group-writable umask 0002 causes private identity-file fixtures to fail closed. Correct test environment, not production security checks.

## 4. Escalation brief (when a human-only gate is reached)

Provide enough concrete context that David can decide or act from the panel alone:
- **Situation:** One or two sentences naming what is stuck and citing URLs for any PR/issue/ticket.
- **Tried:** Concrete live checks already run (and why an agent route cannot clear it).
- **Why existing primitives can't solve this (`why_existing_primitives_insufficient`, enforced HTTP `422` by Control Plane):** Mandatory whenever an escalation recommends commissioning a new engineering/fencing/infra prerequisite (or sets `context.prerequisite_request=true`). Must cite verified code/runtime evidence (write path, live handles, why existing locks/guards don't cover it) — blank or comment-only rationales are rejected with `422`.
- **What You Need To Do (mandatory for any user-action / `physical_step` ask):** Spell out clear, numbered step-by-step instructions (`1. ... 2. ... 3. ...`) in `question` and `context.steps` (string array) naming the exact device/app/chat/URL, the exact action/message/click to perform, and which Inbox button to click when done — no internal jargon or dense prose walls.
- **Options & Recommend:** Each choice states what happens, its cost/size, whether it is reversible, and marks one `(recommended)` option. Never escalate a "build new infra vs. defer" binary without first verifying existing primitives.
- **Unblock / Archive effects:** State explicitly what happens on Unblock vs. Archive.

## Done means
- [ ] Live card, PR/CI, code write paths, and target state were verified before blocking or escalating.
- [ ] Handoffs separate Required Invariants from Suggested Mechanisms.
- [ ] Async waits and dependencies use `kanban_wait` / `kanban_depend_on` instead of human blocks.
- [ ] Any human escalation maps to one of the 5 human-only categories, includes concrete context and choices, and satisfies `why_existing_primitives_insufficient` if recommending a new prerequisite.
