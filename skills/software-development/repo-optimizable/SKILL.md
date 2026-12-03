---
name: repo-optimizable
description: "Bootstrap a repository for autonomous spec-driven self-improvement (.hermes/ + docs/specs/)."
triggers:
  asks:
    - "make this repo optimizable"
    - "set up autonomous development on this repository"
    - "where should specs live in this repo?"
  not_for: "steering active fleet lane shares or live worker concurrency (use repo-manager or lanes)"
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [specs, self-improvement, autospec, repo-loop, blind-judge, notes]
    related_skills: [repo-manager, lanes]
---

# Making a Repository Optimizable (`.hermes/` & `docs/specs/`)

An **optimizable repository** stores its specifications, subsystem boundaries, fitness probes, and compounding operational memory in **Git**, while delegating worker leases, CI/merge-queue waits, and human escalations to **Aurora Kanban** (`hermes-control-plane`). GitHub Issues are optional and never required.

## 1. Bootstrapping Any Repository

Run `~/.hermes/tools/repo-loop/hermes_repo_init.py` (or `~/code/hermes-mods/tools/repo-loop/hermes_repo_init.py`):

```sh
python3 ~/.hermes/tools/repo-loop/hermes_repo_init.py init \
  --repo /path/to/repo \
  --lane <lane_slug> \
  --ensure-agents-md \
  --json
```

`init` inspects real build/test files (`pyproject.toml`, `package.json`, `Cargo.toml`, `Package.swift`, `.github/workflows/`) and top-level directories, creating or preserving:

1. **`.hermes/repo-loop.yaml`** — Loop manifest:
   - `lane`, `manager_session` (`project_inbox_<lane>`), `merge_mode` (`github_pr` | `merge_queue` | `direct_judge`)
   - `concurrency` (`min`, `default`, `max`, `merge_queue_backpressure_limit`)
   - `subsystems` (`[{name, paths, fast_check}]` so the Repo Manager serializes overlapping cards via `card_dependencies`)
   - `verification` (`fast_check`, `ci_commands`, `blind_check_hint`)
   - `self_assessment` (`{cadence_minutes, require_measurable_delta, probes: [{id, description, command, direction, cadence}]}` with `direction` in `pass_required` | `lower_is_better` | `higher_is_better`)
   - `ideation` (`approval_required: true`, `max_open_proposals: 3`, `spec_dir: "docs/specs"`)
   - `memory` (`notes_dir: ".hermes/notes"`, `max_tokens_per_file: 4000`, `files`)
2. **`.hermes/SPEC_GUIDE.md`** — Spec authoring contract for humans and agents.
3. **`.hermes/notes/{project,worker,judge}.md`** — 3-altitude memory injected at token 0 by `hermes-worker-daemon`.
4. **`docs/specs/{proposed,active,implemented}/`** — Specification lifecycle directories.
5. **`AGENTS.md` pointer** — Appends `## Optimizable Repo Contract (.hermes/)` when absent.

Refine `.hermes/repo-loop.yaml` and `.hermes/notes/project.md` with repo-specific fixtures or merge-train commands, then commit.

## 2. Authoring Optimizable Specifications (`docs/specs/`)

Write every spec so a **Blind-First Judge** (`metadata: {"role": "judge", "blind_first": true}`) can test behavior **before** reading the candidate's `git diff`:

- **`docs/specs/proposed/YYYY-MM-DD-<slug>.md`** — Ideation proposals awaiting human approval in Hermes Desktop. Never execute implementation cards from `proposed/` until approved into `active/`.
- **`docs/specs/active/<slug>.md`** — Approved specs decomposed into Kanban cards.
- **`docs/specs/implemented/<slug>.md`** — Completed specs verified on the base branch.

### Five Required Sections in Every Spec

1. **`## 1. Problem & Measurable Goal`** — Concrete defect, user outcome, or metric delta, plus explicit non-goals.
2. **`## 2. Black-Box Behavioral Contract & Edge Cases`** — Exact CLI/API/UI inputs, outputs, invariants, and error handling.
3. **`## 3. Executable Acceptance / Blind-Check Command`** — Runnable shell command(s) exiting `0` when the spec holds.
4. **`## 4. Subsystem Touch-Set`** — Named subsystem(s) from `.hermes/repo-loop.yaml` so concurrent workers stay orthogonal.
5. **`## 5. Decomposition Slices`** — Independently landable slices (`<= 1` context window) with shallow dependencies.

## 3. Three-Altitude Git Notes (`.hermes/notes/`)

- **`project.md`** — Verified build/test commands, environment quirks, and repo-wide invariants.
- **`worker.md`** — Implementation and debugging craft for workers.
- **`judge.md`** — Blind-check patterns, fake-win traps, and regression checks for judges.

Update `.hermes/notes/*.md` in the same PR whenever an invariant changes, pruning obsolete items so each file stays under ~4,000 tokens.
