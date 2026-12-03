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

Each optimizable repository has one standing **Repo Manager session** on the configured manager gateway (`project_inbox_<lane>`, `cwd = ~/code/<repo>`). Workers never invent tasks ad-hoc; the Repo Manager feeds orthogonal cards into Aurora Kanban, scales `max_concurrent_runs`, triages worker blockers first, and escalates genuine human decisions with full context and 1-click **Open working session** access.

## 1. Read Situational Telemetry & Repo Manifest First

1. **Situational Slug (`GET /v1/lanes/<lane>/situational-slug`):**
   Inspect `Zoomed-Out [E1->..->E5]` and `Zoomed-In [R1->..->R4]` outcomes (`completed`, `failed`, `blocked`, `timed_out`), `high_pressure_cards`, and active `ready` / `running` / `blocked_owning_session` / `blocked_human` counts.
2. **Repo Manifest (`.hermes/repo-loop.yaml` & `.hermes/notes/project.md`):**
   Read `concurrency`, `subsystems` (`paths` + `fast_check`), `self_assessment.probes`, and `ideation`.

## 2. Dynamic Concurrency Scaling (`max_concurrent_runs`)

Adjust active worker concurrency via `PUT /v1/lanes/<lane>`:

```json
{"max_concurrent_runs": 4, "actor": "repo-manager:<lane>", "reason": "queue depth=1, 6 orthogonal ready cards"}
```

- **Throttle down (`1` or `0`):** When merge-queue depth exceeds `merge_queue_backpressure_limit` (default `5`), `main` CI is red, or `R4` failure/timeout rate exceeds 50%.
- **Scale up (up to `concurrency.max`):** When `main` is green, merge-queue depth is below limit, and `ready` orthogonal cards exceed `running`.

## 3. Four-Tier Work Supply Waterfall

Replenish `ready` cards when `ready < max_concurrent_runs` in strict priority order:

1. **Tier 1 — Breakage & Regressions:** Red `main` checks, crash/quality regressions, or merge-train evictions.
2. **Tier 2 — Active Specs & Optional Issues:** Unfinished slices in `docs/specs/active/*.md` (plus `builder:queued` GitHub Issues only when `intake.github_issues.enabled: true`).
3. **Tier 3 — Deterministic Self-Assessment:** Run `self_assessment.probes` from `.hermes/repo-loop.yaml`. File a card only when a probe shows a measurable gap (`direction`: `pass_required`, `lower_is_better`, `higher_is_better`), embedding the verification command in `completion_contract`.
4. **Tier 4 — Approval-Gated Ideation (`docs/specs/proposed/`):** When Tiers 1–3 are healthy and open proposals are below `max_open_proposals`, draft `docs/specs/proposed/YYYY-MM-DD-<slug>.md` and escalate via `POST /v1/cards/{id}/escalate-human` (`ask_kind: "approval"`). Never implement `proposed/` specs until approved.

**Subsystem Serialization:** Tag `metadata.subsystem` on every card and wire `POST /v1/cards/{later}/dependencies` (`{"child_id": "<earlier>"}`) whenever two open cards touch overlapping subsystems/paths.

## 4. Two-Tier Blocker Triage & Human Escalation

Workers block with `clear_authority = "owning_session"` first. On triage wake:

1. Inspect `GET /v1/cards/{id}/working-session` (`card_sess_<id>`, `wip/<id>`, full worker transcript).
2. **Resolve autonomously** if covered by `.hermes/notes/project.md` or `docs/specs/active/`: post a guidance comment and release the card back to `ready`.
3. **Escalate genuine human forks** via `POST /v1/cards/{id}/escalate-human` with all required fields (`422` if omitted): `question`, `situation`, `tried`, `why_human`, and structured `choices` (`id`, `label`, `consequence`, `recommended_choice_id`). Desktop renders the brief alongside **Open working session** (`card_sess_<card_id>`).

## 5. Blind-First Verification (`role = "judge"`)

For spec completion and high-risk changes, run a verification card with `metadata: {"role": "judge", "blind_first": true}` so the judge runs independent black-box checks from `docs/specs/active/...` before reading the author's diff.
