# G6 status/outcome caller inventory

## Migrated status callers

| Caller | Status authority | Empty / unknown | Owner boundary |
|---|---|---|---|
| `session-repair/scan.py:Sources.outcome_rows` | Persisted `session_state.body`, ordered by store rev; no `outcome-audit` command | Missing schema/read failure propagates to scanner error, not a fabricated empty audit | Served `state.db` only; publication profile must match home |
| `Sources.chat_obligations` | Published session execution/passive fields, linked cards and asks | Missing publication or unknown coverage raises; known empty is false | Compression alias lookup in same served DB |
| `red_no_ask_findings` | Published card `red`, `resolution`, `blocked_on`, source freshness and bound asks | Missing/unknown publication cannot authorize a red nudge | Exact local `board/id` canonical key; no bare remote-id lookup |
| `quiet_chat_findings` (including exact-target revalidation) | Published `header.status`, cards, asks, coverage | Unknown skipped; never falls back to `sessions.outcome_json` | Publication tip/alias from served DB |
| `coach/reply_check.py:session_human_asks` | Published open `asks[]`, card title, owner-qualified binding and rev | Known empty returns `[]`; absent/unknown raises into existing fail-open gate handling | Same-home alias lookup; remote keys are preserved |
| `ask-gate/core.py:projected_cards` → `linked_state`, `linked_cards` | One persisted lineage publication, all linked cards, same rev | Known empty `([], True)`; absent/unreadable/unknown `([], False)`; no raw-board fallback | Remote/local cards with equal ids remain distinct keyed rows |
| `ask-gate/core.py:waiting_on_david` → denied-wait gate | Canonical `blocked_on=human`, `red`, resolution and source authority | Unknown cannot assert a human wait | Owner-qualified rows, no merging by bare id |
| `ask-gate/core.py:card_status` → deterministic judge / equivalence evidence | Published card lifecycle, keyed across served publications | Unrepresented ids unknown; ambiguous bare ids omitted | Exact key accepted; equal remote/local ids cannot overwrite each other |
| `ask-gate/core.py:render_cards` → pre-LLM linked-card digest | Published lifecycle plus explicit store rev | Renders supplied unknown, never fetches replica | Canonical key shown for local and remote cards |
| `ask-gate/__init__.py:_warm_projection` | No-op compatibility entry point | No cold status producer, thread or wait budget | No owner lookup |

The small `persisted_state.py` adapters in each plugin read core-owned tables in
query-only `mode=ro`, never construct a `SessionStateStore` (which would create a
writer), collect, reduce, poll, or apply a consumer freshness clock. Profile
identity is checked against the served path. `computed_at` is not an expiry.

## Retained non-status evidence (not permitted to override publications)

- Repair `state_conn` session metadata, message ids/timestamps, stop markers,
  `_red_chat_live`, writer leases and `nudge.py` delivery receipts: custody,
  deliberate-stop protection and exact-target write revalidation. They do not
  paint a session or synthesize an outcome.
- Repair board/task/run/event/comment/worker-pool reads and progress snapshots:
  diagnostic inputs for repair hypotheses (`BS-*`), completion-grace and
  no-progress predictions. They are not persisted SessionState replacements.
  Their diagnostic thresholds/snapshot retention remain, not status TTLs.
- Repair `Sources.bundle` uses query-only `raw_evidence.read` for raw task and
  dependency evidence, without constructing `Feed`, reading panel inputs or
  calling its reducer. It retains the shared chain-reference parser and reader
  owner/board selection, hop/card limits, running/terminal stopping and errors.
  Tests `test_raw_evidence.py` prohibit producer construction and panel reads,
  retain real linked/unlinked dependencies and error recovery, and exercise the
  traversal bounds/cycles. `test_readonly.py` retains byte/write/handle guards.
- Ask-gate local `human_request` content (drop-probe warning/history), newer
  waiting comments and completion `result` prose: ask wording/history and
  action-equivalence evidence only. Canonical lifecycle/ownership still decides
  the status; remote ids never read a local board. `placed_copy` retains raw
  placement custody events but `render_cards` no longer calls it to fetch status.
- Coach tool-log `session_outcome` parsing: evidence of whether an actual call
  armed a wake or proposed equivalent choices; not a session status read.
- Coach `root_cap.py` task lifecycle lookups: capability-owner admission and
  retirement fences, not chat outcome/status rendering. No capability fence is
  relaxed by the status migration.

## Remaining scope / verification gaps

These are **not claimed migrated** by this patch:

- Coach `stalled_goal.py` reads raw task lifecycle as a repair diagnostic. It
  must not be reused as a session-status producer.
- Ask-gate `superseding.py` / `physical_asks.py` read task lifecycle while
  reconciling historical action equivalence / physical-ask contracts. These
  are still raw action-domain evidence, not canonical session status surfaces.
- `card_status` can only certify cards represented in a session publication;
  a bare mentioned card with no publication remains unknown (no inventory or
  live-board status fallback). Inventory does not contain completed cards.
- Historical consumer projection warming, SQL watch predicates, id-only dedupe,
  replica fetching and recency truncation have been replaced by persisted-core
  contracts. Core owns the complete linked set; the consumer no longer silently
  drops old or overflow cards. `session.watches` still renders pending checks but
  never contributes open work or human authority. Forwarding events still render
  placement custody; only the separately published owner-qualified card supplies
  its lifecycle.
- Raw notice-only metadata is retained for cards represented in the publication.
  Core's collector can omit touch-only subscriptions altogether. Standalone
  notice-history rendering for such omitted cards is not qualified here; do not
  claim every historical notification remains listed.
- Core-backed whole coach runs hit the existing live-home guard when Git follows
  this isolated core worktree's `commondir` into deployment `.git`. The guard was
  not relaxed. A whole core-backed repair run exceeded its 210-second bound
  after reporting 20% progress; its full-core suite is not claimed green.
- `test_g6_core_publication.py` drives real `SessionDB`, board writes, core
  collection/reduction and `SessionStateStore.recompute`, then calls actual
  ask-gate `linked_state`, `card_status`, `l1_block`, coach `session_human_asks`,
  and repair `outcome_rows`/`chat_obligations`. It also proves named-profile
  identity agrees with core despite a conflicting process `HERMES_PROFILE`, and
  checks timer-only schedule-column readback and a core-published completion.
  Repair's full diagnostic/nudge entrypoints are not independently qualified by
  that small integration test.

## Verification (workspace only; no deployment or commit)

- Whole ask-gate with this core: **1918 passed**, no skips (153 s).
- Whole ask-gate without core: **1804 passed, 114 skipped** (111 s).
- Whole coach without core: **3487 passed, 5063 skipped** (193 s).
- Whole session-repair without core: **168 passed, 19 skipped** (7 s).
- Core-backed focused publication/read tests pass, including the actual three
  consumer modules. Pure reader fixtures retain missing/corrupt DB, aliases,
  unknown versus empty, equal remote/local ids and revision checks.
- Whole-suite JSON summaries and raw logs are in the task-private scratch under
  `verified-core`, `verified-no-core-ask`, and `verified-portable`; skipped tests
  are not claimed as core-backed evidence.

The general adapters require explicit complete coverage for all six canonical
base sources and every additional published source. Missing coverage cannot
certify an empty read. The red-no-ask adapter has one explicit exception: core's
exact `cards={coverage: unknown, reason: card_status_unavailable}` execution-phase
marker does not erase a positive published red diagnosis. It still requires a
known header, complete other sources, and a live, red, unresolved target. Other
unknown-card acquisition reasons fail closed. They splice
`session_state.next_change_at` like core's own reader; store timer-only renewals
need not rewrite `body`. Completed published cards no longer keep
`chat_obligations` true. Newer incomplete publications cannot revive an older
card-status verdict.

## Qualification rework: real publications and owned handles

- Seed a real `SessionDB`, including session identity before messages (the actual
  schema enforces foreign keys). Publish through `SessionStateStore.recompute`
  with the real collect/reduce/store path; do not restore `outcome_rows` fixtures
  or a legacy `outcome_json` fallback. Refresh publications explicitly when a
  test changes evidence before exact-target revalidation.
- Seed runtime mocks after constructing `Env`, and isolate hub lookup, gateway,
  scope and acquisition caches so a fixture never scans the ambient hub.
- Track every fixture-created `Sources`, including repeated scans; retire all
  readers before closing the owning `SessionDB` and board writer. Autouse cleanup
  also covers directly constructed environments. Closing is idempotent, and a
  regression checks eight readers plus both writers are unusable after close.
- Core can create `kanban_owner_` attribution sessions while creating cards.
  These are not human chats or notification recipients; quiet-chat and alive-chat
  selection explicitly exclude them.
- No safety test was deleted. The stored-outcome revalidation test was renamed
  to stored-publication revalidation. Five additional negative publication cases
  cover acquisition uncertainty, unknown controls, stale source, non-red status
  and committed resolution; one additional case covers fixture handle cleanup.

Qualification artifacts are under task-workspace `g6-repair-rework/`:

- `focused.json`: 149 passed, exit 0.
- `remainder.json`: regression selection for failures found by the first full run.
- `full-final.json`, `full-final.log`, `full-final.xml`, `full-final.exit` and
  `full-final-logs/`: **725 passed, zero failures/errors/skips, exit 0, 693s**.
- `test-inventory.json`: original test-function names retained except the explicit
  outcome-to-publication rename; six additional collected cases explain the
  original 719 to 725 collection increase.
- `full-limits.log`: unchanged soft FD limit 4096. Fixture cleanup does not raise
  the limit. FD samples are diagnostics, not a claim that core's process-wide
  file caches hold zero descriptors.

Canonical final invocation, from `mods` (core exactly
`e74438b6f9d73ec8270056078df07df3df886754`, standalone checkout):

```sh
PYTEST_ADDOPTS='--tb=short --durations=30 --junitxml=/home/ubuntu/.hermes/kanban/workspaces/t_01a21ff85e541a95/g6-repair-rework/full-final.xml' \
  scripts/test-all --exact -k plugins/session-repair --hermes-core ../core-g6-test \
  --timeout 1200 --output-dir ../g6-repair-rework/full-final-logs \
  --json ../g6-repair-rework/full-final.json
```

This qualifies the canonical suite's isolated interpreter, not a deployment or
live runtime activation.
