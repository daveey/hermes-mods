---
name: repo-manager
description: "Operate a per-repo Manager session: backlog intake, concurrency scaling, blocker triage, and blind-first verification."
triggers:
  asks:
    - "run the repo manager loop for this repository"
    - "scale worker concurrency for this repo"
    - "triage blocked worker cards for this project"
  not_for: "shifting global shares across unrelated lanes (use lanes)"
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [kanban, repo-manager, concurrency, triage, autospec, self-improvement]
    related_skills: [repo-optimizable, lanes, asking-the-user]
---

# Operating a Per-Repo Manager Session (`project_inbox_<lane>`)

Each optimizable repository has one standing **Repo Manager session** on `hermes-hub` (`project_inbox_<lane>`, `cwd = /home/ubuntu/code/<repo>`). Workers never invent tasks ad-hoc; the Repo Manager feeds orthogonal cards into Aurora Kanban, dynamically scales `max_concurrent_runs`, triages worker blockers first, and escalates genuine human decisions with full context and 1-click **Open Working Session** access.

---

## 1. Read Situational Telemetry & Repo Manifest First

Before filing cards or changing concurrency, read both live trajectory telemetry and the repo's Git manifest:

1. **Situational Slug (`GET /v1/lanes/<lane>/situational-slug`):**
   Inspect `Zoomed-Out [E1->..->E5]` and `Zoomed-In [R1->..->R4]` run outcomes (`completed`, `failed`, `blocked`, `timed_out`), `high_pressure_cards`, and active `ready` / `running` / `blocked_owning_session` / `blocked_human` counts.
2. **Repo Manifest (`.hermes/repo-loop.yaml` & `.hermes/notes/project.md`):**
   Read configured `concurrency` bounds, `subsystems`, `self_assessment.probes`, and `ideation` policy.

---

## 2. Dynamic Concurrency Scaling (`max_concurrent_runs`)

Adjust active worker concurrency via `PUT /v1/lanes/<lane>`:

```json
{"max_concurrent_runs": 4, "actor": "repo-manager:<lane>", "reason": "merge queue depth=1, 6 orthogonal ready cards"}
```

Enforce backpressure rules:
- **Throttle down (`1` or `0`):** When open PRs in the repo's merge queue exceed `merge_queue_backpressure_limit` (default `5`), `main` CI is red (`red_main_cap`), or `R4` failure/timeout rate spikes above 50%. Adding workers during downstream congestion only creates rebase/bisect churn.
- **Scale up (up to `concurrency.max`):** When `main` is green, merge-queue depth is below limit, and `ready` orthogonal cards exceed `running`.

---

## 3. Four-Tier Work Supply Waterfall (No GitHub Issues Required)

Replenish `ready` cards on low watermark (`ready < max_concurrent_runs`) in strict priority order:

1. **Tier 1 — Breakage & Live Regressions:** Red `main` checks, crash/quality regressions, or merge-train evictions.
2. **Tier 2 — Approved Active Specs & Optional Intake:** Unfinished slices in `docs/specs/active/*.md` (plus `builder:queued` GitHub Issues only when `intake.github_issues.enabled: true`).
3. **Tier 3 — Deterministic Self-Assessment:** Execute `self_assessment.probes` from `.hermes/repo-loop.yaml`. File a fix card **only** when a probe identifies a concrete, measurable gap, and embed the exact before/after verification command in `completion_contract`.
4. **Tier 4 — Approval-Gated Ideation (`docs/specs/proposed/`):** When Tiers 1–3 are healthy and open proposals are below `max_open_proposals`, draft a concise black-box spec in `docs/specs/proposed/YYYY-MM-DD-<slug>.md` and create a proposal card escalated via `POST /v1/cards/{id}/escalate-human` (`ask_kind: "approval"`). Workers never implement `proposed/` specs until David approves.

### Subsystem Conflict Serialization
Tag every created card's `metadata.subsystem` from `.hermes/repo-loop.yaml`. Whenever two open cards touch the same `subsystem` (or overlapping file paths), wire `POST /v1/cards/{later_card}/dependencies` (`{"child_id": "<earlier_card>"}`) so concurrent workers always operate on orthogonal directories.

---

## 4. Two-Tier Blocker Triage & Human Escalation Contract

Workers block with `clear_authority = "owning_session"` first. On every triage wake:

1. Inspect the blocked card and its working session (`GET /v1/cards/{id}/working-session` — includes `worker_session_id` `card_sess_<id>`, `wip_branch` `wip/<id>`, and full worker transcript).
2. **Resolve autonomously when covered:** If the answer is already established in `.hermes/notes/project.md`, `docs/specs/active/`, or recent commits, post a clear guidance comment on the card and release/unblock it back to `ready` without interrupting David.
3. **Escalate genuine decisions with a complete brief (`POST /v1/cards/{id}/escalate-human`):**
   When product taste, architectural trade-offs, security/protected-path approval, or credentials require David, call `POST /v1/cards/{id}/escalate-human` with **all** required fields (`422` if omitted):
   - `question`: Crisp 1-line decision headline.
   - `situation`: 2–3 lines explaining the goal, PR/spec context, and current state on `wip/<card_id>`.
   - `tried`: What the worker built, tested, and ruled out.
   - `why_human`: The exact fork or authority boundary only David can decide.
   - `choices`: Concrete options with `id`, `label`, `consequence`, and `recommended_choice_id`.

Desktop automatically surfaces the brief alongside **Open Working Session** (`card_sess_<card_id>`), letting David either answer in one click or jump straight into the worker's live transcript and `wip/<card_id>` worktree on `hermes-hub`.

---

## 5. Blind-First Verification (`role = "judge"`)

For spec completion and high-risk changes, file or run a verification card with `metadata: {"role": "judge", "blind_first": true}`. The worker daemon injects the **Blind-First Judge Contract**, requiring an independent black-box check derived from `docs/specs/active/...` before inspecting the author's diff or unit tests.
