# merge-queues

Gateway backend for the Desktop **merge queues** panel (`desktop-plugins/merge-queues`). It watches the repositories
named in a private config file and reports, per repo: what is queued (GitHub native merge queue, a merge-train
branch, or plain PRs waiting to merge), how long each item has waited, which check is slowest or failing, how long CI
jobs waited for a runner (by runner pool), throughput and cycle time, and deterministic bottlenecks.

Nothing about the monitored repositories is in this code. Without a config the plugin answers
`configured: false` and never polls GitHub.

## Configure

`~/.hermes/merge-queues.yaml` (or the path in `HERMES_MERGE_QUEUES_CONFIG`):

```yaml
repos:
  - repo: owner/name            # required
    branch: main                # default main
    mode: auto                  # auto | native_mq | merge_train | pr_queue
    train_branch_prefix: mq/train-          # merge_train: open PRs whose head starts with this are trains
    main_health_workflow: main-health.yml   # optional: its latest completed run on `branch` is the main badge
    train_comment_marker: queue-status     # optional paired settings: machine-readable HTML comment
    train_bot_login: queue-bot[bot]
    pr_queue_max_age_hours: 48  # pr_queue: PRs older than this without auto-merge are not listed
poll_interval_active_s: 45
poll_interval_idle_s: 90
warn_wait_minutes: 30
crit_wait_minutes: 60
discover_from_runners: false    # also watch repository scopes from runners.yaml (mode auto)
```

Fallback when the file is absent: a `merge_queues:` mapping with the same keys in `config.yaml`. At most 20 repos.

`mode: auto` picks `native_mq` when the branch has a merge queue, `merge_train` when an open PR's head starts with
`train_branch_prefix`, else `pr_queue` (monitor-only open PRs). In `pr_queue` mode, PRs with auto-merge enabled count
as queued/backed up from the time auto-merge was enabled; other ready manual PRs are listed under **Open PRs (manual)**
(`summary.manual_open`) without counting toward `summary.total_queued` or raising wait alarms.

GitHub token: Softmax-Universe requests use `token-broker exec --scope org/github`,
with an in-memory lease refreshed before expiry and at most every ten minutes. Broker failure
is explicit and never falls back to a personal token. Other owners use
`HERMES_MERGE_QUEUES_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`, else `gh auth token` (cached ten minutes).
Tokens are never written anywhere or returned by the API.

## Comment-backed train backlog

For `merge_train`, configure both `train_comment_marker` and `train_bot_login` to count original waiting PRs
rather than CI candidate PRs. A trusted comment contains `<!-- queue-status {"pr": 7, "state": "queued",
"done": false, "lane": "priority", "position": "position 2 in lane priority", "hold_kind": null, "train": null} -->`.
Queued, held and testing PRs count once; `done: true` excludes them. `train` identifies an active candidate; held
reasons come from the first line of `reason` (or `message`). The latest edited trusted status determines state,
while the earliest trusted status comment creation determines wait start, not PR creation or last edit. GitHub
GraphQL bot logins omit `[bot]`; both spellings are accepted. Entries sort by lane and numeric lane position,
with active candidates first and unpositioned held items last within their lane. CI candidate PRs remain in
`train_candidates` and the separate **Testing now** section, never added to the backlog count. Without these
settings existing mode behavior is unchanged.

The collector reads all open PRs on the configured base branch through repository connections, not search
(commenter search can omit edited app comments). PRs and comments paginate in batches of 100; long comment
discussions are paginated together in aliased queries. At most 12 extra GraphQL requests per configured train
per poll; below 300 API requests remaining, the read is deferred. A failed, incomplete or over-budget read is
an explicit failed poll: the service retains the last good snapshot and reports stale/error instead of
publishing a false zero or candidate count as the backlog. No per-PR REST calls are added.

## API budget

- One batched GraphQL query per credential group (organization / other) per poll: merge-queue entries with their head commit's check rollup, open
  PRs, and PRs merged since the last poll (the first poll fetches 7 days).
- REST only for repos with queued items or a `main_health_workflow`: the in-progress/queued workflow runs and their
  jobs (at most a few runs per repo per poll), and the health workflow's latest run, all with `If-None-Match`
  (304s are free against the rate limit).
- Poll every `poll_interval_active_s` while anything is queued, else `poll_interval_idle_s`; at most every 180 s with
  fewer than 1000 requests left, 300 s with fewer than 300. Never one request per PR.

## Bottlenecks

| kind | severity | rule |
|---|---|---|
| `poison_pill` | red | native merge queue entry is `UNMERGEABLE` or has a failing required check, with ≥ 1 entry behind it |
| `main_health_red` | red | the configured health workflow's latest completed run on the branch failed while items wait |
| `runner_starvation` | amber | a runner pool has a queued job waiting ≥ 5 min, or ≥ 2 queued jobs at once (across repos) |
| `long_wait` | amber / red | a queued item waited ≥ `warn_wait_minutes` / ≥ `crit_wait_minutes` |

Runner pools: `Blacksmith Linux`, `GitHub Linux`, `GitHub macOS`, `Self-hosted macOS`, `Self-hosted Linux`
(from job labels and runner names).

## History

History is pruned to 7 days (queue entry first-seen records: 14 days): one light snapshot per minute,
merged PRs and completed job timings. Range views (`6h`, `24h`, `7d`) read the store without extra GitHub calls.

For the canonical `$HERMES_HOME/merge-queues/history.sqlite` path (default home: `~/.hermes`),
`HERMES_AURORA_PRIMARY=1` selects the Control Plane `merge_queues` Postgres schema instead of SQLite
only when `HERMES_MERGE_QUEUES_AURORA_HOME` is explicitly set to that home's absolute path.
This schema has one configured owner root per CP endpoint, not per-profile namespaces. Configure
the same owner value for all processes sharing that endpoint; never assign another profile its own
owner value against the same schema. Non-owner homes and absent/relative owner settings fail
closed. There is no production SQLite backend. Backfill uses this same admission check.
Configuration resolves from the process environment, then `.env`, then `aurora-cp.env` in that home;
`HERMES_AURORA_CP_URL` and `HERMES_AURORA_CP_TOKEN` (or `HERMES_CP_API_TOKEN`) configure CP access.
An explicit primary value of `0` disables selection and fails closed. Custom paths are rejected;
isolated tests explicitly inject their own connection factory. CP errors propagate without SQLite fallback; existing Store objects re-evaluate
selection for every connection. Record/prune/meta contexts are real server-side transactions.
CP migration `029_merge_queues.sql` must be deployed first. The collector retains its lock and
retries with local interruptible backoff during CP outages, even when error recording or refresh
meta reads fail; it never writes a fallback SQLite file for the admitted primary owner.

Backfill before deploying the new writer (source is always opened read-only):

```sh
python3 plugins/merge-queues/migrate_history.py --sqlite "$HERMES_HOME/merge-queues/history.sqlite"
# default is a full dry run, key/count parity, then ROLLBACK
python3 plugins/merge-queues/migrate_history.py --sqlite "$HERMES_HOME/merge-queues/history.sqlite" --commit
python3 plugins/merge-queues/migrate_history.py --sqlite "$HERMES_HOME/merge-queues/history.sqlite" --verify
```

Backfill uses `INSERT ... ON CONFLICT DO NOTHING`, preserves newer destination values, and reports
missing and extra keys for all six tables. `--verify` uses a read-only CP transaction. After cutover,
verify the actual collector writes to CP and record SQLite/database/WAL mtimes across at least 24 hours
with no changes before quarantining the old files; retain quarantine for at least 14 days. Do not
quarantine on fixture tests or a successful migration command alone.

## HTTP

Mounted at `/api/plugins/merge-queues`, with the same session-token and Origin checks as the runners plugin.

- `GET /v1/status?range=6h|24h|7d`: `contract_version: 1`, `configured`, `feed`, `generated_at`, `stale`,
  `stale_reason`, `rate_limit`, `summary`, `bottlenecks`, `repos` (sorted blocked → queued → active → idle),
  `time_breakdown`. Built at most every 5 s (single flight).
- `POST /v1/refresh`: poll GitHub now. `409` when unconfigured, `429` within 15 s of the last one.
- Push `plugin.merge_queues.snapshot` `{feed, seq, at, statuses: {<range>: status}}`: checked every 15 s and sent on
  change, with a 60 s heartbeat, only while a client read `/v1/status` in the last 5 minutes. Oversized statuses are
  sent as a change notice (`statuses: null`) so the client reads them.

The agent half (`register`) adds nothing: no tools, no hooks, no per-turn work.

## Tests

`scripts/test-all --no-core -k merge-queues` (collector, store/service, bottlenecks, API + pusher; GitHub is faked).
