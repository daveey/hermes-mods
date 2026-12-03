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

An **optimizable repository** stores its specifications, subsystem boundaries, fitness probes, and compounding operational memory directly in **Git**, while delegating live worker leases, CI/merge-queue waits, and human escalations to **Aurora Kanban** (`hermes-control-plane`).

GitHub Issues are **never required** for autonomous work: specs, self-assessment probes, and Repo Manager requests flow straight from Git specs into Aurora Kanban cards.

---

## 1. Bootstrapping Any Repository

Run the idempotent initializer in `~/.hermes/tools/repo-loop/hermes_repo_init.py` (or `~/code/hermes-mods/tools/repo-loop/hermes_repo_init.py`):

```sh
python3 ~/.hermes/tools/repo-loop/hermes_repo_init.py init \
  --repo /path/to/repo \
  --lane <lane_slug> \
  --ensure-agents-md \
  --json
```

`init` inspects the repository's real build/test tooling (`pyproject.toml`, `package.json`, `Cargo.toml`, `Package.swift`, `.github/workflows/`) and top-level directories, then creates or preserves:

1. **`.hermes/repo-loop.yaml`** — Machine-readable loop manifest:
   - `lane` & `manager_session` (`project_inbox_<lane>`)
   - `concurrency` bounds (`min`, `default`, `max`, `merge_queue_backpressure_limit`)
   - `subsystems` (directory touch-sets + fast local check commands so the Repo Manager serializes overlapping cards via `card_dependencies`)
   - `self_assessment.probes` (deterministic commands/metrics with explicit direction: `pass_required`, `lower_is_better`, `higher_is_better`)
   - `ideation` (`approval_required: true`, `spec_dir: "docs/specs"`)
2. **`.hermes/SPEC_GUIDE.md`** — Human + agent guide for authoring black-box specs in that repo.
3. **`.hermes/notes/{project,worker,judge}.md`** — Git-native 3-altitude memory injected at token 0 of worker and judge runs by `hermes-worker-daemon`.
4. **`docs/specs/{proposed,active,implemented}/`** — Canonical specification lifecycle directories.
5. **`AGENTS.md` pointer** — Appends `## Optimizable Repo Contract (.hermes/)` when absent.

After bootstrapping, refine `.hermes/repo-loop.yaml` and `.hermes/notes/project.md` with any domain-specific environment variables, fixtures, or merge-train commands verified in that repo, and commit them cleanly.

---

## 2. Authoring Optimizable Specifications (`docs/specs/`)

Every spec must be written so a **Blind-First Judge** (`metadata: {"role": "judge", "blind_first": true}`) can test an implementation **before** reading the candidate's `git diff` or unit tests:

- **`docs/specs/proposed/YYYY-MM-DD-<slug>.md`** — Ideation proposals awaiting human approval in Hermes Desktop. Never execute implementation cards from `proposed/` until approved and promoted to `active/`.
- **`docs/specs/active/<slug>.md`** — Approved specs actively decomposed into cards.
- **`docs/specs/implemented/<slug>.md`** — Completed specs verified on the base branch.

### Five Required Sections in Every Spec

1. **`## 1. Problem & Measurable Goal`** — Concrete defect, user outcome, or metric delta (no vague "clean up" goals).
2. **`## 2. Black-Box Behavioral Contract & Edge Cases`** — Exact CLI/API/RPC/UI inputs, outputs, invariants, refusal/error behavior, and explicit non-goals.
3. **`## 3. Executable Acceptance / Blind-Check Command`** — Exact runnable shell command(s) exiting `0` when the spec holds.
4. **`## 4. Subsystem Touch-Set`** — Named subsystem(s) from `.hermes/repo-loop.yaml` so concurrent workers stay on orthogonal directories.
5. **`## 5. Decomposition Slices`** — Small, independently landable slices (`<= 1` context window) with shallow dependency chains.

---

## 3. Maintaining Three-Altitude Git Notes (`.hermes/notes/`)

- **`.hermes/notes/project.md`** — Verified build/test commands, environment quirks, and architectural invariants true across the whole repo.
- **`.hermes/notes/worker.md`** — Implementation and debugging craft for workers in this repo.
- **`.hermes/notes/judge.md`** — Blind-check patterns, fake-win traps, and regression checks for judges in this repo.

Update `.hermes/notes/*.md` **in the same commit/PR** whenever an invariant or command changes, and prune obsolete entries so each file stays under ~4,000 tokens.
