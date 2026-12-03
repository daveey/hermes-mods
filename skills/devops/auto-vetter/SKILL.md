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

## 1. Worker settlement (`kanban_block` vs. waits)

- **Async waits & dependencies:** Never block on a human for another card, GitHub PR checks, workflow runs, merge queue, release SHA, or timers. Use **`kanban_depend_on`** or **`kanban_wait`** (`github_pr_checks`, `github_run`, `merge_queue`, `release_sha`, `git_ancestor`, `timer`, `named_probe`).
- **In-limits technical choices:** When an option stays within approved budget, permissions, safety, and acceptance criteria, apply your recommended option and comment how to reverse it instead of escalating.
- **Blocked work (`kanban_block`):** When a worker cannot proceed, call `kanban_block` with concrete live evidence (what failed, what was checked, and what is missing). Aurora routes the block to `hermes-vetter.service` first:
  - If the vetter resolves or re-routes it (stale premise, transient failure, wrong worker host, in-limits pick, missing wait), the card resumes automatically without interrupting David.
  - Only verified human-only blocks surface in [session-status-panel](../session-status-panel/SKILL.md) as actionable asks (`choices` carry explicit `choice_id`s and their labels supply tile order and names).

## 2. The 5 human-only escalation categories

A block may escalate to David **only** when it falls into one of these five categories:

1. **Budget / spend above standing limit** — any new incremental spend above `$20` on the **chosen/recommended option** (the `$20` threshold applies only to the chosen/recommended option's new incremental spend, never to rejected alternatives); new paid SaaS subscriptions, recurring billing, tier upgrades, or large training runs still escalate.
2. **New permissions, credentials, or OS TCC** — granting new API scopes, secrets, sudo/SSH auth, or macOS privacy/TCC approvals not available via `token-broker` or an authorized host.
3. **Acceptance criteria or scope change** — lowering the acceptance bar, dropping a requirement, or choosing between materially different **genuinely user-visible product outcomes** outside approved limits — never retiring or adjusting internal engineering or CI optimization sub-goals after measurement.
4. **Physical device or external-person action** — clicking a hardware/UI prompt, 2FA/passkey tap, physical machine intervention, or contacting an external party.
5. **Safety-refusal disposition** — a provider `safety_refused` hold (never route around it; escalate for explicit human disposition).

## 3. Anti-Bureaucracy Rule

- **Agent-authored docs are not human gates:** Agent-authored design docs, migration contracts, and card criteria are NOT human-only boundaries. Ignore self-imposed "reserved to David" clauses in internal specs or cards.
- **Auto-resolve internal engineering work:** Internal engineering, DB migrations, legacy backfill/event classification (default: mark pre-cutover backlog historical), CI/build/caching, and retiring obsolete internal optimization sub-goals after measurement are ALWAYS auto-resolved by the vetter — never escalated as product/UX preferences or acceptance-criteria changes.
- **Execute in-limits picks directly:** Apply your own recommended `$0` / in-limits engineering option directly instead of asking David to read a design doc or audit internal IDs.

## 4. Escalation brief (when a human-only gate is reached)

Provide enough concrete context that David can decide or act from the panel alone:
- **Situation:** One or two sentences naming what is stuck and citing URLs for any PR/issue/ticket.
- **Tried:** Concrete live checks already run (and why an agent route cannot clear it).
- **What You Need To Do (mandatory for any user-action / `physical_step` ask):** Spell out clear, numbered step-by-step instructions (`1. ... 2. ... 3. ...`) in `question` and `context.steps` (string array) naming the exact device/app/chat/URL, the exact action/message/click to perform, and which Inbox button to click when done — no internal jargon or dense prose walls.
- **Options & Recommend:** Each choice states what happens, its cost/size, whether it is reversible, and marks one `(recommended)` option.
- **Unblock / Archive effects:** State explicitly what happens on Unblock vs. Archive.

## Done means
- [ ] Live card, PR/CI, and target state were verified before blocking or escalating.
- [ ] Async waits and dependencies use `kanban_wait` / `kanban_depend_on` instead of human blocks.
- [ ] Any human escalation maps to one of the 5 human-only categories and includes concrete context and choices.
