---
name: repo-manager
description: "Optimize a repository continuously ('optimize <repo>'): intake, concurrency scaling, triage, and blind-first verification."
triggers:
  asks:
    - "optimize <repo>"
    - "optimize this repository"
    - "start the optimization loop for <repo>"
    - "run the repo manager loop for this repository"
    - "scale worker concurrency for this repo"
    - "triage blocked worker cards for this project"
  not_for: "shifting global shares across unrelated lanes (use lanes)"
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [kanban, repo-manager, optimize, concurrency, triage, autospec, self-improvement]
    related_skills: [repo-optimizable, lanes, asking-the-user]
---

# Per-Repo Optimization Loop

Each optimizable repo uses a Manager loop (`project_inbox_<lane>`, or any session started with `"optimize <repo>"`, `cwd = ~/code/<repo>`). Workers never invent tasks ad-hoc; the Manager feeds orthogonal cards to Aurora Kanban, scales `max_concurrent_runs`, triages blocks first, and escalates human choices with **Open working session**.

## 0. Quickstart (`"optimize <repo>"`)

1. Resolve `<repo>` checkout (`~/code/<slug>` or `.`). If `.hermes/repo-loop.yaml` is missing locally (check `origin/main` or an open bootstrap PR first), bootstrap via `repo-optimizable`.
2. Run **Pass #1** now (Steps 1–5): scale `max_concurrent_runs`, triage blocks, queue orthogonal `ready` cards (whose `owning_session_id` wakes this session), and escalate proposals/decisions.
3. Keep the loop running via `cronjob_manage(action="list")`: if no enabled `repo-manager-<lane>` job exists, `create` one (`schedule`: `every <cadence_minutes>m`, default `every 120m`, `workdir`: `<repo_path>`, `skills`: `["repo-manager"]`, `attach_to_session`: `true`, omit `deliver` or pass `"origin"`) to repeat Steps 1–5 on cadence.

## 1. Telemetry & Repo Manifest

1. **`GET /v1/lanes/<lane>/situational-slug`:** Inspect `[E1..E5]` / `[R1..R4]` outcomes (`completed`, `failed`, `blocked`, `timed_out`), `high_pressure_cards`, and `ready`/`running`/`blocked_owning_session`/`blocked_human` counts.
2. **Manifest (`.hermes/repo-loop.yaml` & `.hermes/notes/project.md`):** Read `concurrency`, `subsystems` (`paths`, `fast_check`), `self_assessment.probes`, `ideation`, `intake.github_issues`.

## 2. Dynamic Concurrency Scaling

Update via `PUT /v1/lanes/<lane>` (`{"max_concurrent_runs": 4, "actor": "repo-manager:<lane>", "reason": "..."}`):
- **Throttle (`1` or `0`):** When merge-queue depth > `merge_queue_backpressure_limit` (5), `main` CI is red, or `R4` failure/timeout > 50%.
- **Scale up (<= `concurrency.max`):** When `main` is green, queue below limit, and orthogonal `ready` cards exceed `running`.

## 3. Four-Tier Work Supply Waterfall

Replenish when `ready < max_concurrent_runs`:
1. **Breakage & Regressions:** Red `main` checks, crash/quality regressions, merge-train evictions.
2. **Active Specs & Labeled Issues:** Unfinished `docs/specs/active/*.md` slices (plus `builder:queued` GitHub Issues if `intake.github_issues.enabled: true`).
3. **Self-Assessment Probes:** Run `self_assessment.probes`; file cards only on measurable gaps (`pass_required` | `lower_is_better` | `higher_is_better`) with `completion_contract`.
4. **Approval-Gated Ideation:** When Tiers 1–3 are healthy and open proposals < `max_open_proposals`, draft `docs/specs/proposed/YYYY-MM-DD-<slug>.md` and escalate (`ask_kind: "approval"`). Never implement unapproved specs.

Tag `metadata.subsystem` on every card; serialize overlapping cards with `POST /v1/cards/{later}/dependencies`.

## 4. Two-Tier Blocker Triage & Escalation

Workers block with `clear_authority = "owning_session"` first:
1. Inspect `GET /v1/cards/{id}/working-session` (`card_sess_<id>`, `wip/<id>`, transcript).
2. **Resolve autonomously** from `project.md` / `docs/specs/active/`: comment guidance and release to `ready`.
3. **Escalate human forks** via `POST /v1/cards/{id}/escalate-human` (`question`, `situation`, `tried`, `why_human`, `choices`).

## 5. Blind-First Verification

For spec completion or high-risk changes, queue `metadata: {"role": "judge", "blind_first": true}` to run `docs/specs/active/` acceptance commands before reading the diff.
