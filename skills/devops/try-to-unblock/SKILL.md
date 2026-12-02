---
name: try-to-unblock
description: "Use when a card seems to need David. Try agent fixes first."
version: 2.0.0
author: daveey
license: MIT
triggers:
  asks:
    - "this card is blocked on me, can you just handle it?"
    - "get all the cards here unblocked using your best judgement"
    - "why is this waiting on me?"
  not_for: "writing the ask once escalation is certain (use generate-unblock-card); waiting on another card, CI, PR, or timer (use kanban_depend_on / kanban_wait)"
metadata:
  hermes:
    tags: [kanban, blocked, kanban_ask_human, unblock, escalation, decision]
    related_skills: [generate-unblock-card, kanban-orchestrator, kanban-worker, asking-the-user]
---

# Try to unblock it yourself first

A blocked card costs David attention every time a summary renders it. The bar for escalating is **certainty**: if you are not sure David is needed, he is not — apply your best recommendation within approved limits and comment how to reverse it.

Run this before calling `kanban_ask_human`, publishing an `action_request`, relaying a blocked card in a summary, or saying something "needs David".

## 1. Restate the blocker & verify live state

1. **One concrete sentence:** *"The card cannot finish because ___."* Name the exact missing credential, physical click, spend/permission/acceptance change, or external person. Unclear work is a replan, not a human block.
2. **Verify live (never from memory):** Check the card's newest comments/runs, linked PR/CI status, active holds/waits, and target process/host state. Many stale asks are already answered, merged, or superseded by a newer run.
3. **Timeout, quota, or offline worker is NOT human-only:** Transient delivery, quota exhaustion, or lease expiry belongs to automated recovery or `kanban_wait`, never a human ask.
4. **Never duplicate an open ask:** If an open ask already covers this blocker, point to it instead of filing a second one. If an active owning session holds authority to renew/release within existing limits, route to that owner via `cross_session`.

## 2. Walk the self-unblock ladder (stop at the first rung that works)

| Rung | Check | Action |
|---|---|---|
| **a. Standing approval** | Covered by `AGENTS.md`, memory, or David's prior instruction (e.g. green-CI merge gate, reversible fixes, standing <$20 compute)? | Apply it; cite the rule in `kanban_comment`. |
| **a2. Inside an approved goal** | Sub-plan, prerequisite card, or next build phase within the approved goal's budget, permissions, safety, and acceptance? | Get an independent review if needed, file/link prerequisites with `kanban_depend_on`, and continue. Only a Stop recommendation or limit change escalates. |
| **b. In-limits agent pick** | Choice between viable technical options with no new spend, permission, external person, irreversible risk, or lowered acceptance? | Pick your recommended option, execute it, and comment how to reverse. |
| **c. Existing access route** | Capability missing only on this worker while available via token-broker, SSH host, or Desktop gateway (`cross_session(action="list")`)? | Use the sanctioned route to gather evidence or execute within scope. |
| **d. Alternative route** | Another host, fixture, or read-only check achieves the same acceptance? *(Never route around a provider `safety_refused` hold — escalate safety refusals at rung g.)* | Replan on the card and continue. |
| **e. External / async wait** | Waiting on another card, GitHub PR checks, workflow run, merge queue, release SHA, or timer? | Call **`kanban_depend_on`** (card dependency) or **`kanban_wait`** (`github_pr_checks`, `github_run`, `merge_queue`, `release_sha`, `git_ancestor`, `timer`, `named_probe`). **Never block on David for waits.** |
| **f. Live interactive handoff** | Needs David's hands right now in an active chat only for a TTY password/2FA or dialog click? | Use `run_in_user_terminal` / `remote_approve_dialog` (`asking-the-user`) instead of parking a card. |
| **g. True human-only gate** | Requires lowering acceptance criteria, spending above budget, granting new permissions/TCC, physical device action, or safety-refusal disposition? | Escalate via **`generate-unblock-card`** using **`kanban_ask_human`**. |

### Bounded repeat attempts (orchestrator/creator owns, not David)
Renewing a spent attempt counter stays at rung a2/b (never a David ask) when ALL hold: (1) same action class David already approved, (2) cumulative spend stays within the approved <$20 envelope, (3) time-bounded and reversible with cleanup verified, (4) no new OS/TCC/credential/acceptance change, and (5) non-destructive. Stop repeating after 3 identical failures with no new fix and replan first.

## 3. Execute & verify disposition

- **Resolved at rung a–f:** Execute the fix, wait (`kanban_wait` / `kanban_depend_on`), or owner release (`hermes kanban release <id> --runs <n> --note '<goal>' --json`). Comment once (`try-to-unblock: resolved at rung <x>: <action>; reverse: <how>`), retitle any resolved question-titled card to the work it now owns, and read back card state to verify.
- **Reached rung g:** Load **`generate-unblock-card`** and call **`kanban_ask_human`** with structured fields (`ask_kind`, `title`, `situation`, `tried`, `why_human`, `recommended_choice_id`, `unblock_effect`, `archive_effect`, `choices` with `choice_action`, `context`). Never ask David to type `release <id>` or card IDs in chat.
- **When David already answered:** Re-read live card status (`hermes kanban why <id>`) before acting so you never overwrite a newer archive or disposition.

## Done means
- [ ] Live card, PR/CI, and target state were checked before acting.
- [ ] Waits/dependencies moved to `kanban_wait` / `kanban_depend_on` rather than human blocks.
- [ ] Card readback confirms the final state (resumed run, scheduled wait, cleared stale ask, or valid structural `kanban_ask_human` hold).
