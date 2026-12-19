# Slack workspace

Observed-channel context, tiered Slack Web API access, and admin-approved actions.

## Audience & read authorization

`slack_api` uses an explicit method inventory; unknown methods require admin approval,
including unknown names starting with `get`, `list`, or `search`. Upload URL allocation
is an action, not a read.

Slack turns are classified into three audiences using gateway-bound sender authority
(`current_sender_authority()` and `_SESSION_TURN_EVENT`, never trusting the session route
over a mixed-sender downgrade):

1. **Verified 1:1 owner/admin DM (`trusted = True`)**: `actor` is in
   `platforms.slack.extra.{allow_owner_from,allow_admin_from,group_allow_admin_from}` or
   `policy.json["admins"]`, `chat_id` starts with `D`, `shared_session` is `False`, and
   `conversations.info` (when available) confirms a 1:1 IM (`is_im` and not `is_mpim` /
   `ext_shared`). Operators on non-Slack surfaces (Desktop, CLI, cron) are also trusted.
   Note that an owner/admin speaking in a shared channel has `trusted = False` so public
   mentions never unlock cross-channel private reads.
2. **Verified internal workspace conversation (`trusted = False`, `external = False`)**:
   `conversations.info` confirms the conversation is neither `is_ext_shared` nor
   `is_org_shared`, and `users.info` confirms the actor is not a guest/stranger and
   matches the workspace `team_id`:
   - Channel-scoped reads require one canonical `channel` ID. Other private or unverified
     conversations are refused; the current conversation remains readable.
   - Workspace metadata methods (users, team, emoji, usergroups, presence) remain readable.
   - Search, file reads, conversation listings, reminders, and other APIs without an
     authoritative per-conversation content boundary are refused **before fetching**.
     Adding a `channel` parameter does not scope these methods.
   - `reactions.get` supports the channel/timestamp message variant only; supplying a
     file or file-comment selector is refused.
   - Cross-channel actions, channel joins, and admin-tier methods create one approval DM
     to the configured admins.
3. **External Slack Connect / guest / unverified turn (`external = True`, fail-closed)**:
   Any `is_ext_shared` / `is_org_shared` conversation, guest/stranger/cross-team sender,
   or failed `conversations.info` / `users.info` lookup defaults to `external = True`:
   - `slack_join` and `slack_request` are refused immediately.
   - `slack_recent` permits reading **only** `channel == who["channel"]` (refusing
     cross-channel reads and active-channel summaries without listing channels).
   - `slack_api` permits **only** same-channel methods (`conversations.history`,
     `conversations.replies`, `conversations.info`, `pins.list`, `bookmarks.list`,
     `chat.getPermalink`, `chat.postMessage`, `chat.update`, `reactions.add`,
     `reactions.remove`) targeting `who["channel"]` unambiguously — refusing all
     `METADATA_READS`, `ACT_ANYWHERE`, and cross-channel approval escalations.

**Files.** `slack_file_read` (and `slack_api files.info`) never trust a caller-supplied
`channel`. The host calls `files.info` and authorizes from Slack's own share list
(`channels`, `groups`, `ims`, `shares.public`/`shares.private`): the file is readable iff
ANY conversation it is shared into is readable by this turn: external turns, only the
current channel; internal turns, the current conversation or any non-private,
non-externally-shared channel (private channels, DMs and MPDMs other than the current
one stay refused); trusted turns, any. An empty or unknown share list is refused, and a
refusal returns none of the file's fields. Text-like files (text/*, markdown, snippets,
json, csv, vtt/srt, posts) are downloaded from Slack-hosted URLs only (the token is never
sent elsewhere; redirects off Slack are refused), capped at 5 MB, and paged by lines
(`offset`/`limit`/`next_offset`) under the 14000-char result cap; binaries return metadata
only. Requires the `files:read` bot scope; without it the tool says so and an admin must
add the scope and reinstall the app. `files.list` and `search.*` remain refused.
`slack_recent` shows `[file: name (F…)]` for attachments so the id is discoverable.

These are tool-boundary checks, not an OS sandbox for a process that already possesses a
Slack token.

Channel privacy and external-share state are cached by immutable channel ID, never by name.
Rename/create/share/unshare events invalidate that ID; the next read re-fetches
`conversations.info`. Failed lookup never establishes public or internal visibility.

## Tests

From the repository root, using the documented isolated suite runner:

```sh
python3 scripts/test-all --no-core -k slack-workspace
```

This runs the plugin's complete pytest suite and repository guards. Set `HOME` and
`HERMES_HOME` to disposable locations for local runs; `HERMES_TEST_ALL_HOME_BASE`,
`XDG_CACHE_HOME`, `UV_CACHE_DIR`, and `TMPDIR` can keep tooling writes isolated too.
Privacy regressions live under `tests/test_privacy*.py`. All Slack calls are fakes;
these tests neither require a Slack token nor contact a workspace.

## Aurora persistence and cutover

With PRIMARY selected, canonical `<HERMES_HOME>/slack-workspace/observed.sqlite`
(and configured root/profile homes) use the CP `slack_workspace` schema instead.
Selection reads process environment, that home's `aurora-cp.env`, `.env`, then
root-home files for named profiles. Authentication/connection failures never
fall back to SQLite. Explicit noncanonical fixture stores keep SQLite.
Namespaces combine stable host identity and resolved home; preserve both when
backfilling. `HERMES_SLACK_WORKSPACE_HOST` optionally pins the host label.

Production stores fail closed when PRIMARY is absent as well as when CP fails;
SQLite is retained only for isolated test fixtures and this one-shot importer.
Plugin registration, context-only policy reads and token availability checks do
not open that store. Hooks/tools still register with PRIMARY=0; the first
store-backed call reports the selection error without creating SQLite. Store
construction is lazy, serialized and retryable after failure.
`tests_slack_workspace.py` covers registration with PRIMARY=0/1, no network
during registration, and fail-closed first store access.
Deploy CP migration `033_slack_workspace.sql` and the namespaced bridge first.
Use online backfill separately for EACH configured home, without stopping a gateway:

    python plugins/slack-workspace/migrate_to_pg.py --home <canonical-home> --online
    python plugins/slack-workspace/migrate_to_pg.py --home <canonical-home> --online --apply

The first invocation uses a real transaction, verifies full-row/key/count parity,
rolls back and reads the target counts back. The second explicitly commits.
Online mode preflights all ten tables before any DML, inserts only missing keys
with `ON CONFLICT DO NOTHING`, and checks main/WAL/journal identity, mtime_ns and
size throughout the copy and a quiet window (default two seconds). Source writes
roll back the transaction so it can retry without a partially imported target.
Changed overlapping rows or target-only keys fail closed, not a blind overwrite.
The original strict snapshot mode remains available without `--online`.

The importer is NOT writer activation or an ongoing synchronizer: a quiet-window
fingerprint alone cannot exclude writes after it returns. Atomically activate the
reviewed caller on each serving runtime, immediately repeat the online catch-up,
and verify parity and all old writer handles. If mutable overlap differs, stop
and reconcile; do not claim zero-gap cutover. Never stop the gateway or require a
Desktop reconnect for exclusion. Observe main DB and WAL/journal for 24 hours
with no new writes before moving originals to a 14-day quarantine. This PR does
not authorize deletion. Audit root AND profiles: an old/empty root store does not
prove a named-profile store is dormant.

All ten tables include forced namespace RLS, including engagement failure,
reply and courier claims. BEGIN IMMEDIATE uses a namespace advisory transaction
lock; implicit writes commit/roll back with their connection context. New CP
event IDs are negative, so preserved positive SQLite IDs cannot collide; event
presentation continues ordering by `at`, not ID. SQL adaptation preserves SQLite
REAL timestamp precision and the `user` column without rewriting literal text.

`tests_pg.py` verifies dead-port selection/failure and fixture isolation.
`tests_pg_wire.py` exercises backfill rollback/apply/replay, claims, timestamp
precision, event IDs, atomic rollback and profile isolation over a real local CP.
It skips unless `HERMES_TEST_SLACK_CP_URL` names a disposable loopback non-8780
endpoint, with the fixture token; never point it at production Aurora.
