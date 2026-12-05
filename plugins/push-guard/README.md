# push-guard

## Repository-aware PR-only policy

Optional `"strict_review_repos": ["example/service"]` in the same host policy
requires independent exact-head approval even for routine files in those repos.
Missing/empty lists preserve the existing high-risk-only review policy. Profile
inheritance and explicit whole-file overrides are identical to `pr_landing_repos`;
malformed strict lists refuse the routine waiver. This does not register a landing
repo, weaken CI, or prohibit direct pushes: configure those separate boundaries too.
Profiles with no `push-guards.json` inherit the host direct-push policy too; explicit
profile files and `PUSH_GUARD_CONFIG` overrides retain their existing semantics.
Tests: `tests_repo_landing.py` covers strict root/profile refusal, independent approval,
ordinary routine compatibility, and malformed strict lists through actual `land()`.

The built-in policy covers `daveey/hermes-mods`. Add other repositories with a host
`$HERMES_HOME/ship-only-guard.json` with a separate `"pr_landing_repos": ["example/service"]`
key. Preserve the existing `repos` list: it selects the core-only ship path and is not
extended by this policy. Existing fleet delivery of this file also delivers the new key.
Profiles without their own file inherit the host file. A profile file is an explicit
**whole-file override**, not a per-key merge: a core-only `repos` file, an omitted
`pr_landing_repos` key, or an empty list removes inherited PR-only coverage (the
built-in repo remains). Preserve all required `pr_landing_repos` entries in each
profile override; never add them to core `repos` instead. Invalid/unreadable policy,
including dangling or looping symlinks, refuses merge admission rather than falling
back to the host or an empty allowlist. Valid symlinks remain supported.
Keep this file in private host configuration; it does not change `ship-only-guard`
or select the core/state shipping path.

Before and after fleet policy delivery, run this read-only check on **each host**, using
an explicit required repository inventory independent of that host's policy:

```sh
python3 plugins/push-guard/check_policy.py --home ~/.hermes \
  --require example/service --require daveey/hermes-mods
```

It checks the root and every entry under `profiles/` (including dormant directories),
prints JSON with effective coverage, missing repositories or read errors, and exits
nonzero on any gap. A core-only profile override must fail this check even though its
runtime override is valid and intentional. Fix accidental gaps in the private policy
source and redeploy; intentionally narrower profiles require an explicitly scoped
fleet inventory, not silent unioning or a waived audit. This checks policy only:
separately verify push-guard enablement/discovery in every active profile and fresh
process activation. Offline hosts remain unverified, not passed.

For configured repos use `python3 plugins/push-guard/land.py --repo example/service --pr N --head SHA`.
The helper refuses unconfigured repositories before any GitHub I/O; the default remains
hermes-mods for existing callers. Repo is passed explicitly through every PR, CI, review
validator, CAS merge and readback, not inferred from cwd or mutable global state.
Configuration must be deployed on every agent host that may land these repos and
push-guard must be enabled in that profile. Missing configuration protects only the
built-in repo; external clients and missing/disabled hooks are outside this boundary.

## Human-ruled scoped CI (opt-in)

Required invariant: the default remains all-green when no required checks exist.
Required checks and rulesets are never waived. A scoped landing additionally requires
independent exact-head approval even if its file inventory would otherwise be routine.
No pending, neutral, skipped, malformed or unlisted non-success check is allowed.

Suggested mechanism: pass `--scoped-ci-ruling card_id:comment_id`, repeated
`--owned-checks 'exact check name'`, and repeated
`--allowed-red 'exact check name=attributing_card_id'`. Commas in check names are
literal, not separators. The authenticated Control Plane card detail must contain that
unique comment with author_kind `human` or `user`; agent/system text cannot grant authority.
For new rulings its complete body is `scoped-ci-v1`, a newline, then a JSON object:

```json
{"repo":"example/service","pr":7,"head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","owned_checks":["tests"],"allowed_red":{"unrelated":"t_2222222222222222"}}
```

Repo, PR, full head and the complete check/attribution lists must match exactly.
Existing prose rulings may only be translated in the deployed, source-reviewed
`scoped-ci-rulings.json`, keyed by exact card/comment and SHA-256 of the entire
human comment. Editing this registry is a policy change requiring normal green CI
and independent review, not a runtime configuration or command-line escape hatch.
The original authenticated human comment is still fetched and verified every time.
The bundled translation is limited to its one immutable PR/head; it is not a blanket
CI waiver or authority for future heads. No natural-language inference is performed.

A successful owned suite inside an unrelated red shard uses `suite:plugins/name`.
The ruling's `suite_evidence` maps that owned name to `artifact_id`, `run_id`, `check`
(parent check name) and the archive `sha256`. The parent must be a current completed
exact-head check from that workflow, and must be listed in allowed-red. The helper
fetches authenticated Actions artifact metadata, verifies exact workflow head, ID,
expiry, size and digest, then reads bounded `results.json` directly from the verified
archive without extracting files. The suite must appear once, be PASS/rc=0, have
positive passing tests and zero failures/errors. Missing/expired evidence refuses;
skips are reported, not called passes. Review and all other landing guards remain.

Successful output records the ruling reference/body hash, owned names, complete
allowed-red attribution list and verified owned-suite results. It is the caller's
responsibility to preserve this output in the implementation card's handoff.
Tests `tests_scoped_ci.py` and `tests_scoped_suites.py` exercise the CAS boundary
with synthetic CP/GitHub/artifact transports only; no tests contact live services.

## hermes-mods PR-only policy

`daveey/hermes-mods` PRs use `python3 plugins/push-guard/land.py --pr N --head SHA`.
Run from the deployed checkout or use its absolute path. Run under the normal authenticated
GitHub environment (for example `token-broker exec --scope user/github --reason 'reviewed PR landing' -- python3 ...`).
This path is separate from ordinary fast-forward direct pushes, which retain their existing gates.

The helper reads classic required checks plus applicable branch rulesets. Only an authoritative empty
requirement inventory permits the fallback to **all** checks and commit statuses. Every selected result
must be success on the exact head; missing, pending, cancelled, neutral, skipped, malformed and unreadable
evidence holds. Check app identity is retained; newest runs/statuses replace older results. An independent
non-bot GitHub approval must name the current full head and cannot be from the author or landing account.
Effective changes-requested reviews hold both approval routes. COMMENT prose never approves.

Where the same account implements and reviews, add `--review-task <done-card> --implementation-task <card>`.
The installed `hermes-core-wt-land` review validator must be present; its read-only `review_gate` validates
the completed run/session evidence, locally or through authenticated Board execution records. There is
no caller-supplied receipt file, approval carry or fallback to prose. Missing/incompatible validation holds.
For a delta review, also pass `--worktree /path/to/checkout` at the exact `--head` (a detached
checkout is fine). The helper verifies HEAD, then supplies this Git context to the installed
`review_gate`, which runs the same `review_chain` as ship: full base custody, ancestry/replay
and delta file coverage must all hold. Keep the base history and origin remote available.
After chain verification, `origin/main` must equal the authoritative PR base SHA; stale
mirrors or failed fetches must not widen the full review's file coverage.
No worktree is inferred from cwd; omitted worktree or a broken/unreadable chain still refuses
delta approval. Full reviews and GitHub approvals do not require this optional argument.
A review card listing non-blocking points is held until a non-bot PR comment containing
`<!-- hermes-review-reply -->` is posted after the review completed ("fixed in <sha>", "declined: <reason>",
"follow-up <card>" or "refuted: <evidence>"). Put each point's text and its disposition on one line:
all distinctive words must match, not just a common word or an ambiguous ordinal. The same local
accounting covers actionable current-head APPROVED/CHANGES_REQUESTED/COMMENTED review bodies,
including bots, on both GitHub and Kanban approval routes. Unreadable actionable-review timestamps
hold landing. This is deterministic coverage accounting, not a semantic judgment of the answer.
The installed `review_reply_guard` must be callable and also runs (it never posts).

The selected Kanban validator is opened without following a final symlink, must be a regular
current-user-owned file without group/world writes, and must have root/current-user-owned safe
ancestry (only sticky writable directories are permitted). Only the bytes read from that checked
file descriptor are executed; the receipt includes their SHA-256. Optional
`PUSH_GUARD_VALIDATOR_SHA256` pins those bytes. The mutable `code/hermes/home/bin` fallback is
unavailable without that pin. Unsafe ancestry is refused, not silently repaired by the gate.
These checks do not change activation or the repository's decision-reload contract.

Raw `gh pr merge`, REST PUT (gh/curl/Python), GraphQL merge and auto-merge requests are refused even with
no `push-guards.json`; `PUSH_GUARD=off` does not bypass this PR-only policy. Cancel-auto and GET remain reads.
The helper performs an immediate head-pinned REST merge and exact-PR readback. Do not repeat a merge whose
write outcome is unknown: inspect the PR first. This does not change GitHub permissions. The static agent
hook is defense in depth, not an OS sandbox: opaque programs, dynamically constructed URLs and external
clients are outside its enforcement boundary. Head pinning is atomic; review dismissal/base movement
after the final read is not locked by GitHub's REST SHA parameter. Existing configured overlap guards
for other repositories are unchanged.

Tests: `tests_landing.py` covers the actual helper write boundary, independent/stale/self/bot/dismissed
review, pending/red/missing/unreadable CI, required-vs-all selection, app identity, head changes and raw
CLI/API/auto/Python/GraphQL refusal without config. Run `scripts/test-all --no-core --exact -k plugins/push-guard -k repo-guards`.
`tests_repo_delta.py` covers worktree/CLI plumbing and, when the installed validator is available,
a real Git full-to-delta chain plus missing-worktree, missing-base and outside-coverage refusals.

## Landing-overlap gate (`gh pr merge` on a `require_check` repo)

After the exact-head check passes, the guard asks GitHub's compare API how far the base branch moved since
`merge-base(head, base)`. If any of those commits change a file the PR changes, the merge is refused: the green
check ran on an older base, so the tree that would land was never tested. The message names the overlapping
files, the commits that changed them, and the landing path (`hermes-core-wt ship <slug>` for `wt/*` branches,
otherwise rebase, push, wait for the check on the new head). A moved base with no shared files is admitted.
Compare lists only 300 files; when that list is full and shows no overlap, each PR path's base-branch history is
read instead. Unreadable compares, 1000+ commits of drift, or a truncated compare plus 60+ PR files block as
unverified. `PUSH_GUARD=off` still skips it. Tests: `test_landing_overlap.py` replays PR #475 (refused) and
PR #681 (admitted) from recorded API answers in `fixtures/`, through terminal and execute_code.

## API merges (`gh api`, curl, Python HTTP, GraphQL, `--auto`)

`gh pr merge` is not the only way to land a PR. On a `require_check` repo the guard also gates:

| Entry | Treatment | Tests (`test_api_merge.py`) |
|---|---|---|
| `gh api -X PUT repos/<o>/<r>/pulls/<n>/merge` (also `-XPUT`, `--method PUT`, `--method=PUT`, `{owner}/{repo}`), terminal | exact-head check on the `sha` field (else the PR head), then landing overlap, same messages as `gh pr merge` | `test_rest_merge_pr475_terminal_*`, `test_every_put_spelling_is_a_merge`, `test_rest_merge_checks_the_sha_field_else_the_pr_head`, `test_rest_merge_owner_repo_placeholder_*`, `test_rest_merge_wrapped_in_token_broker_is_seen` |
| the same through execute_code (shell string or subprocess argv list) | same | `test_rest_merge_pr475_execute_code_*[string\|argv]`, `test_rest_merge_pr681_is_admitted[execute_code]` |
| `curl -X PUT …/pulls/<n>/merge` (terminal) | same | `test_curl_put_to_the_merge_endpoint_is_gated` |
| Python HTTP PUT to `…/pulls/<n>/merge` (urllib etc., execute_code) | same | `test_python_http_put_to_the_merge_endpoint_is_gated` |
| GraphQL `mergePullRequest` / `enablePullRequestAutoMerge` (`gh api graphql`, argv, `…/graphql` URL), terminal and execute_code | refused on a guarded repo, or when its PR node id cannot be resolved; points at `gh pr merge --match-head-commit` | `test_graphql_merge_*`, `test_naming_the_mutation_without_calling_graphql_is_not_a_merge` |
| `gh pr merge --auto` onto the guarded branch | refused: the gates run when the command is issued, GitHub merges later | `test_auto_merge_on_a_require_check_repo_is_refused`, `test_auto_merge_on_a_merge_train_repo_is_left_alone` |

A `GET` of the merge endpoint (the "is it merged" read) is not a merge. `PUSH_GUARD=off` skips all of these. Why:
agents landed daveey/hermes PRs with `gh api -X PUT …/pulls/158/merge -f sha=…` on 2026-10-28, a path the guard never
saw; and 7 `gh pr merge --auto` calls hit daveey/hermes in the 14 days to 2026-11-03, one of which (PR #180) merged
before CI finished.

## Decision-module updates in running workers

Once this reload boundary has been activated, running workers pick up changes to
`guard.py` on their next tool call, without exiting. The hook stats its nanosecond
mtime and size before computing a verdict; unchanged code is not re-read. A changed
file is executed into a fresh module, then swapped only after successful loading.
A syntax/load error retains the last good decisions and logs one warning per changed
fingerprint. Successful reloads log `push-guard: reloaded guard.py`.
`__init__.py`, hook registration and tool schemas are **not** hot-reloaded by this
boundary; their existing activation paths still apply.

Regression coverage: `tests/test_guard_decision_reload.py` at the repository root
loads temporary plugin copies and exercises the registered pre-tool hook across
allowed-to-refused edits, syntax errors, recovery and same-second/same-size edits.
