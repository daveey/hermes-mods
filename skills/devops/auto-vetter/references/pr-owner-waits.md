# PR phase waits belong to the PR owner

Keep one implementation owner open through implementation, exact-head CI,
high-risk-only independent review, guarded merge, postmerge CI and deploy.
Do not create receipt-continuation, merge-receipt or postmerge-CI child cards.
An independent reviewer supplies a verdict, not a replacement landing owner.

Use the loaded `kanban_wait` schema with explicit `task_id`, typed `wait`, and
an ISO-8601 `deadline_at` including timezone. Preserve published source, log paths
and next command in `note`. Use `replace_existing=true` when replacing an obsolete
phase/head. A wake is a reason to re-read state, never proof the gate passed.

- Exact-head CI: `github_pr_checks`, `target="owner/repo#N"`, `repo`,
  `pr_number`, `git_sha=<full current head>`.
- Independent review: one outstanding review request only when high-risk policy
  requires it. Use `card_state` with `target_card_id` and
  `until_statuses=["done","blocked","review","archived"]`. Inspect the actual
  verdict/custody on wake. Do not make the review depend on owner completion.
  Batch corrections; preserve immutable completed receipts, exact-head review
  requirements and supported clean patch-identical carry. Bound any necessary
  replacement review rather than creating a succession of receipt owners.
- Merge: run the normal guarded head-pinned route, read back MERGED/base and
  actual merge SHA. If merge is asynchronous, use `github_pr_merged` with `repo`,
  `pr_number`, `target="owner/repo#N"` only when both the installed caller and CP
  support that kind. Otherwise retain this owner on a bounded timer and re-read
  the PR. Check completion or closed/unmerged does not prove merged.
- Postmerge: inventory all applicable push workflows on the actual merge SHA and
  base branch. Use `github_run` with `repo`, `gh_run_id`, `git_sha` and
  `target="owner/repo/actions/runs/RUN_ID"`. Wake on a pending run then re-read
  every applicable run; completed/failed/cancelled is not all-success. Missing
  runs need a bounded discovery retry on this owner. Green descendants do not
  prove exact-merge CI.
- Deploy: invoke the approved deploy path and read back installed/loaded revision
  and acceptance behavior. Keep the same owner waiting if readiness is pending.

Routine changes retain green CI + vet; security/auth, spend, schema/cutover,
live-deploy/infra and policy/guard changes retain independent exact-head approval.
Nothing here bypasses review replies, CI, source custody, merge fences or deploy
safety. Never count the owner finished on an unmerged PR or before its named
postmerge/deploy acceptance passes. Separate explicitly commissioned behavioral
acceptance remains a deliverable, not an excuse for routine lifecycle card chains.
Consumers needing only merged code use a native merge/ancestry wait rather than
waiting for the owner's deploy checks to finish. Transfer ownership only when
actually necessary, explicitly preserving source and all remaining acceptance;
never have two landing owners concurrently mutate the PR.
