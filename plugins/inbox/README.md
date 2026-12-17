# inbox

A Hermes Inbox: Hermes posts **proposals of work** you can read, run with one click, reply to, or archive. It shows as an **Inbox** section in the Desktop left pane, above Blocked.

Each message is a real session. It has the normal transcript, can be resumed and lives on its gateway. It is created hidden, so it stays out of Recents. Its first message (role `assistant`) is the proposal: what Hermes found, the evidence, and the exact instruction **Do it** will send.

| State | How it gets there | Where it shows |
|---|---|---|
| open, unread | `inbox_post` / `hermes inbox post` / `POST /items` | Inbox section, bold row + accent dot |
| open, read | you open it (any door that focuses the chat) | Inbox section, plain row |
| accepted | **Do it** (sends `accept_prompt`), or you type any reply | un-hidden → a normal chat in Recents |
| resolved | a typed card's `resolve` action (Approve, Skip, Edit…) | archived view; decision readable via `outcome(key)` |
| archived | Archive button (sidebar row hover or `/attention` card), `hermes inbox archive`, or the normal session archive | archived view (restorable) |

The card ends with the full **Proposed:** prompt, or, when the poster passes `prompt_label`, one line **Do it:** <label> (Do it still sends the whole prompt).

Re-posting with the same `key` updates the open message (new assistant note, title, prompt; marked unread again) instead of adding a duplicate. Once you replied to it (accepted, not archived), a re-post with that key lands in that chat as an unread update instead of opening a second card; after Archive the next post is a new card. At most 20 open messages are kept. Past that, the oldest read ones are archived.

## Interactive items reads

Ordinary `GET /items` serves warm and dirty SWR hits immediately. A cold or
expired read waits at most 200 ms for a shared background refresh, then returns
an explicitly marked `cache_state: warming` (empty, `asks_ok: false`) or `stale`
snapshot. The refresh continues and pushes `swr_changed` when content arrives;
upstream latency does not tie up the HTTP pool. Snapshot age is not reset by
invalidation. `?refresh=1` remains an explicit canonical read and can take longer.
Watcher startup runs outside the response path. `?include_asks=0` retains its
separate cache identity.

Tests: `tests/test_api.py` exercises slow cold/expired/dirty HTTP reads, refresh
singleflight, generation isolation, forced freshness and slow watcher startup.

## Store implementation layout

`store.py` remains the public, path-loadable facade, including existing private/test
helpers and mutable configuration. Its implementation is divided by responsibility:

- `store_tasks.py`: Aurora Kanban client selection and refusal-task routing.
- `store_posting.py`: ordinary and conditional posts.
- `store_policy.py`: refusal recording, mute history, Junk and archive-key release.
- `store_queries.py`: snapshots, list/get, social discovery/backfill and capacity.
- `store_actions.py`: acceptance, archive, typed actions, riff and settlement.
- `store_discussions.py`: discussion sessions, pending actions and seed construction.
- `store_projection.py`: public item projections and transcript formatting.

These are private source components, explicitly compiled into the facade namespace,
not independently imported entry points. This preserves the existing arbitrary-name,
unregistered `importlib` loading contract, per-load locks/caches/sentinels, patched
facade globals, exception identity and facade-relative sibling paths. Tracebacks name
the owning component file. Mixins only organize methods; their bodies are unchanged.
Keep the small admission/mute guards and storage plumbing in the facade.

When changing a component, also update `store.py` (or reload the plugin process):
existing plugin/dashboard loaders use the facade's mtime as their cache key.
`tests/test_store_facade.py` covers unregistered loads, independent state, live global
lookups, source ownership and the 800-line file-size limit; the existing Inbox suite
continues covering behavior through the facade.

## Backlog-drift warning

Lane Deck telemetry (`backlogDrift`) and portfolio health (`backlog_drift`)
warn when discover is enabled and the lane closes at least 10 cards in 24 hours
or measures at least 100,000 live tokens/minute, while an open flagship/pilot
or priority >=2 card has had no observed progress for more than two hours.
Closures are a churn proxy, not attribution of every card to discovery.
The existing paged CP card reads supply observations; no per-card polling is added.
Explicit `last_progress_at` is preferred; `updated_at` is the conservative fallback.
Missing/invalid timestamps, terminal cards and other lanes do not trigger it.

Guardian advice recommends only `discover: off` and addressing the stalled card.
This is warning-only even in auto mode: viewing a lane never writes policy,
changes concurrency, or disables build, accelerate or retro_hygiene. Guardian
mode off suppresses suggestions but retains health telemetry. Existing Guardian
suggestions and stronger health errors are preserved.

Tests: `tests/test_backlog_drift.py` covers thresholds, progress and terminal
controls, read-only Guardian modes, full/compact projection and existing CP-read
integration. Run the complete suite with `scripts/test-all --no-core --exact -k plugins/inbox`.

## Three-Column lane controls

Lane chat identity comes only from CP `GET /v1/lanes` → `lane.session_id`.
The `/loops` projections preserve this binding for configured and CP-only lanes.
`POST /lanes/{lane}/ensure-session` is a read-only compatibility resolver: it
returns `{ok, created: false, session_id, contract, context}` or an error for a missing/unbound lane.
`contract` reports local OPTIMIZE.md and active spec availability (present/missing/unavailable),
not semantic alignment or freshness versus remote main. `context` carries the override workflow.
The registered `pre_llm_call` hook supplies this context only to CP-bound Desktop/TUI lane chats
(not workers or title/cwd lookalikes), using a 60-second lane-binding read cache.

Use the registered `lane_contract` tool with `action: status, lane: <lane>` to inspect it.
When the user explicitly overrides a lane invariant or product direction, use
`action: update, lane: <lane>, requirement: <exact new direction and rejected alternatives>,
idempotency_key: <stable per-turn key>`. This files a priority-1 builder card owned by the
canonical lane chat, requiring a merged PR updating OPTIMIZE.md / affected active specs and
reconciling contradictory backlog cards. It never edits live repo files or hub-local skills.
Retries must reuse the key; ambiguous POST failures are not retried internally.
Discussion of options alone is not approval to realign. Repo specs + Kanban cards are the source
of truth. Optionally set only `discover` off through existing lane policy while realigning,
recording its prior value and restoring only your own change after merge; the helper never
silently pauses/resumes the lane or changes other policy dials.
It never scans session titles/cwds, creates or unarchives sessions, moves cards,
or archives historical `project_inbox_*` sessions. CP owns lane-session creation.
Desktop lane clicks and Discuss in Lane Chat resolve this binding afresh; Discuss
only opens the addressed chat and prepares a draft, never dispatches a turn.
Recent-session metadata may decorate the bound chat but cannot select its ID.
The separate social first-turn workspace association (`chat_routing.py`) is not
lane chat discovery and remains unchanged.

Binding regressions: `tests/test_lane_controls.py`, `tests/test_repopt_bridge.py`,
`desktop-plugins/inbox/test/discuss-lane-chat.test.mjs` and
`desktop-plugins/inbox/test/three-column-lane-deck.test.mjs`.

All paths below are relative to `/api/plugins/inbox`; the existing dashboard
authentication and optional `profile` routing apply. Work runs off the event loop.

- `PUT /lanes/{lane}/role-frequency`: `{preset?, dials?, ttl_seconds?, approval_overrides?}`.
  Dials use CP keys `build`, `accelerate`, `retro_hygiene`, `judge`, `discover` and
  `off|low|med|high`. Inline edits preserve other effective dials; presets replace
  the policy. Approval overrides use independent `critic_promoter`/`vetter` keys,
  `{limit_usd: "ask_all"|5|15|30, ttl_seconds?: 1..31536000}`; role null clears it.
  CP stamps `operator:desktop`. CP is saved first, then one locked
  `cron.jobs.update_job` rewrites `repo-manager-{lane}` (off disables; low/med/high
  use 120/60/30-minute intervals). Delivery stays local and unattached. Either
  failure returns an error; retry reconciles. This is not a distributed commit.
  A policy TTL expires in CP; no background cron-expiry reconciler is installed
  by this bridge, so the displayed cron schedule is the last explicit selection.
- `PUT /lanes/{lane}/throttle`: `{mode, max_concurrent_runs?, ttl_seconds?}`. `elastic` clears the cap (unlimited, the default); `pinned` sets any integer limit >= 0 (no 32 ceiling). Legacy `target_share_pct` is ignored.
  Modes: elastic (null cap/TTL), pinned, burst (requires TTL), paused (cap zero),
  override_ci_guard. Caps are strict integers 0..32; TTL is null/7200/21600/86400;
  share is 5..60. Non-elastic selections use CP's existing human `no-throttle`
  and `pin-red` markers: watch-main honors these pins. This
  means pinned/burst also bypass automated red-main throttling under the current
  shared marker contract. TTL expiry returns to elastic, not an earlier cap.
  Target share is persistent. Cap-zero pause is distinct from the CP pause-epoch
  API; this endpoint never resumes an independently paused lane.
- `POST /lanes/{lane}/trigger-role`: `{role, idempotency_key?}`. Accelerate/retro
  reuse the guardian's active-card dedupe. Scout/probes require a per-click key
  (1..128 characters), enqueue one bounded default-profile worker card and return
  `{ok, card_id, session_id}`. Session ID can be null until a worker binds it.
  Ambiguous POSTs are not retried internally.
- `GET /lanes/{lane}/role-logs?role=accelerate&session_id=...&limit=80` returns
  `{ok, runs, session_id, entries}`. Limit is 1..100. The latest CP run is selected
  by default; an unbound latest run has empty entries. Explicit sessions must be
  in the lane/role run list. Tool/reasoning/mutation/completion entries are
  normalized from the latest chronological message page (`channel=all`). This
  is a polling snapshot, not SSE. Probes uses the CP `all` filter then selects
  probes locally because CP has no probes filter.
- `/loops/view` additionally projects existing `role_timeline`, `active_meta_ops`
  (including measured numerical summaries), `waiting_on_you`, `working_now`,
  `working_soon`, `live_tokens_per_min`, `throttle_attribution` and
  `approval_overrides`. Unmeasured token rate remains null, never fabricated.
- `/loops/view` defaults to the compact Lane Deck projection; `compact=0`
  explicitly selects the full explorer document. Explorer-only command documents,
  chronology, per-card ROI runs and telemetry drilldowns are omitted without
  modifying the shared full-view cache. `#/loops` requests `compact=0` and retains full telemetry.
  `/loops` enrichment also supplies a compact `deck_view` per configured lane,
  seeded before session metadata hydration. Forced portfolio refresh preserves
  stale view snapshots for concurrent SWR reads; `view?refresh=1` serves the
  bounded cached snapshot and schedules one background revalidation. Cold/expired
  caches still compute synchronously; internal post-mutation force-refresh stays synchronous.
  Regression coverage: `tests/test_repopt_bridge.py`, `tests/test_repopt_routes.py`
  and Desktop `aurora-push.test.mjs` / `three-column-lane-deck.test.mjs`.

Tests: `tests/test_lane_controls.py` exercises bridge calls, validation, CP-before-cron
failure/retry, actor attribution, bounded dispatch, log scoping and real FastAPI routes.

## Social cards (`thread` field)

A typed card whose fields include `thread` (a JSON list of turns `{author, self, text, url, target}`, oldest first)
is rendered in the full-page **Attention Inbox** (`/attention`) directly from the item's fields (`SocialCardView`): a
chat of the thread (older turns folded), the selected option as a draft bubble, `option_N` texts with `option_N_angle`
labels (`1…9` option hotkeys), an optional one-line `summary`, and `grounding`/`sources` under "Why this reply". New
posts write visible plain markdown directly to the session transcript (body, previews, actions line), while a read-only
`::social-card` transcript directive fallback renders historical sessions stored with `::social-card`. Tests:
`tests/test_social_card.py`, `desktop-plugins/inbox/test/social-card.test.mjs`.

**Raw readers** (scripts that read a card's stored message from `state.db`, like the x-reply watcher's readback)
should call `store.plain_message_text(content)`: new plain-markdown messages pass through unchanged, and historical
`::social-card` messages have their hidden HTML comment unwrapped and unescaped so every render path returns the exact
plain text (`test_plain_message_text_inverts_every_render_path`).

## Producer settlement

A producer reports the terminal result of an **existing** decision without impersonating a
user action, reposting a status as a new decision, or treating Archive as resolution:

```sh
hermes inbox settle SESSION_ID --key KEY --poster POSTER --outcome posted --body 'Result details'
```

Python: `Inbox.settle(session_id, key=key, poster=poster, outcome=outcome, body=body)`.
Session ID, key and stored poster must match exactly (no normalization). Outcomes are
`posted`, `vetoed`, `expired`, `failed`; body must be nonempty and at most 20,000 characters.
The result has exactly these fields:

```json
{"status":"resolved","session_id":"SESSION_ID","key":"KEY","state":"resolved","outcome":"posted","resolved_by":"producer:POSTER"}
```

`status` is `resolved`, `already-settled` (same outcome retry), or `skipped` (a user
archived/resolved the item). Skipped results return the **stored** outcome/attribution,
including nulls, not the requested outcome. For a still-hidden archived review with a
frozen typed `veto` prompt action, a producer's exact-identity `vetoed` settlement also
records a separate `handled_archives` receipt and returns `handled_archive:true`.
This is a producer acknowledgment, not a fabricated user action: the item and transcript
remain byte-for-byte unchanged, Archive still blocks the same key, and the strict junk
audit still reports the untouched archive. Only the consecutive-ignore classifier treats
the acknowledged veto as a handled review instead of noise. Generic/status archives,
visible conversations, non-veto results and independent Junk mutes are unchanged.
Producers must only acknowledge vetoes they actually honored; archive alone supplies no
editorial motive or global pause instruction. Success exits 0. Runtime errors exit 1 with
JSON `{status:"error", error:CODE, session_id, key, message, exception_type}`. Missing
arguments exit 2 with JSON `{status:"error", error:"invalid_arguments", message}`.
`SettlementError.code` identifies `invalid_key`, `invalid_poster`, `invalid_outcome`,
`invalid_body`, `not_found`, `key_mismatch`, `poster_mismatch`, `session_missing`,
`outcome_conflict`, or `pending_action` (retry when the in-flight user action finishes).
Other runtime failures use `settlement_failed` with the core exception type/message.
Active-turn leases and closed/compressed-session guards remain enforced: retry active
turn conflicts after the turn ends; do not silently redirect an exact-ID settlement to
another session. No tool or REST settlement endpoint is added.

Open or accepted items become resolved, leave the open Inbox, and gain one assistant
**Update** containing the result. Accepted/visible conversations stay visible. Hidden open
sessions are archived as part of settlement. Same-outcome retries do not alter the Update,
body or timestamps. Only `failed` → `vetoed` is a permitted correction, adding one new
Update without replacing unrelated conversation messages. A user-archived visible chat is
not corrected. `outcome(key)` exposes `resolved_by` and `resolved_at`.

On Aurora-primary homes, outcome reads treat the Inbox store as the authority for recorded
decisions and lifecycle. Session snapshot enrichment still reflects sidebar changes when
readable. If the session/message API raises typed `AuthorityRefusal` (including an unowned
legacy session or a foreign physical owner), the decision remains readable with
`"session_snapshot": {"status": "unavailable", "reason": "authority_refusal"}`. The stored
lifecycle is retained rather than inferred archived from an unreadable session. `revision`,
`message_count`, and `last_message_id` are then null: this is not a CAS/mutation snapshot.
No alternate-owner retry, local session fallback, or ownership mutation occurs. Missing keys
remain not found; Inbox-store errors and non-authority session errors still fail closed.
Conditional posts and settlement do not opt into this degraded read.

Tests: `tests/test_aurora_primary.py` covers unowned/foreign-owner refusal, recorded decisions,
no message hydration or mutation, strict writer snapshots, missing keys, Inbox-store errors,
message refusal, and non-authority session errors.

Update, session finalization and sidecar attribution share the existing attached SQLite
transaction. Exceptions/process interruption before commit roll back together; retries
following commit are no-ops. As with conditional posting, SQLite WAL does not guarantee
cross-file atomicity under host power loss; this is not a power-loss recovery protocol.
Tests in `tests/test_settle.py` use real temporary Inbox/session databases, including
CLI processes, concurrent retries, migration, injected append/finalization failures,
process death before commit, user dispositions, active-turn protection and correction.
No live Inbox probes are used.

## What belongs in the Inbox (and the noise breaker)

The Inbox is for **decisions only David can make**: spend, an irreversible action, a judgment call. A failure an
agent can fix (red CI, a broken job, a stuck card) goes to a **Kanban card** (assignee `default`), not here, and a
card never duplicates a Kanban card that is already doing the work. Routine status goes nowhere.

**Ask contract (every door).** `post()` is the one gate for the tool, `hermes inbox post`, REST and any replica
apply. A post must name a registered `poster` (`posters.yaml`; local extras in `<home>/inbox/posters.yaml`; the
family is the text before `·`, so `kanban · <title>` is `kanban`) and carry `ask={interaction, why_human, action}`
(`approval|credential|publish_as_david|physical|preference`), except cards whose type has `resolve` actions. Agent-owned
families (`kanban`, `cron`) list the decision types they really post (no `*`), and their resolve-typed
titles still go through the status/defect wording check (`content_status`/`content_defect`; quoted third-party
text such as a reply draft's tweet is skipped). Their non-resolve asks count only when derived from the card's `human_request`. Test
or status wording (`TEST`, `scratch`, `CTESTLIVE`, `9999-..` dates, `failed`/`expired`/`X DM sent`), an
unregistered or type-forbidden poster, a missing ask, and any write to the real inbox under pytest/`HERMES_TEST`
are refused. A refusal is never silent: it becomes a Kanban card (`inbox-refused:<family>:<key>`; repeats are
comments) and the poster gets `AgentOwnedPost`. An `ask_missing`/`ask_invalid` refusal names the retry shape (`ask={interaction, why_human, action}`) in the error and the Kanban copy, so the calling agent reposts with `ask` instead of leaving a real owner ask on the board. A `kanban` poster inside a worker whose card has a valid `human_request` gets `ask` filled from it (`user_terminal`/`physical` -> `physical`, `reply` -> `preference`, `external` -> `approval`). `@handle` markers are test junk too: `scratch` anywhere in a handle, or a standalone `test` segment (`@test`, `@acme_test2`); `@latest`, `@contest`, `@testarossa` pass. **The poster label is bound to the runtime.** Inside a Kanban worker (`HERMES_KANBAN_TASK`, or `HERMES_KANBAN_WORKER_TASK`, which is what a worker's shell children keep; any door) or a cron run (`HERMES_CRON_SESSION`), a declared `cli`/`desktop`/`oneshot` poster (the unrestricted `*` families) is re-labelled `kanban · <declared>` / `cron · <declared>` before admission, so the kanban/cron type lists, the self-attest rule and the defect wording check apply; the refusal Kanban card names both labels. The declared label stays for project routing. Restricted posters (social, slack) keep their own bounded type lists. Without those markers nothing changes. `tests/test_poster_conformance.py` scans hermes-mods, daveey/hermes
and hermes-hub call sites (`HERMES_POSTER_ROOTS` overrides) and fails on a literal poster that is not registered.
Nested `.claude/worktrees/` and `.worktrees/` copies are excluded: they are not live producers.
Other `.claude` sources and unregistered posters in authoritative files remain checked
(`tests/test_poster_scan_worktrees.py`).

**Noise breaker v2** (`store.py`, `MUTE_AFTER` = 2, `MUTE_WINDOW_S` = 7 days, keyed by poster *family*, poster-less
posts counted): when a family's last 2 closed cards in the window were archived with no action, a new card is
refused with `PosterMuted` and one Kanban card `inbox-muted:<family>` is filed. Updates to an already-open card
with the same key still go through. After fixing the producer: `hermes inbox unmute '<family>' --fix-commit <sha>`
(a commit SHA or GitHub commit URL is required and recorded). David's decision resets the streak: a resolved card,
or an accepted card whose outcome is a type-specific action (`post` on an X draft, `draft`, `send_1`). A generic
`do_it` or an accept with no action id does not, except on an agent-owned family's (`kanban`/`cron`)
card that carries an ask: admission only lets those carry a human_request-derived ask, so accepting it is David's
decision and resets the streak (`tests/test_kanban_family_mute.py`). Every `PosterMuted` refusal, on both the normal and the
conditional (`if_absent`/`expected`) path, goes through `_check_mute`/`_check_junk_mute`, which file the owner
card first; an AST test in `tests/test_mute_paths.py` fails on any other `raise PosterMuted`.

**Junk** (`hermes inbox junk <session_id>`, `POST /items/{id}/junk`, the trash button on a Desktop row): archives the
card, mutes its family + key prefix, and files a five-whys Kanban card (`inbox-junk:<family>:<prefix>`) with the
card's snapshot. The daily `inbox-junk-audit` cron (`junk_audit.py`) opens one Kanban card per poster family that
still shows junk.

**Junk guards** (bb-ce4c46ed94; each earlier fix blocked one sender by name and the next one got through):
- *Archive sticks:* when the newest card with a key was archived with no action, a re-post of that key is refused
  for `ARCHIVE_STICK_S` (14 days) and filed as one Kanban card (`inbox-archived-key:<key>`).
  `hermes inbox unarchive-key '<key>'` releases it for a genuinely new decision.
- *Every post needs a registered sender:* the agent tool derives one from its session row. If that row is
  missing or unreadable and no explicit `poster` is supplied, it refuses with `poster_unknown`, logs the
  refusal, and stores no Inbox card. Pass a registered `poster` or post from a session with a row; runtime
  cron/Kanban binding and agent-owned ask rules still apply. Other transports' poster-less keyed posts
  receive `key · <prefix>` and are refused as `poster_missing_keyed`; unkeyed posts are refused as
  `poster_missing` (`AgentOwnedPost`, a `ValueError`). There is no registered `agent` fallback family.
- *Per job, not per card:* `kanban · <card>`, `desktop · <chat>` and `oneshot · <x>` count as one sender each for the
  noise breaker (`poster_group`); `cron · <job>` is already per job. Key-family senders are never muted: those flows
  are one key per item and are covered by the archive rule.
- *No test/probe cards:* titles/keys that look like tests or probes (`TEST:`, `e2e routing probe`, `SCRATCH`,
  `safe to ignore`, keys like `x-post:TEST3`, `bsky-routing-probe:`) are refused (`JunkPost` for the
  early junk guard, `AgentOwnedPost` / `content_test` for policy-only matches), and so is any post
  from a pytest run (or `HERMES_INBOX_TEST=1`) into a real `~/.hermes` / `~/.bb-hermes` home.
- *Detection:* `junk_audit.py` (existing daily hub cron) reads `hermes-hub inbox --all --json`.
  `strict_counts` reports **every** untouched archive, test/status card, and poster missing from shipped
  `posters.yaml`, plus their union (`junk_items`). Publication drafts are not exempt. Legacy streak/repost
  diagnostics stay separate; admission's mute threshold is unchanged. `strict_findings` identifies each row.
  The seven-day scope includes cards created in the window **or** older cards archived in it. Archive freshness
  uses `resolved_at` within 24 hours, not creation or replica `updated_at`. Unknown decision times are counted
  as a coverage gap, not guessed fresh. Output states exact bounds, retained-input count, shipped-registry
  scope (remote extras not observed), and title/key/action scope (body only when supplied).
  Fresh findings reuse `inbox-junk-audit:<family>:owner`; new evidence is appended once and read back. A done
  owner's already-recorded evidence is not refiled; genuinely new evidence gets a deduplicated successor.
  Failed creation, missing IDs/readback, or failed refusal draining reports an error and exits nonzero.
  `--dry-run` does not file cards, drain refusals, or mutate Inbox history.

Why this is separate: the old audit copied the operational consecutive-archive rule, so accepted rows hid
scattered archives and single archives never met its threshold. Creation-only freshness also missed delayed
archives. Existing tests checked muting, not the strict acceptance metric. `tests/test_strict_audit.py` covers
single/scattered and delayed archives, missing timestamps, test/status/registry union counts, legitimate
publication/spend/login asks, actual UTC-midnight dedup, active/done owner lifecycles, and filing/drain failures.
These are isolated fixtures, not permission to inject synthetic cards into a live Inbox.
Tests: `tests/test_store.py` (streak, reset, sidebar archive, window, re-key), `tests/test_mute_paths.py` (CLI, tool, REST).

**Agent-fixable refusal** (`store.agent_fixable_reason`): before any card exists, a post from an agent-fixable
poster (`AGENT_FIXABLE_POSTERS`, today `kanban-dispatcher`) or whose Do-it prompt tells an agent to fix and unblock a
Kanban card is refused with `AgentFixablePost` (a `ValueError`, same CLI/tool/REST handling). Such state goes on the
Kanban board (comment or fix card). The noise breaker only fires after David archived 2 cards; this needs none.
Tests: `tests/test_mute_paths.py::test_agent_fixable_posts_refused_before_any_card_exists`.

## Social chats and cards go to the `pr` project

Desktop groups a session under the project owning its `cwd`. Social Inbox cards (workflow-owned `x-`/`bsky-`/`bluesky-`/`social-` types or keys, or titles requesting X/Twitter/Bluesky publishing, drafts, approvals, replies or DMs) get the owning host's `pr` project folder from its own `projects.db`. IDs and paths are never copied between gateways. Free-text coding tasks such as “Fix X reply API retry bug” and “Merge PR #123 for Twitter post scheduler” do not match; “Draft a Bluesky post about PR #123” does. Explicit `cwd` wins, including home; an inherited directory already inside `pr` is retained. Reposts never move sessions.

Ordinary unassigned Desktop/TUI chats use the same classifier on their first user turn, before model/tools run. The registered `pre_llm_call` hook finds that exact session in the owning backend, checks both runtime and stored workspace provenance, and uses core's workspace setter to update the live cwd, persisted row and session-info event. It does not select/focus a chat or invalidate the prompt cache. Explicit/pinned projects, persisted cwds (even home), resumed/branched chats, workers, CLI sessions and room plumbing are untouched. A missing project/directory or missing local runtime is a conservative no-op. No polling or historical ordinary-chat reassignment.

`hermes inbox backfill-social [--apply]` considers fallback-directory cards only with recorded non-explicit provenance AND an authoritative `ended_at`; explicit choices, legacy unknown provenance, unended sessions and archived cards are skipped (archive opt-in available). Writes recheck lifecycle/cwd atomically. No age/message-count liveness guess. Code: `routing.py`, `chat_routing.py`, `store.py`; regression tests: `tests/test_social_routing.py`, `tests/test_chat_routing.py` (registered hook, owner-profile lookup, coding negatives, overrides and worker exclusions).

## Card types

A plain card has **Do it** + **Archive**. A *typed* card has its type's own buttons, and the poster reads the decision back later by key, so "archive" never doubles as "approve".

A type is a YAML file declaring fields and actions:

```yaml
name: x-post
label: X post
fields:
  id:   {required: true}
  text: {required: true, preview: true, max: 280}
  slot: {}
actions:
  - {id: approve, label: Approve, icon: check, style: primary, kind: resolve, row: true}
  - {id: edit,    label: Edit,    icon: edit,  kind: resolve, input: {field: text, multiline: true, max: 280}}
  - {id: skip,    label: Skip,    icon: close, kind: resolve}
  - id: rewrite
    label: Rewrite…
    kind: prompt
    input: {placeholder: What to change}
    prompt: "Rewrite X draft {{id}}: {{input}}. Update QUEUE.md and re-post key x-post:{{id}}."
```

| Action kind | What pressing it does |
|---|---|
| `resolve` | records `outcome=<action id>` and `value=<input>` (if the action has `input`; `input.field` also writes the value into that field), closes the card (state `resolved`, session archived). No agent turn. |
| `task` | `resolve` + queues background work: creates a Kanban card whose body is the rendered `prompt` (same templating and caps as `prompt`) through the core API (`hermes_cli.kanban_db.create_task`, the one `kanban_create` uses), then records the outcome and closes the card. Options: `assignee` (default `default`), `board` (optional; must exist), `title` template (default `<type label>: <action label> — <card title>`), `skills` list. The card id is stored on the item (`outcome_task`) and returned by `act`, `outcome(key)` (`task`), REST and CLI. Atomic: if the Kanban card can't be created the action fails (REST 500 with the message, CLI exit 1) and the inbox card stays open with no decision recorded. While the card is being created the item is in state `queuing` (readers, `outcome(key)` and the sidebar still see an open card with no decision); it becomes `resolved` once the Kanban card exists, and a claim stuck in `queuing` for over 5 minutes (a crashed claimant) can be retried. Retries reuse the same Kanban card (`idempotency_key` = `inbox:<session>:<action>`). The kanban home is shared by all profiles, so a card acted on with `?profile=` lands on the same board; `assignee` picks the profile that runs it. Desktop: behaves like `resolve` (card closes, next opens) plus a "Queued <task id>" toast. |
| `prompt` | renders `prompt` (`{{field}}`, `{{input}}`, `{{key}}`, `{{title}}`, `{{accept_prompt}}`; one plain substitution pass, values are never re-expanded) and runs it in the card's chat, like Do it. |
| Archive | always present (the id `archive` is reserved): dismissed, no decision, outcome `archived`. |

Action options: `input` (`field`, `multiline`, `max`, `placeholder`, `required` default true) opens an inline editor on the card in `/attention` (char counter, Esc cancels, ⌘Enter submits); `confirm` (true or a message); `style` (`primary` first / `secondary` / `danger`); `icon` (a codicon name); `row: true` also shows the button on the sidebar row's hover (actions without `input` only). Field options: `required`, `max` (enforced at post time and on edit), `preview` (shown as a quoted block with a char count on the card), `label`. Validation is strict: unique action ids, known kinds only (`prompt`, `resolve`, `task`), prompt and task actions need a prompt that uses only declared fields, `assignee`/`board` match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`; each skill matches `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` (case is preserved, including for `assignee` and `board`; only `task` takes assignee/board/title/skills), unknown keys are rejected, `row` is for `resolve`/`task` actions without input. YAML is safe-loaded as YAML 1.2 (PyYAML with only `true`/`false` as booleans, else ruamel.yaml, else JSON), so `id: no` stays a string; anchors/aliases and specs over 64 KB / 2000 nodes are rejected.

**Sources** (first wins): ad-hoc local `<HERMES_HOME>/inbox/types/<name>.yaml` (written by `inbox_types define` / `PUT /types/{name}`), then `<skill>/inbox-types/<name>.yaml` in every skills dir (`~/.hermes/skills` + `skills.external_dirs`), then the built-in `default` (`do_it`: prompt `{{accept_prompt}}`). Type names match `^[a-z0-9][a-z0-9_-]{0,63}$`. `define` refuses `default` and names a skill already owns (edit the skill's file instead). Ship a type with the skill that posts it.

**Snapshot**: the resolved type is copied onto the card at post time, so any gateway renders it without the registry and later edits to the type don't break open cards. Re-posting the same key refreshes the open card's type snapshot and fields. A type with `resolve` actions is a decision card: once acted on, a re-post with its key opens a new card instead of appending to the old chat.

Acting is atomic across processes (the sidecar row moves only from `open`); `act` on a card that is no longer open returns 409 over REST.

**Outcome**: `outcome(key)` returns the newest card with that key as `{state, outcome, value, fields, at, session_id, type, task}` (`task` = the Kanban card a `task` action queued), `state` ∈ open / accepted / resolved / archived (derived from the session too, so a sidebar archive reads as archived). Posters act only on an explicit resolve outcome.

Sidecar rows from before card types have no `type` and behave exactly as before (the `default` type).

## Conditional posting for pollers

Default posting behavior is unchanged. Pollers that must not revive a dismissed key or overwrite
user activity can opt in through the owner-side store or CLI:

```sh
hermes inbox post 'Draft options' --key draft:example --prompt 'Review options' --if-absent
hermes inbox outcome draft:example
hermes inbox post 'Refreshed options' --key draft:example --prompt 'Review options' --expected "$snapshot_json"
```

- `Inbox.post(..., if_absent=True)` creates only when **no sidecar row with that key exists**,
  including archived, accepted, resolved, queuing, and missing-session records.
- `Inbox.post(..., expected=snapshot)` refreshes only the unchanged, still-open newest card.
  Pass the JSON object returned by `outcome`, or a previous conditional result's `snapshot`.
  Required fields are `key`, `session_id`, and opaque `revision`; do not manufacture the token.
- Both modes require `key` and are mutually exclusive. Success returns
  `{applied: true, session_id, updated, snapshot}`. A failed condition returns
  `{applied: false, reason: "exists" | "changed", snapshot: <current outcome or null>}` with **no post**.
  CLI exit codes: **0** applied, **3** condition conflict, **1** invalid payload, **2** argparse errors.
  Invalid `--expected` JSON (including `null`) fails closed. Do not fall back to unconditional posting
  on a conflict or error; reassess the current snapshot and caller eligibility policy.
- Outcomes add `revision`, `item_state`, `updated_at`, `message_count`, and `last_message_id`.
  The revision hashes the complete sidecar row, authoritative session row and all stored message rows;
  same-count edits/deletes and messages from core writers invalidate it, as do lifecycle changes.
  It is a content snapshot token, not a monotonic event counter. Reading/metadata changes can also
  cause conservative conflicts. Queuing cards retain public `state: open` but cannot be refreshed.
- `ATTACH inbox.db` **before** `BEGIN IMMEDIATE` reserves both SQLite writers before checking the
  condition, and holds them through transcript and sidecar updates/commit. Core session writers need
  no plugin lock participation. Core transcript encoding, counters and lease guards are reused.
  Exceptions roll back both stores. This guarantees concurrency isolation, **not cross-file
  power-loss atomicity**: SQLite WAL cannot guarantee the latter for attached databases.
- The conditional path honors type validation, routing, mute refusal and the read-card cap.
  Like the default path, a conditional mute refusal queues a remediation Kanban card.
  Only the store and CLI expose conditions; the agent tool and REST posting surface remain unchanged.

Tests: `tests/test_conditional.py` uses real SessionDBs, subprocess CLI entry points, competing
create/refresh processes, independent state/sidecar writers, archive/accept/edit/message changes,
invalid conditions, snapshot readback and injected rollback. It invokes the plugin's registered
argparse/CLI implementation without loading unrelated plugins from a live profile.

## Aurora-primary homes

With `HERMES_AURORA_PRIMARY` on, core's `SessionDB` keeps sessions and messages in the Aurora
control plane and `state.db` has no `sessions`/`messages` tables (the store detects this by the
SessionDB's `_aurora_primary` flag). Every session read and write then goes through the SessionDB
API (`get_session`, `get_messages`, `create_session`, `append_message`, `set_session_*`,
`update_session_cwd`); no raw SQL touches `state.db`. SQLite sessions/sidecars remain only in isolated tests.

What replaces the cross-file `BEGIN IMMEDIATE` for conditional post, settle and outcome:
- Canonical root/profile homes route metadata through `/v1/stores/pg-schema/inbox`, never
  opening `inbox.db`. `_atomic` opens a CP transaction and obtains a per-home PostgreSQL
  transaction advisory lock before its first read. Ordinary metadata writes use that same lock.
  Two Inbox writers cannot both pass the same `expected`/`if_absent` check or settle twice.
- Control-plane writes run inside that block; the sidecar commits last. A failed call rolls the
  sidecar back: a created session may be left hidden with no item (never listed), and a retried
  refresh/settle may repeat an Update message. There is no cross-store atomicity.
- Writers outside the Inbox (Desktop archive/unhide, a user turn) are not fenced: the revision check
  is read-then-write against the control plane. Refresh and settle refuse a session whose
  `active_turn_state` is not idle (`ActiveTurn`), the counterpart of core's turn-lease guard.
- The revision hashes the sidecar row plus stored session fields (`id, title, archived, hidden,
  pinned, last_read_at, ended_at, cwd`) and message `id, role, content, active`, never API-derived
  fields such as `is_active`. A token from a SQLite home is not valid on an Aurora home.

On SQLite homes the transaction-bound writer (`_txn_writer`) is a subclass instance of the
SessionDB's own class, not a plain proxy: core's mixins call `super().append_message(...)`, which
raises `TypeError` on a proxy.

Configuration is resolved per key from the process environment, the home's `aurora-cp.env`,
then `.env`, then the root home's files for named profiles. Production requires PRIMARY;
authentication, network and missing-primary failures never fall back to SQLite. Only isolated
test fixtures retain SQLite. Metadata uses a host + resolved home namespace with forced
row-level security. `HERMES_INBOX_HOST` can pin the host label; otherwise Linux uses
`/etc/machine-id` and macOS uses its stable LocalHostName. Preserve that identity during
backfill and deployment. Do not rename/move a home without migrating its namespace.

Deploy CP migrations `032_inbox_store.sql` AND `035_inbox_discussions.sql` before the plugin.
The latter covers current inline discussions (including pending actions) and UI metadata.

    python plugins/inbox/migrate_to_pg.py --home <canonical-home> --online
    python plugins/inbox/migrate_to_pg.py --home <canonical-home> --online --apply

First review the real rolled-back dry run, then explicitly apply. Online mode preflights all
seven tables before DML, collects missing keys using `INSERT ... ON CONFLICT DO NOTHING`, and
verifies complete rows, keys/counts and relative item ordering. A partially imported items table
must be an ordered source prefix so tie-break ordering cannot invert. Changed overlapping rows
or target-only keys fail closed before writes. Main/WAL/journal inode, size and nanosecond mtime
must stay unchanged throughout the copy plus the quiet window (two seconds by default); a write
rolls the transaction back for an online retry. Strict snapshot mode remains without `--online`.

This importer does NOT activate writers or prove exclusion after it returns. Atomically activate
the reviewed caller, run an immediate post-activation catch-up, verify parity and old writer
handles, then observe SQLite main/WAL/journal for 24 hours without writes before a 14-day
quarantine. Never stop a gateway or require a Desktop reconnect. Mutable conflicts require
reconciliation; never blindly overwrite CP or claim a zero-gap cutover after a failed catch-up.

Social/project routing reads the already-migrated CP `projects` schema with a read-only,
profile-scoped request even when projects.db is absent or quarantined. A selected CP error never
falls back to that legacy file. Primary routing queries the owning profile, not another home's
project inventory. No project schema or core project-store writer changes are included here.

The existing dashboard watcher reads one durable CP change watermark per endpoint instead of
SQLite mtimes, including cross-process writes and rollback-safe updates, without per-profile queries.
Session changes and metadata changes remain separate CP transactions; this does not make session
updates globally atomic with the sidecar.

Tests: `tests/test_aurora_primary.py` covers the older injectable SessionDB fixture path;
`tests/test_pg_sidecar.py` covers canonical-path routing, env-file selection, dead-port fail-closed,
profile discovery and the remote `_atomic` writer. CP's integration tests exercise real PostgreSQL
RLS, upserts, namespace locking and rollback. Tests never contact production Aurora.

## Posting

| Door | Commands |
|---|---|
| Agent tools (deferred: call via `tool_call`) | `inbox_post(title, body, accept_prompt?, key?, cwd?, prompt_label?, type?, fields?)`; `inbox_outcome(key)`; `inbox_types(action=list\|get\|define, name?, spec?)`. The poster label (`cron · <job title>`, `kanban · …`) and cwd come from the calling session. |
| CLI | `hermes inbox post "<title>" --body "<md>" (or '-' for stdin) [--prompt "<instruction>"] [--key K] [--poster P] [--cwd D] [--prompt-label L] [--type T] [--field k=v ...]`; `hermes inbox list`; `hermes inbox archive <sid>`; `hermes inbox act <sid> <action> [--input TEXT\|-]`; `hermes inbox outcome <key>`; `hermes inbox types [name]` |
| REST `/api/plugins/inbox` (`api: 4`) | `GET /items` (returns `items` with `type, type_label, fields, field_specs, actions, recommended, riff_count, drafting`, plus `asks` from Aurora CP when configured and `social_sessions` in `pr`), `POST /items` (`type`, `fields`), `GET /items/{sid}`, `POST /items/{sid}/act {action, input?}`, `POST /items/{sid}/riff {input}` (in-place revision keeping `state='open'` and `hidden=true`), `POST /items/{sid}/accept` (= act on the first prompt action; 409 on a card with resolve actions, so an older Desktop's Do it can't run it), `POST /items/{sid}/archive`, `POST /decide`, `POST /card-action`, `GET /peek?session=`, `GET /outcome?key=`, `GET /types`, `GET\|PUT /types/{name}`. Item routes and `/outcome`, `/types`, `/peek` take `?profile=`. |

`accept_prompt` is required only when the type has a prompt action that uses `{{accept_prompt}}` (the default type does). `prompt` actions may set `keep_in_inbox: true` so running them updates `riff_count` and leaves the card open in the Inbox instead of un-hiding it to Recents.

## Desktop half & Unified Attention Inbox (`/attention`)

`desktop-plugins/inbox/plugin.js`:
- Registers the full-page **Attention Inbox** (`ROUTES_AREA` at `/attention`, `SIDEBAR_NAV_AREA`, `PALETTE_AREA`, `KEYBINDS_AREA` `Mod+Shift+I`) unifying Inbox proposals, social/tweet drafts (`SocialCardView` and active `pr` chats), Aurora human asks/holds (`attention_normalized: true` from Aurora CP / `aurora_asks.py`), and hands-on verification steps in a fixed **Split Triage** layout with always-on **Calm Sidebar** styling, inline `decide` / `edit` (`e`), option hotkeys (`⌥1…⌥9` for ask choices, `1…9` for social options, `⏎` for recommended), clickable header origin links to `worker_session_id`, per-card inline **Discuss with Hermes** (`d` / `r`), and a 5-second Undo window on live social publish.
- Registers a `SIDEBAR_SECTIONS_AREA` section (order 5, ahead of Kanban's Blocked at 10) whose rows jump straight to `/attention` (collapsing duplicate preview rows while `/attention` is mounted) and expose `row: true`, Junk, and Archive hover actions on non-tweet Inbox items.
- Registers a lightweight read-only `::social-card` `TRANSCRIPT_DIRECTIVE_AREA` fallback so historical sessions stored before plain-markdown social posts still render their thread view when opened in Chat.
- Reads `/items` on every gateway (`ctx.rest(…, {connectionId})`) on load, after each action, and when a gateway
  pushes `plugin.inbox.changed` {feed, seq}. Each `/items` answer carries `feed` (the gateway process, hostname:pid);
  a push re-reads only the connection(s) whose last answer had that feed (a burst within 400 ms is one read; an
  unknown feed reads every gateway). A 5-minute safety poll (was 30 s) covers missed pushes, the hub replica and
  sessions archived through core's sidebar (state.db only, no sidecar write). Nothing is read while the window is
  hidden; showing it runs one full pass, which absorbs any pushes that arrived meanwhile.
  Every read takes a generation number when it starts; a gateway's rows are replaced only by a read that started
  later than the one shown, so a slow single-gateway answer never overwrites a newer full pass.
- Marks a message read through core's fenced `PATCH /api/sessions/{id} {unread:false}` when its chat is focused.
- Archive / `resolve` / `task` on an open card step to the next message when that card's chat is focused; on the last one to the session core's ⌘⇧A would open (`ctx.openNextSession`, fork core patch 0157); an older core opens a fresh draft instead of leaving you on the archived chat.
- **⌘⇧A** on a message archives it and opens the next message (the one below, else the top); on the last one it steps to the next session like core's ⌘⇧A. Uses `ctx.registerArchiveHotkeyHandler` (fork core patch 0147, `core/plugin-archive-hotkey.md`); on an older core ⌘⇧A archives through core.

The row's hover Archive button and bold unread title use the `actions`/`strong` props of `SidebarSectionRow` (fork core patch, see `core/sidebar-row-actions.md`).

## Change push

The gateway backend (`dashboard/plugin_api.py`) pushes `plugin.inbox.changed` {feed, seq} on its event stream when
an inbox sidecar is written: a post, an update of a keyed card, act / accept / archive / junk / settle, from any
process (the `inbox_post` tool, `hermes inbox post`, cron, this API). A watcher thread compares the stat (mtime,
size) of `inbox.db`, `-wal` and `-journal` every 2 s (`HERMES_INBOX_WATCH_TICK_S`), for this profile and, on the root
dashboard, every named profile's sidecar. A change seen by the watcher is held for one tick and pushed on the next, so a write that
commits the sidecar more than once is one push, and a sidecar written more often than every tick still pushes at
least every two ticks (the Desktop coalesces bursts). The watcher keeps the first `/items` request's profile context, so its ticks
(and later requests scoped to another profile) always watch the same files. A write through the REST API pushes at once. Reads never write the sidecar,
so a refresh never triggers another push. The watcher starts on the first `GET /items`, so only the process serving a
Desktop runs it. Tests: `tests/test_push.py`, `desktop-plugins/inbox/test/push.test.mjs`.

## Profiles

Messages posted from a named profile (`<root>/profiles/<p>`) live in that profile's own sidecar and
`state.db`. The gateway's root dashboard is the only one Desktop asks, so `GET /items` also lists every
profile that has an inbox and tags each item with `profile`; accept / archive / get take `?profile=<p>`,
and the Desktop half opens such items with an owner route for that profile.

## Inline Discussion Sessions (`GET /discuss`, `POST /discuss`)

Every Attention Inbox item embeds an inline **Discuss with Hermes** section (`desktop-plugins/inbox/plugin.js`, `d` shortcut). Sending the first message calls `POST /api/plugins/inbox/discuss`, which lazily creates a hidden `desktop` session recorded in `inbox.db`'s `discussions` table (`target_key` → `session_id`), pre-seeded with the card's brief, choices/actions, Vetter rationale, recent worker peek messages, and exact `hermes inbox decide` / `hermes inbox card-action` / `hermes inbox act` / `hermes inbox archive` CLI commands. Because discussion sessions live in `discussions` rather than `items`, user turns keep the session hidden from Recents and do not auto-accept open Inbox items (`on_user_turn` returns `False`). Subsequent visits hydrate persisted messages via `GET /api/plugins/inbox/discuss` (filtering out the seed brief), stream live gateway events (`message.delta`, `tool.start`, `message.complete`), and hold cards resolved mid-discussion in place with a `✓ Resolved` banner until the user steps to the next item. Tests: `tests/test_attention_inbox.py`, `desktop-plugins/inbox/test/attention-inbox.test.mjs`.

## Data

The sidecar `<HERMES_HOME>/inbox/inbox.db` (`items`: session_id, key, title, poster, accept_prompt, created/updated, state, plus `type, fields_json, actions_json, outcome, outcome_value, resolved_at, outcome_task, cwd_explicit, ask_json, origin_session`, added by an idempotent migration on open) records which sessions are inbox messages and holds their metadata. `origin_session` is the chat that posted the card: `Inbox.post(origin_session=...)`, the `inbox_post` tool's session, else the per-command `HERMES_SESSION_ID` a terminal command (`hermes inbox post`, a script importing the store) inherits; NULL for cron/no-chat posters and legacy rows, and a refresh keeps the first value. Consumers read it to tell which chat owns a reply-draft card. Visibility is derived from the session row, so archiving or un-hiding the session another way is respected.

## Tests

```bash
PYTHONPATH=~/.hermes/hermes-agent uv run --python 3.11 --with pytest --with ruamel.yaml --with pyyaml \
  --with python-dotenv --with fastapi --with httpx python -m pytest -q -p no:cacheprovider plugins/inbox/tests
/opt/homebrew/bin/node --test --test-reporter=tap desktop-plugins/inbox/test/*.test.mjs
```

## Aurora-enabled hosts

With `HERMES_AURORA_KANBAN` on (or `HERMES_AURORA_PRIMARY` / `<HERMES_HOME>/aurora-cp.env`), `kanban_task_creator` (the `task` action, refusal and junk drains) creates and comments on cards through core's `AuroraKanbanClient` instead of the local SQLite board, keeping the `inbox-refused:`/`inbox-junk:` `#after:<done id>` chain. A control-plane or adapter setup/import failure while Aurora is enabled raises `TaskError` (the inbox card stays open); there is no SQLite fallback.
