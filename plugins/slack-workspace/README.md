# Slack workspace

Observed-channel context, tiered Slack Web API access, and admin-approved actions.

## Read authorization

`slack_api` uses an explicit method inventory; unknown methods require admin approval,
including unknown names starting with `get`, `list`, or `search`. Upload URL allocation
is an action, not a read.

For an ordinary Slack requester:

- Channel-scoped reads require one canonical `channel` ID. Other private or unverified
  conversations are refused; the current conversation remains readable.
- Workspace metadata methods (users, team, emoji, usergroups, presence) remain readable.
- Search, file reads, conversation listings, reminders, and other APIs without an
  authoritative per-conversation content boundary are refused **before fetching**.
  Adding a `channel` parameter does not scope these methods. Use a channel history/
  replies API instead, or ask an admin. This intentionally narrows the former generic
  “reads are free” behavior rather than fetching private results and trying to redact
  every Slack response shape.
- `reactions.get` supports the channel/timestamp message variant only; supplying a
  file or file-comment selector is refused.

Trusted operators/admins retain unscoped reads. These are tool-boundary checks, not
an OS sandbox for a process that already possesses a Slack token.

Channel privacy is cached by immutable channel ID, never by name. Rename/create
events invalidate that ID; the next cross-channel read re-fetches
`conversations.info`. Failed lookup never establishes public visibility.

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

Deploy CP migration `022_slack_workspace.sql` and the namespaced bridge first.
Fence/drain old writers for EACH home, keeping them fenced through activation:

    python plugins/slack-workspace/migrate_to_pg.py --home <canonical-home>
    python plugins/slack-workspace/migrate_to_pg.py --home <canonical-home> --apply

The first invocation inserts in a real transaction, checks full-row/key/count
parity, rolls back and reads the target counts back. The second explicitly
commits. Both use `ON CONFLICT DO NOTHING`: retries require an identical target;
partial targets or changed/deleted rows fail closed and require reconciliation,
not a blind overwrite of post-cutover data. This is not an online synchronizer.
Then activate the caller and release the writer fence. Observe main DB and
WAL/journal for 24 hours with no new writes before moving originals to a
14-day quarantine. This PR does not authorize deletion. Audit root AND profiles:
an old/empty root store does not prove a named-profile store is dormant.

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

