---
name: generate-unblock-card
description: "Use when writing a human ask on a card. Make the ask clear."
version: 2.0.0
author: daveey
license: MIT
triggers:
  asks:
    - "this blocked card doesn't tell me what to do"
    - "rewrite this card's ask so I can actually decide"
    - "file a decision card for David"
  not_for: "deciding whether David is needed at all (use try-to-unblock first); a live sudo/sign-in step (asking-the-user); waiting on CI/PR/cards/time (use kanban_wait / kanban_depend_on)"
metadata:
  hermes:
    tags: [kanban, blocked, kanban_ask_human, decision-card, unblock, presentation]
    related_skills: [try-to-unblock, kanban-orchestrator, asking-the-user]
---

# Write a structural unblock ask David can answer in 30 seconds

Run **try-to-unblock** first. Only a rung-g result (certain that David is needed) gets here. Never block on David for CI, PR checks, merge queues, timers, or other cards — use **`kanban_wait`** or **`kanban_depend_on`** instead.

David reads asks in a small sidebar panel between other work, with **no context**. The ask must stand alone: plain words, concrete tradeoffs, clickable buttons, zero internal jargon.

## 1. Work out the content before calling `kanban_ask_human`

1. **Plain outcome title (≤ 80 chars):** Name the user-visible goal, not internal plumbing ("Decide how to finish testing the Mac app fix (PR 1697)", not "PR1697 Mac delivery latch").
2. **Situation (1–2 plain sentences):** What happened and why work stopped. Drop or explain internal terms (PID, lane, latch, episode). Include full URLs (or `owner/repo#N`) for any cited PR or issue.
3. **What you tried (`tried`):** Plain summary of agent checks/routes already attempted (no internal "rung" labels).
4. **Why only David can act (`why_human`):** One concise clause naming the human-only authority, physical device step, spend cap, permission, or acceptance change.
5. **Viable choices (`choices`, 2–4 real options for decisions):**
   - Each choice carries `{id, label, consequence, cost_estimate, recommended, choice_action}` (core projects `id` onto `value` on the wire).
   - `consequence` states what happens next and reversibility; `cost_estimate` gives concrete size (`"~$2"`, `"~10 min"`, `"$0"`).
   - Mark **exactly one** option `recommended: true` (and set `recommended_choice_id` to its `id`). Never append `(recommended)` text suffixes to labels.
   - Set `choice_action` (`"release" | "retry" | "archive" | "keep_parked" | "select_value"`) so clicking the button executes the transition directly in Aurora Control Plane — never ask David to type `release <id>` or reply in chat.

## 2. File with `kanban_ask_human` (structural v1 contract)

Always call **`kanban_ask_human`** with structured fields — never hand-format `Situation:/Options:/Recommend:` or `DEVICE:/HUMAN_STEP:` prose blocks:

```json
{
  "task_id": "t_...",
  "ask_kind": "decision",
  "title": "Decide how to finish testing the Mac app fix (PR 1697)",
  "situation": "The Mac app idle-screen fix is merged and 3 of 4 checks passed (https://github.com/Softmax-Universe/daveey-hermes/pull/1697). The final check needs a supervised app restart.",
  "tried": "Checked whether the test app was still running (exited) and probed read-only state without restarting.",
  "why_human": "Allow a brief Desktop restart, or accept 3 of 4 checks.",
  "if_skipped": "Card stays blocked until you choose.",
  "recommended_choice_id": "supervised_run",
  "unblock_effect": "Runs one supervised test pass with debugging enabled.",
  "archive_effect": "Closes the card at 3 of 4 checks with the gap documented.",
  "choices": [
    {
      "id": "supervised_run",
      "label": "Run one supervised test",
      "consequence": "Restarts Desktop once with debugging; reversible",
      "cost_estimate": "~10 min",
      "recommended": true,
      "choice_action": "release"
    },
    {
      "id": "accept_gap",
      "label": "Accept 3 of 4 checks",
      "consequence": "Lowers acceptance to 3 of 4 checks; no restart",
      "cost_estimate": "$0",
      "recommended": false,
      "choice_action": "archive"
    }
  ],
  "context": {
    "reason": "Two brief reloads cover the exact idle-screen bug you hit.",
    "pr_url": "https://github.com/Softmax-Universe/daveey-hermes/pull/1697"
  }
}
```

Valid `ask_kind`: `"decision" | "approval" | "physical_step" | "user_terminal" | "pr_approval" | "free_text"`.
For physical or terminal steps without multiple options, set `ask_kind` to `"physical_step"` or `"user_terminal"`, name the exact device/URL/command in `situation` and `context`, and set `unblock_effect` / `archive_effect`.

## How the panel shows it

Load [session-status-panel](../session-status-panel/SKILL.md) for the PanelModel contract and verification recipe. `session-panel` projects structural asks directly without regex parsing. When `choices` exist, **their labels supply tile order and names**, paired with `consequence`, `cost_estimate`, `recommended`, and `choice_action`.

## Guard rules to respect before filing

- **Acceptance already met:** If the card's acceptance includes an `"or document the hold/gap with evidence"` branch and no money/permission/safety limit changes, record the evidence and `kanban_complete` instead of asking.
- **No agent-owned replans:** Do not ask David to choose between "give up unmet" and "try another approach" inside the same budget/limits — replan on the card, get an independent review, and continue. Ask only when spend, permissions, safety, or acceptance thresholds must change.
- **Ask once:** Do not re-file a withdrawn or answered ask.
- **`resolved_check` runs on the card's home dispatcher host (usually hermes-hub), not on your worker.** Write it as a direct local command; never wrap it in `hub-admin`/`ssh hermes-hub` (worker-only routes: on the hub they fail every time, so the card stays red after David finishes). Never key it on a tmux pane that holds the result only for a fixed time; check the durable end state (e.g. the credential row, a file) instead.

## Cold-read checklist
- [ ] `try-to-unblock` reached rung g; CI/PR/timer/card waits used `kanban_wait` / `kanban_depend_on` instead.
- [ ] `title`, `situation`, `tried`, and `why_human` are plain English with no unexplained jargon and full PR/issue URLs.
- [ ] Every choice has a concrete `consequence`, `cost_estimate`, and `choice_action`, with `recommended: true` on one choice.
- [ ] Clicking any option acts directly — zero "reply in chat" or typed card commands.
