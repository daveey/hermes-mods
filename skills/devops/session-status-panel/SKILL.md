---
name: session-status-panel
description: "Use when the status panel shows wrong or missing fields."
triggers:
  asks:
    - "the status panel shows X wrong"
    - "add a field to the session panel"
    - "how does an unblock card render"
    - "blocked section shows cards but no session is red"
    - "the status panel asked me the same question twice"
    - "I don't see any release buttons"
  not_for: "writing a human ask or deciding whether a human is needed (use auto-vetter)"
version: 0.1.0
author: David Bloom (daveey), Hermes Agent
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [desktop, kanban, status-panel, panel-model, unblock]
    related_skills: [auto-vetter]
---

# Session status panel

Compute classification and wording on the backend; render that snapshot on Desktop.

Panel/Strip ownership: `references/progress-ownership.md`. For clock-only feed churn, read `references/relative-display-times.md`. The model is not permission to execute a choice. All paths below are relative to the hermes-mods repository at `~/code/hermes-mods` (the `~/.hermes/repos/hermes-mods` copy holding this skill has no session-panel plugin); work in an isolated worktree, not its deployment checkout.

## When to Use

- Fix the surface the user showed: sidebar/dot agreement does not verify task-panel text. Lead each row with what it waits for and who acts next; for settled stopped work, say “Stopped, incomplete; evidence retained. No action needed.” Keep freshness diagnostics in Details, not in place of that answer. Verify the exact session's persisted panel model separately from native pixels.
- For ask text and escalation criteria, load `auto-vetter`.

## Prerequisites

Read [PanelModel v1](../../../plugins/session-panel/MODEL.md), the machine-readable schema and ownership notes. Inspect the current producer and renderer before changing a field: that document includes historical phase notes, not promises that every gateway has the same deployed version. Use `read_file` and `search_files` for source inspection; use `terminal` for the test commands below, from the worktree root.

For sequenced reporter authority, expiry and client-seen integration, read `references/sequenced-agent-observations.md`.

## Contract and input map

`dashboard/feed.py` publishes `bundle.model` through `POST /api/plugins/session-panel/changes` and `plugin.session-panel.changed`. Desktop caches by connection/profile/session, not session ID alone.

| Output | Authoritative input / transformation |
|---|---|
| `version`, `revision` | `model.py:reduce_panel(bundle, now=...)`; version 1, deterministic SHA-256 of canonical model JSON excluding revision. Not the feed's monotonic `rev`. |
| `header.state`, `header.status`, `header.source` | Validated `outcome_json.status` is preserved unchanged with source `canonical`. Without it, source `derived` and status null distinguish the backend's needs-you > stuck > running > waiting (including Ready) > idle section fallback from the protocol. Row-source read errors retain unknown; missing outcome alone does not. Legacy kind/prose never becomes the status protocol or authorizes green. |
| `sections` | Six arrays: `needs_you`, `stuck`, `running`, `waiting`, `ready`, `done`. Feed `tasks` plus hydrated `cards`, current requests, execution annotations, rentals and confirmed done history feed the pure reducer. |
| `header.counts`, `header.pips` | Unique displayed rows, per section; only nonempty sections produce pips, in section order. |
| Row identity | `id`, owner-qualified `key`, `kind`, `gateway`, `profile`, `board`; retain the exact source coordinates for deduplication and opening. |
| Row text | Backend-authored `title`, `detail`, `details[]` from card and execution evidence. Wire models carry display ages as `clock_text` templates with absolute timestamps; session-panel/session-tasks format them on local timers without HTTP reads. Keep classification and execution freshness server-owned: elapsed display ticks must not change the wire model/revision. Preserve template parts when clipping long text, especially elapsed plus deadline countdown. Suppress parent text only when that same dependency is already visible in the rendered hierarchy; retain flat/hidden and additional parents. Never suppress the row's own status. |
| Ask content | `source`, `situation`, `options[]`, `only_you`, `recommend_letter`, `reason` from `human_request` via `brief.py:parse_brief`, or current question-store content. |
| Answer binding | Current request `request_id`, `request_revision`; each option's `choice_id`; `decide` action carries the exact request owner. No guessed IDs or index-based binding. |
| Other actions | `open_card.target={id,gateway,profile,board}`. Action labels are display data, not commands. |
| `diagnostics` | `input_errors` distinguish unavailable sources from a known empty source. `computed_at`/explicit `now` fix the read clock. |

`inputs.py` reads current lifecycle/resolution from the action store, not the frozen revision's old state. It invokes user-steps mirror reconciliation through the reader and starts the shared rental refresh. The reducer itself performs no I/O, migrations, reconciliation, decisions or implicit clock reads.

Classification details live in MODEL.md and `model.py`, not a second implementation here. In particular: preserved `block_kind` alone is not a live human wait; stale remote reports do not prove completion or running; unresolved execution evidence is explicit unknown Waiting; retired requests never reopen a decision. Subagents/processes require canonical execution evidence. Rentals are owner-filtered rows. Confirmed done history is owner-qualified and deduplicated.

## How a brief becomes tiles

The shared parser is [brief.py](../../../plugins/session-panel/brief.py). Aurora asks project directly from structured fields via `project_brief()`, while `parse_brief()` preserves legacy `human_request.scope` presentation.

1. Write `Situation:`, `Options:` and `Recommend:` on separate lines in `human_request.scope`. Use `A) Short name: consequence; cost; reversibility` per option. Prefer this canonical form even though the parser tolerates headings, bullets and some inline labels. Machine-contract lines (`DEVICE:`, `HUMAN_STEP:`, `OBSERVATION:`, `EVIDENCE:`) terminate a parsed part; preserve contract scopes exactly.
2. `choices[].label` controls tile order **and the displayed name** when choices exist. Use `C: Test live (recommended)`, not an opaque label. Unique own letters are preserved, including C/A ordering; missing/duplicate letters or insufficient room for Skip/Other use positional badges. Scope details join by letter, never list index. Without choices, the scope option's short name supplies the tile name.
3. A scope recommendation wins; keep `Recommend: C - reason` consistent with the single recommended choice. Only if no recommendation part exists does a unique recommended choice supply the letter. Keep its reason in the first paragraph: appended evidence/footer must not become recommendation copy.
4. `why_human = Tried: ... Only you can: ...` yields a visible `only_you` line and a folded tried trail. Put decision-critical consequences in the brief, not only in `action` or evidence.
5. `model.py:ask` adds request/choice bindings and consent details (plan, limits including permission flags, exclusions, outcomes, choice explanations). `desktop-plugins/session-panel/plugin.js` draws the model; session-tasks chips consume the same model. User-steps supplies decision submission, composer integration and pending receipt recovery, not a second set of card tiles.

A bound choice goes through the existing user-steps decision operation, with exact owner, revision and idempotency key. Unmirrored remote asks can retain a composer-draft fallback during a mixed-version rollout: a draft is **not** a recorded choice. Inspect the installed action and binding; never claim the remote answer path works from matching pixels alone. Never fabricate a binding, execute scope text, or replace the fenced decision operation with comment-plus-unblock.

## Add a section or row field

1. Trace the exact focused connection/profile/session to the feed input, then to `reduce_panel`. Reproduce with a pinned input before editing; a model read for a different chat is not a visibility diagnosis.
2. Change the backend input adapter and pure reducer first (a per-card field: `references/golden-fixtures.md` §Per-card fields). Extend MODEL.md's schema, including counts/pips and section ordering for a new section. Decide missing/unknown semantics explicitly. Preserve canonical header/execution ownership, source coordinates, consent boundaries and current request lifecycle.
3. Add a Python regression for the field and negative cases (missing/stale source, duplicate owner IDs, retired request). Assert deterministic revision equality for identical input and a changed revision for changed presentation.
4. Update Desktop's model validation/section list and rendering only after the producer emits the field. Keep presentation fallbacks explicit for older models; do not reintroduce Desktop classification or brief parsing. Update session-tasks' model projection if the chip needs the field.
5. Extend the producer-to-DOM fixture to assert actual text, order, details and exact choice binding. Keep pending Check status/Retry recovery mounted even after a request leaves the visible decision queue. Passing counts alone do not establish preserved behavior.

Completion criterion: one authoritative producer, a documented contract, Python and actual-renderer regression coverage, and no duplicate parser/classifier.

For sequenced agent-state source fallback and transcript completion ACK commit ordering, read `references/agent-state-observation-ordering.md`.

## Golden-fixture recipe

Before adding or running golden fixtures (real-reducer Python + `hub-model.test.mjs`, test commands, core pinning, private historical goldens), read `references/golden-fixtures.md`.

## Latency, producer contention and stale panels

Before changing independent source admission or queue scheduling, read `references/source-admission-fairness.md` (external/board coverage, observation-only carriage, saturated FIFO service).

When the panel disagrees with the board ("nothing running", missing dependency, stale row square) or you change the feed producer, read `references/latency-and-freshness.md` first: timing and model files, transition times versus the painted pass, remote parents, unseen squares, producer rules.

## Live proof

1. Read deployed hermes-mods SHA on the target Mac after normal sync; verify the change is in its ancestry. Read the live plugin version and exact painted connection/profile/session as well: checkout HEAD alone does not prove a backend imported new routes.
   Live proof never gates completion: capture only if a non-inspector preflight (latest `[panel-timing]` line in the Mac's `desktop.log`) shows the needed rows on screen, else report unobserved (kanban-orchestrator `references/human-acceptance.md`).
2. Use read-only DOM/store inspection and native `capturePage()` in the user's existing Desktop. Do not restart it, navigate it, type, open cards or click choices to manufacture proof. If the needed asks are not already visible, use an authorized hidden **owned** probe with disposable home/backend and pinned target identity, or leave native proof unobserved; a browser fixture is not the user's live Desktop.
3. Capture local, remote-gateway and triage asks at the same width. Record card ID, owner gateway/profile/board, lifecycle, model revision, request binding and deployed SHA per screenshot. Verify title, situation, own-letter ordering, detail, recommendation reason, Only you can and accessible consent Details. Matching tile layout is separate from remote answer delivery.
4. Inspect the actual PNG bytes with `vision_analyze`, attach all three screenshots to the task, and read back attachment identities. Restore/close any inspector the proof opened and verify the same Desktop process remains; clean only owned fixtures. Keep raw captures private.

## Pitfalls and verification

- If the panel vanishes, check `desktop.log` for `runtime load failed (session-panel)`. Show an error, never the legacy "For you" fallback; unsupported gateway/profile routes must error rather than retry forever. Desktop accepts only core `sdkImportMap` specifiers, not sibling imports: Node resolves those while Desktop drops the plugin. Keep `test/runtime-imports.test.mjs` aligned with core's lexical scanner, not a line-anchored regex: strings/comments cause false positives while mid-line/dynamic imports escape. Verify parity against actual core and retain a forbidden-import RED control.

Before claiming BoardLane load reduction, read `references/aggregate-board-load.md` (per-session versus global duty; churn-complete thread measurement).

- For PID-pinned timing windows, verify route/birth identity and retirement journal at both boundaries plus first/last completions. A30min collector can outlive its retired target and read a static file: duration/no errors do not prove coverage. Preserve interrupted cohorts as NO_PROOF, distinct from latency FAIL; zero unchanged samples never prove success. For slow successful memo hits, read `references/memo-hit-latency.md`.
- In live DB-open samplers, trace attachment can precede source-write observation by a warmup interval. Exclude trace opens outside the measured interval (or observe source stamps before attachment), and keep no-history opens unknown rather than inventing a >2 s lag. Report the raw orphan field and the boundary correction separately. A timing file updated only after completed passes is right-censored during a slow pass: retain its eventual completion and distinguish overlapping-pass statistics from completed publications inside the CPU window.

- Before changing status-envelope validators or missing-status tests, read `references/status-envelope-validation.md` (safe-integer wire semantics).

- Keep the user-steps installation owner (`install:<id>`) separate from the courier/sync gateway name. Membership rows and authenticated `gw:<name>` request routes use the latter; ActionStore namespace/operation owner use the former. Derive each from trusted local identity and exercise a producer-to-owner integration with deliberately distinct values. Equal fixture strings conceal a protocol that never mirrors or verifies a real operation.

- The left session list (Blocked section, red stripe, row squares/ETA, Background counts) is core Desktop, not mods; a panel colour missing from a row usually means core lacks that category. Before diagnosing it, or to list every red session and why, read `references/sidebar-ownership.md`.
- Before diagnosing the lanes **Asks outside chats** sidebar section, read `references/asks-outside-chats.md`: it lists asks no red row covers, not cards without a chat link.
- Preserve the original `wait.waiting_on` when deciding whether graph ancestry may replace a wait: `wait_info.raw=''` can mean an exact canonical clock needs no extra Details copy, not that no producer was published. Test future and overdue canonical clocks with fully hydrated unfinished parents, not only `upstream` metadata. Resolve deeper live-source parent coordinates from the serving gateway just like direct dependencies, while leaving unknown replicas unlinked; test both direct and multi-hop chains. Traverse only already-hydrated evidence, bound cycles, and retain explicit primary-producer precedence at every visited intermediate dependency, not just the root. Keep canonical clock countdown/overdue and CI/deploy wording when hydrated owner reasons exist; preserve the full reason in Details rather than erasing the canonical wait.
- Exercise leaf traversal through real CoreReaders hydration, not only hand-built task dictionaries: stored core Task has no `wait` field. Populate canonical wait annotations in the reader for both live and replica details before the pure reducer chooses graph ancestry. A synthetic `task.wait` can make nested clock/CI/deploy precedence tests pass while production opens an unrelated ancestor. Include disposable-board reader-to-reducer controls and assert the exact parent action target as well as its text.
- Before changing inherited ask text, read `references/upstream-ask-text.md` (all-parent diagnostic masking, retirement and live-feed proof).
- A card the chat is waiting on is often not linked to that chat (for example, a worker created a review card). It then gets no row of its own, so the waiting row's line must carry that card's live status, not just its title. Otherwise running work looks idle. When the user asks "why isn't that card shown?", check `wait_target` and the hydrated `cards[id]` before you look at session linkage.
- Row UI preference: keep navigation in the right-click menu (`references/row-actions.md`), but show bound Approve/Release and decline controls directly in the task panel; request text or navigation alone is not an approval interface.
- Color preference (David's explicit override): red means either a live human ask **or operationally overdue triage**. Every triage cause becomes red only after strictly more than 600 seconds in its current lifecycle episode; at 600 seconds exactly it is not age-escalated. Keep `needs_you` human-only, preserve actor/reason wording and every restriction, and never invent a human_request or execute a lifecycle action from age. Factor the shared backend episode rule and bounded next-threshold invalidation into both panel/card and linked-session canonical dot/stripe/counts, including Background and replicas; a stored canonical envelope must not mask overdue attention. Unknown/future source time remains unknown. Before the threshold, a triage/held card needing no human (`scope_stopped`, `decision_retained`, spend hold without `human_request`, creator-decision park) is blue with a plain-words detail naming who acts next ("waiting on this chat's agent to decide: <reason>"), never a bare "waiting". A wait on something already producing the result (CI, clock, running card) is light blue `#38bdf8` (row box, waiting pip, header dot), never grey or amber; a wait for a hub deploy (`wait_kind` deploy / `waiting_on` starting `deploy`) is purple `#a371f7` (panel `DEPLOY_COLOR`, session-tasks chip look `deploy`); stalled waits stay amber. Core `external_unknown` (missed poll, unread job) is not a failure: it keeps the producer colour on panel and session-tasks chips (`waitLook`); only `external_down` drops it. A stale/unknown source (stale replica, partial read, aged board data, expired Desktop cache) withdraws live authority (`wait_kind`, ETA, header dot, wait line) but keeps the last-known category as `last_wait_kind`, so a known CI wait stays light blue with `status unknown · last known: …` text (David: "they are showing up as yellow but they should be blue"). The same holds for every section `expireNativeWaits` demotes: a stale running card carries `last_wait_kind: 'agent'` (blue, `last known: running · …`), never bare amber. Feed lag past the 60 s client TTL makes this the common state, so fix expiry colour in the renderer now; never park a colour complaint behind producer-latency work. Row box and numbered waiting square must read the same category (`waitCategory`/`wait_category`); recompute the pip from effective rows on expiry, never spread the source snapshot's pip. Test chip looks for every wait_state, not just `external_running`. The model emits `wait_kind` per row, and on the header and pip only when every waiting row qualifies; the renderer just reads it. The coloured row box draws beside the title even when a live ETA renders: colour carried only by the right-column ETA is off-screen in a wide panel, so the wait reads uncoloured. Renderer tests assert the pip's computed colour for every wait kind × ETA state, never its absence.
- Fix hidden-blocker classes, not one reason code: inventory eligibility/claim/startup outcomes and trace local/replica evidence into the model and renderer. Every unfinished non-running row must explain why and who/what acts next; missing/stale evidence means unknown, not presumed worker contention. Show admission blockers as blocked/stuck without inventing a human ask. Test real producer-to-renderer paths plus recovery and stale-reason clearing: synthetic codes can pass while production never emits them. Keep immediate task recovery separate from the broader reporting fix.
- "The panel asked me the same question twice", an approval tile with only "A · Request changes", or "no Release button in this chat" (a card's ask is projected into one linked chat only) is a user-steps producer issue, not the renderer: read `references/duplicate-asks.md`.
- Renderer rewrites must keep the header's collapse caret (`data-panel-toggle`, persisted per chat, reopened by new needs_you/stuck keys). The hub-model cutover silently dropped it, and the audit test now asserts it.
- Before changing source-owner reload/lifetime or missing-session behavior, read `references/source-owner-lifetime.md` (genuine older coordinator, reader release, role custody and canonical ownership).
- When a fast lane special-cases a source state (absent session row, 404), run the full sweep on the same state and alternate `tick()` with `refresh_decisions()`: both lanes must yield the same `requests`. `inputs.read` falls back to a direct `actions.sqlite3` read when reconciliation raises, and a deleted chat's requests stay stored, so an empty fast value makes the ask flip every quiet sweep. Seed a real request, then `SessionDB.delete_session`; an empty store hides it.
- A compatible `HERMES_CORE_SOURCE` alone does not execute tests explicitly requiring core `tests.conftest` guards. Run remote-card composed cases through `plugins/user-steps/run-core-integration.sh --remote-card-composed` with an isolated landed core and real landed courier, then validate the hosted JUnit manifest with `composed_results.py`: all nine required cases and all selected cases must PASS with zero skips. Retain exact mods/core/courier SHAs and the job URL; standalone suite green with guarded-case skips is not acceptance.
- Before changing decision lanes or retry, read `references/cold-decision-admission.md` (cold recovery, typed admission refusal and bounded canonical refresh retry).
- Before shared human-attention predicates, read `references/partial-source-attention.md` (panel-local coverage rejection).
- When adding process rows to canonical publication, interleave a newer interactive `refresh_decision` inside background `runtime_inputs` on an initially empty bundle. A decision-only read can carry old processes with a newer canonical sequence; consuming the process-file stamp after that supersedes a birth capture leaves no timed retry. Require eventual birth publication without another source write, plus exit-race and ordinary controls, while preserving no HTTP runtime I/O.
- Heartbeats prove transport, not executor freshness. Read `references/source-expiry-proof.md` for expiry tests; `references/latency-and-freshness.md` for cold legacy caches.
- Before changing header freshness, read `references/last-known-header.md` (historical labels versus current trust and timestamp fences).
- Resolve settled retention before composing triage text: an owner-qualified `scope_stopped` receipt must not become “owner has not decided” merely because a later spend escalation exists. Preserve holds and unmet acceptance; presentation is not execution authority. Test real reader → reducer → mounted renderer, origin-order backfill, newer execution, genuine pending decisions and client expiry. Follow `references/waiting-row-legibility.md` for text-only correction and delivery proof. Any operational age overlay must not rewrite a settled disposition as an unanswered ask.
- Test observation-only invalidation with real replica SQL and canonical projections: hub/shepherd and origin-ledger rows can omit `source='replica'`, and selection can add `source='origin-obligation'`. Carry known pull clocks separately from semantic inputs without renewing computation/execution clocks. Qualify carriage by producer, owner and session, plus origin coordinates and binding ID for ledger rows; retain stale/status/version changes as semantic. Test shadow-only writes, legitimate clock regression, and an actual older producer publishing concurrently. Exercise `CoreReaders.linked/done` through `session_tasks`, not only a substituted linked adapter; distinguish replica-path proof from full ledger-cache and batching proof.
- User target: clicking a session paints its panel in under 500 ms (p95, installed Desktop); before working on click latency read `references/latency-and-freshness.md` §Producer design rules.
- An ask for an unfocused chat can exist in the backend without being painted; inspect both independently.
- Preserve selected-source fallback through every consumer layer: a cache can correctly admit an older surviving turn after a newer human holder releases while a hook silently reselects the stale higher-revision list row. Do not globally compare selected-source revisions again in the hook; test its actual output after canonical fallback, not only the cache.
- Before investigating done beside a queued decision, read `references/decide-status-proof.md` (outbox snapshot, read-only provider and actual idle-check coverage).
- The waiting-card hierarchy (a card nested under the card it waits on, shared blockers grouped) is a required feature David asked for twice; a renderer rewrite once deleted it silently. The backend owns it (rows carry their parent; the renderer only indents); every rewrite keeps a nested-DOM-order test.
- Before triage history hydration changes, read `references/triage-hydration-ownership.md` (listed coordinates, carried evidence and mutation-sensitive groups).
- Apply canonical request retirement precedence to off-list shared blocker groups as well as ordinary rows. Probe two children sharing a parent with preserved human fields and an owner-matched dismissed/answered request; an empty needs-you array must not coexist with a red group asking for the retired answer. Keep an open-request positive control and run core-backed model audits, which no-core CI may skip.
- Test recorded-decision dedup through both ask-row and line-row renderers: a live ask can share its card with an older answered-undelivered request. `showsDecision` must imply a drawn status line, and failed/unknown delivery must retain queue Check status/Retry even when it returns true. Exercise actual StepBox and mounted Panel actions, not only renderModel with a test-owned callback.
- Require a numeric, bounded replica sync timestamp before using a reported-running fallback; missing/future/non-finite values fail closed. Preserve real expired/non-running observation tests and kill the mutation that drops the producer-gap restriction.
- Use integer codepoint ranges for title emoji sanitization, not closed glyph regex lists: repo-wide runtime-notice guards intentionally reject private glyph classes. Keep Python and Desktop ranges in step and compare the replacement against the prior sanitizer over Unicode before claiming unchanged behavior.
- Retiring remote-answer delivery belongs only in the row's `decision` status line. Suppress the redundant `blocked · answered` placeholder, never clear an owner row's `detail` merely because delivery is pending. Exercise real Mirror.present → reduce_panel and actual DOM with running metadata, Stuck reason and unknown/stale rows; blocked-only fixtures conceal this regression. Golden header assertions use `header.label || header.state`, since a recorded answer can legitimately override the canonical state's display label.
- Before diagnosing an Action queue warning, read `references/action-queue-timeouts.md` (transport attribution, caller/admission budgets and safe read-only recovery).
- A choice click failing before POST (swallowed per-connection errors, user-facing error wording): read `references/latency-and-freshness.md` §Producer design rules.
- Strict canonical-source adapters must validate supplied collection types before defaulting: `value or []` turns malformed falsey objects, booleans, numbers and strings into a successful empty read. Test these through the real refresh entry point, plus recovery and positive omitted/empty-list controls; state the null contract explicitly. Mounted neutral-status probes must use the real reducer's never-started envelope (`unresolved`, `empty`, stripe `none`), not a fabricated running kind. Assert accessible labels/title as well as color so a neutral dot cannot announce Running.
- For decision-click timing, an empty `needs_you` section is not departure evidence when canonical user-steps requests are unavailable. Retain the pending timing until a mounted Panel commits a model with known canonical requests; test outage → recovered still-open ask → departed ask with real reducer fixtures. Consume once before fire-and-forget telemetry, and label React committed-render observation separately from GPU presentation.
- Before changing provisional receipt presentation or cleanup, read `references/provisional-decision-receipts.md`.
- Before changing hierarchy guides, read `references/tree-guide-styles.md`; attribute presence is not computed-border proof.
- Before owner-scoped reconciliation keys, read `references/membership-capture.md` (complete inputs, source modes, unknown fences and memo composition).
- Before standalone feed profiling, read `references/feed-attribution.md` (pass scope and failure gates).
- Before exact inclusion telemetry, read `references/exact-inclusion-custody.md` (immutable wire custody, actual ASGI writes and loss accounting).
- When expiring cached task/diagnostic rows, test header pips/counts/wake colors and collapsed presentation as well as row removal. Preserve recorded-decision coverage: `showsDecision` must match the effective rendered model, or the companion queue can suppress a status the panel erased. Retain owner-qualified read-only `open_process` inspection. Run the public dependency-only Desktop glob too; `HERMES_DESKTOP_DIR` can be a standalone React/jsdom installation, not a core checkout.
- An Aurora `block_kind=dependency` row is CARD from its `upstream` edge, never UNKNOWN. Its `wait.waiting_on` is the worker's prose note, not the wake trigger (only canonical clock/CI/deploy/PR text wins). Parents resolve from owner-fenced same-bundle listed rows (`listed_task`) under hydration, since Aurora card detail omits `upstream`/`block_kind`. Unread CI (`external_unknown`) is not a stall. Replaying `/changes` locally is NOT the served computation: the payload strips `cards` hydration, so served-only gaps (hydrated `links.parents` paths) need tests modeled on the hydrated shape, then a live re-read after deploy.
- Before changing waiting-row layout, read `references/waiting-row-legibility.md` (what each row must show, elapsed-suffix visibility).

- When decoupling canonical decision reads from board sweeps, order and merge the two components independently; a fast decision read must not advance board `computed_at`, revive execution leases, clear carried/restored trust, or overwrite a newer component with an older batch. Test a genuinely blocked unrelated reader, forget/lineage races, resume/restore sequence continuity, unchanged-input no-churn, and read-failure retry plus heartbeat freshness exclusion. Read pending resolution through the real owner-scoped ActionStore without mirror reconciliation; keep full-sweep reconciliation as the default. Source/DOM success still requires simultaneous native operation/model proof after deployment.
- Before capturing or judging native proof (remote answers, empty/missing-model states, disposable asks, pending/answered captures, verifier placement), read `references/native-proof.md`.
