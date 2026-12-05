---
name: session-router
description: "Async LLM fallback routing for unattributed Kanban cards that land in Home -> Background tasks (project_inbox_general)."
version: 1.0.0
author: daveey
license: MIT
triggers:
  asks:
    - "route unattributed background tasks"
    - "clean up Home Background tasks"
    - "why is this card in project_inbox_general?"
  not_for: "cards that already belong to an active session or a specific project_inbox_<project>"
metadata:
  hermes:
    tags: [kanban, routing, session, project_inbox_general, vetter]
    related_skills: [auto-vetter, session-status-panel, kanban-orchestrator]
---

# Session Router (Fallback for `project_inbox_general`)

Deterministic routing in Aurora Control Plane (`owning_session.py`) handles ~95% of cards at creation time via explicit `owning_session_id`, `lane`, dependency inheritance, and project regexes. When an open card still falls through to `project_inbox_general` (`Home → Background tasks`) with no `metadata.session_routed_at` stamp, this fallback routes it once using the live list of active sessions and project inboxes.

## Routing Priority

1. **Matching active interactive session** *(non-daemon cards only)*
   - Route to an existing active, non-archived, non-hidden, non-muted session when the card's title, body, repo, or dependency workstream clearly belongs to that session.
   - **Never** route background daemon, telemetry, watchdog, cron, or upkeep cards (`telemetry-alerts`, `bb-*`, `hub:gw:*`, `cron`, `*-watch`, `*-alert`, `Telemetry alert: ...`, etc.) onto an interactive chat session.
2. **Standing project inbox (`project_inbox_<slug>`)**
   - Route all background/upkeep/alert cards and any project-scoped task without a matching active session to its project's standing inbox:
     - `project_inbox_hermes` (Hermes core, control plane, worker daemon, mods, pool-llm, tailnet, vetter, hub sync, spend watchdogs)
     - `project_inbox_babybear` (Baby Bear, iOS/macOS pod, simulators, `bb-*`, MusicSink)
     - `project_inbox_coglet` (standalone Coglet / Softmax Mac Companion)
     - `project_inbox_craftmax` (CraftMax / CrowdyCraft)
     - `project_inbox_askeve` (Ask Eve)
     - `project_inbox_coworld` (Coworld / CoGames)
     - Or a new dynamic `project_inbox_<slug>` (`^[a-z0-9][a-z0-9_-]{0,39}$`) if the card clearly belongs to a new project not yet listed above.
3. **Keep in `project_inbox_general`**
   - Only when the card is genuinely cross-project/global and does not fit any active session or project inbox.

## Guardrails

- **Never auto-create interactive chat sessions:** Do not spawn empty top-level chats in the sidebar; only route to existing active sessions or `project_inbox_<slug>`.
- **Never route to `needs_you_inbox`:** `needs_you_inbox` is reserved for unwatched human asks.
- **Route at most once per card:** Always stamp `metadata.session_routed_at` (ISO-8601 UTC), `metadata.session_routed_by`, and `metadata.session_route_reason` via `PATCH /v1/cards/{card_id}` — even when keeping `project_inbox_general` — so the fallback never loops on the same card.
- **Preserve explicit operator placement:** Skip any card with `metadata.owning_session_explicit == true` or `metadata.session_routed_at` already set.

## Automation

`hermes-vetter.service` runs `hermes_worker_daemon.session_router.sweep_unrouted_general_cards` periodically (default every 120s, `class:fast`). When `project_inbox_general` has 0 unrouted open cards, the sweep returns immediately with zero LLM calls.
