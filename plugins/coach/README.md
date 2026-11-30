# coach

One nudge bus for Hermes, so coaching panels never pile up. It has two channels.

### Demotion-log projection

`Store.demoted()` retains only dismissal timestamps/rule names in a process-local,
eight-path projection. Each call verifies the complete retained prefix by SHA-256
before reusing it; appended complete lines are decoded once, and an unterminated
tail is always reparsed. Rewrites, rotation, truncation and moving clock cutoffs
remain visible. This avoids repeatedly decoding historical payloads on state polls
without truncating the log, persisting an index, changing demotion policy or serving
a TTL-stale result. `Store.read_log()` retains its existing full-history behavior.
The first projection still scans the log; later checks still read/hash its bytes.
Coverage: `test_demotion_log.py` checks reuse across fresh Store instances, append,
rewrites/rotation/truncation, partial tails, clock rollback and legacy errors.

### Deleted SQLite sidecar monitor

`stranded_sqlite_watch.py` scans Linux procfs for retained deleted database WAL/SHM descriptors.
It excludes entire absent profile homes (including tombstoned profiles) as retired-reader cleanup,
not live-database restart incidents. Missing databases inside existing profiles still alert, as do live
board databases. Descriptor evidence alone does not establish corruption, read failures or POSIX lock loss;
new cards require ownership/read verification before an idle-only restart. No database files are changed.
Coverage: `tests/test_stranded_sqlite_retired.py` checks missing/tombstoned/live/live-with-missing-db profiles;
`tests/test_stranded_sqlite_watch.py` retains real child-process deleted-sidecar detection and mock-only filing.


## Frozen root-cap guard

While an approved rollout contract freezes root `kanban.max_in_progress`, `pre_tool_call` refuses a
terminal/`execute_code` mutation of that key (in that exact root home, not a profile home) that contradicts the
frozen value. A queue notice, headroom or a generic go-ahead is not permission; the refusal names the contract and the
queue alternatives (priority, re-placement, local work). Nothing else in config is restricted and no value is
hardcoded: the freeze exists only as a registered record.

- **One root projection.** The record lives in `<root home>/coach/root_cap_contracts.json` (`root_cap.shared_dir`),
  not in each profile's store: a profile agent running `HERMES_HOME=<root> hermes config set ...` meets the same
  registration as a root session. A projection that exists but cannot be read or validated (corrupt JSON, a record
  missing `frozen_value`, wrong types) is a *known-but-unreadable* contract: only a targeted write is refused. No
  projection anywhere means no contract (nothing is frozen). A guard fault (`check` or the module failing to load)
  likewise refuses only a call that names the key; unrelated config and tools keep working.
- **Register** (`python3 root_cap.py register --store <coach dir> --target-home <root> --value N --contract-ref
  <approved artifact> --approval-session <chat> --approval-message <id> --owner-card <card>`; `list` shows state).
  Needs the digest-pinned artifact to state the value, an open owner card and a native typed human approval row
  (same reader as kanban-honest-done: human-opened session, user role, same chat lineage, **newer than the artifact
  revision**) that is positive (no negation/withdrawal), names the key and the frozen value, and names the artifact
  revision (digest prefix or file name) or the owner card. The freeze lapses when the owner card is done/archived; an
  unreadable owner, changed artifact digest or two conflicting active revisions refuse only the targeted key.
  Registration (`register`) stays supported for a freeze whose approval is a native typed message; the approving text must be the user's own first-person approval (a quoted or reported approval, `The assistant wrote: "I approve ..."`, `> I approve ...`, is refused, as are a question (`Did I approve ...?`), single-quoted text and one from a machine-opened chat).
- **Declare** (`python3 root_cap.py declare --target-home <root> --value N --contract-ref <approved artifact>
  --owner-card <card>` plus EITHER `--approval-session/--approval-message` OR an explicit ActionStore operation
  `--action-db --operation --request --revision --gateway --profile --stored-session --native-message --mapping-phrase
  --mapping-rationale --mapping-reviewed-by`) writes a private task-local descriptor of explicit references to
  `<root>/coach/root_cap_sources.json`. It is verified when declared and **re-verified by the guard at every targeted
  call**, in every profile (the descriptor lives in the root store), so there is no separate registration step to
  forget and a missing projection never erases a known protection; the verified record is projected lazily so a later
  permanent supersession has a record to flip. The guard never scans prose: an approval with no referenced descriptor
  freezes nothing. For an `action_operation` source it reads ONE operation read-only and requires: positive
  execution-authorizing `approve` effect, current unwithdrawn revision whose recorded resolution is that operation,
  frozen intent equal to the stored revision, the reviewed capacity wording (the explicit, reviewed mapping from the
  approved wording to `kanban.max_in_progress`, not a hardcoded value), a matching owner namespace/session, the
  owner card's `session_id`, a `scope.sourceRefs` entry naming the owner card, the **canonical native user row**
  (`--native-message`: a user-role row of the owner session lineage in a human-opened chat whose embedded frozen
  decision equals the operation intent; an ActionStore record with no such row is not authority) and (bound rows) the
  scope digest; legacy unbound rows pass on those equalities. A
  withdrawn/superseded approval, unreadable store, edited artifact or unreadable descriptor is a *known but unprovable*
  freeze: only the targeted write is refused, with the exact conflict. A finished owner lapses the freeze.
  The descriptor is an operator/owner step (it holds ids private to a rollout); this plugin never writes one itself.
- **Authorized change**: the user's own native turn (coach goal_scope capture, with its `message_uid`) says
  `authorize ... max_in_progress from <frozen> to <new>` (or cites the revision digest). The deciding chat must be a
  human-opened session (desktop/tui/cli/local); a Kanban/cron/subagent session's opening prompt is machine content.
  Reported speech (`X said ...`, quotes, `> ...`) is not a decision, and any cancellation ("Cancel that", "Never mind",
  "Revoke ...") withdraws the earlier decision, key or not. The LATEST relevant decision wins: a later explicit value
  (`from 7 to 9`) refuses an earlier authorization of 8 and admits only 9. Authority is re-read at every admission. Permanent:
  provenance (decision hash, native `message_uid`, tool and `tool_call_id`) is kept in `root_cap_exceptions.json` and
  the contract is superseded only after `post_tool_call` reads the new value back, in the same locked transaction.
  Temporary: the same decision must also name an existing open owner card whose run/profile (if named) match the
  card's current run and assignee (an unverifiable gateway is rejected, never stored as verified), restore the original
  value and give a restore trigger (owner completion and/or a future UTC expiry).
  Scope is positive, not a list of forbidden temporary synonyms: only an affirmative closed-form permanent
  sentence (for example `I authorize changing root kanban.max_in_progress from 7 to 8 permanently for this rollout.`)
  or a bare single authorization is unbounded. Unknown own scope demands temporary provenance; an unknown relevant
  later restriction invalidates cached terms, including within the same message. Negating one bound alone is not
  affirmative permanence. Owner/restore assignments use closed affirmative forms (`Owner card t_example, run 1,
  this session.` / `Restore root kanban.max_in_progress to 7 on owner completion.`); unknown or withdrawn fields
  replace, never reuse, the earlier field. Compound withdrawals invalidate every mentioned field. The restore trigger
  (owner completion and/or an expiry) is recognised by topic, not by withdrawal wording: any own sentence that
  mentions an expiry, deadline, time limit/box, cutoff, end date, owner completion, rollback time, or a timer/date/trigger
  together with a negation/change signal, or points straight at one (`Expiry cancelled.`, `Forget the 2099 deadline.`,
  `Nuke expiry.`), retires the stale trigger unless it names another object (`My passport expires next year.`,
  `The report deadline is Friday.`); a false positive only asks for a fresh `Restore ... to N <trigger>` sentence. A later genuine
  `Make that permanent.` or a fresh complete assignment remains possible.
  **Adjacency window (the structural rule).** The authorizing message and the next three human messages after it
  (`_FOLLOWUP_WINDOW`; user rows carry no assistant boundary, so a fixed count is the deterministic stand-in for
  "before the next assistant turn") are one conversation about the decision. Inside it every own, affirmative,
  non-question, non-quoted, non-reported sentence is judged by a CLOSED grammar, not by a vocabulary: it is a no-op
  only when it is a courtesy/acknowledgement (`thanks`, `ok`, `yes, go ahead`, `keep going`, ...), valid owner/restore
  terms, an affirmative permanence sentence, a restriction (bounded intent) or the authorization itself. Anything else
  (`Scratch the conditions.`, `No strings attached.`, `Friday only.`, `Good for this sprint.`) clears the stored terms
  and marks the decision temporary, so the write refuses until a fresh valid `Owner card ...` / `Restore ... to N
  <trigger>` pair or an explicit permanent supersession exists. A question is recognised by a question mark or an
  auxiliary plus a subject (`Did I ...`, `Is it ...`), someone else's words by a third-party attribution or quote, so
  `Do it without conditions.` and `Disregard what I said earlier ...` stay the user's own. **Residual (documented, not
  closed):** a restriction sent more than three human messages after the authorization is judged only by the older
  topic gate (restore/owner/trigger/bound vocabulary), so unfamiliar wording that far away is not recognised, and an
  unrelated own sentence inside the window costs one fresh terms sentence (a deliberate false positive). These
  deterministic English forms are
  intentionally conservative: unsupported wording may refuse this frozen-cap write and require a clearer decision;
  this is not natural-language equivalence or a general configuration-edit ban.
- **Storage**: every read-modify-write holds an exclusive `flock` on `<store>/.root_cap.lock` (threads and processes),
  writes a unique temp file, fsyncs, replaces atomically and reads back; completion is matched on tool + args + call id.
- **Recovery**: `root_cap.due_restores()` lists temporary exceptions whose trigger fired. `restore` only when the
  config still holds the override AND the contract revision it was granted against is still active; anything else is a
  `conflict`. `pre_llm_call` delivers the due/conflict notice as coach context to the owner's chat (`owner_ref.session`)
  and once to the next live chat when the owner's chat is gone (`root_cap.due_notices`), persisted in
  `root_cap_notices.json` per exception + action + chat (so a restart or another chat never repeats it), and logs one
  `root_cap_restore_due` coach event. A restore notice names the `hermes config set` the guard admits; a conflict
  says do not overwrite. No timer or auto-restorer is installed; the owner performs the restore.
- **Parsing**: executable `hermes config set` (wrappers, `bash -c`, `eval`, `$(...)`/backticks in unquoted *and*
  double-quoted words, heredocs that feed a shell or `python -`, `-p/--profile`, `HERMES_HOME=`), in-place
  `sed/yq/perl` or redirects onto the root `config.yaml` that name the key, and literal `terminal()`, `subprocess`,
  `os.system` calls in `execute_code` (constants and simple assignments folded). Single-quoted text, `echo`/`grep`
  arguments and `cat <<'EOF'` bodies are data. Dynamic commands or config-API writes that name the key are refused as
  ambiguous. Direct-edit paths are resolved the way the shell resolves them: `$HERMES_HOME`/`${HERMES_HOME}`/`$HOME`,
  variables the command assigned, `cd`/`pushd` inside the command and the terminal `workdir`; a config writer whose
  target cannot be resolved (unknown `$VAR`, `$(...)`, relative `config.yaml` with no established directory) and that
  names the key is refused as unverifiable (`tests/test_root_cap_direct_edit.py`, terminal and execute_code).
  Unrelated keys, reads and other files stay allowed. This is not a sandbox: scripts run from files and fully
  dynamic Python are not covered.

Tests: `tests/test_root_cap_guard.py` (matrix on both tool entry paths, native-session fixture) and
`tests/test_root_cap_hardening.py` (independent-review findings R1-R6, distinct profile stores, concurrency race,
real-bash grammar ground truth with a fixture-owned fake `hermes`) and `tests/test_root_cap_activation.py` (declared
sources with no registration, a real user-steps ActionStore operation, quoted-approval refusal, notice delivery and
dedupe) drive the real registered callbacks. They are
callback-level evidence, not live gateway activation proof.

## Nonblocking profiler attachment

`pre_tool_call` refuses attached `py-spy record`/`top` commands without `--nonblocking`.
A sampling duration does not bound stop-the-world pauses when ptrace falls behind.
Use bounded nonblocking sampling for live services; launch an isolated fixture under
py-spy when consistent blocking snapshots are necessary. One-shot `dump` is unchanged.
The accidental-command guard covers terminal commands, common sudo/env/nice wrappers,
quoted SSH/shell payloads, and literal `terminal(...)` calls inside `execute_code`.
It ignores redirection filenames and command-looking data. Dynamic Python commands,
script contents and general shell evaluation are not covered; this is not a sandbox.
`tests/test_profiler_safety.py` exercises both tool entry paths and the registered hook,
with safe/non-executing controls and redirection/wrapper regressions.

## Steer ACK polls

`pre_tool_call` refuses (`agent_block rule=steer_receipt`, `steer_receipt_guard.py`) a presence/aggregate probe
(`count`/`exists`/`total`/`sum`, `select 1`) over `task_comments` whose body filter (`LIKE`/`GLOB`/`instr`) names
an ACK token. A mid-run steer carries its own reply token, so that poll counts the request as the worker's
acknowledgement and never checks delivery. The block message points at the kanban-orchestrator skill's read-only
`scripts/steer_receipt.py`, which reports posted / delivered / acknowledged separately. Row reads
(`select id, author, body …`) stay allowed. Covered paths: terminal command text (ssh/`bash -lc` escapes
normalized) and `execute_code` source text; this keys on the demonstrated shape, not general SQL analysis.
`tests/test_steer_receipt_guard.py` exercises both paths and the registered hook.

## Long wait before the first reply

`pre_tool_call` refuses (`agent_block rule=long_wait_pending_reply`, `long_wait.py`) one foreground wait of 60 s or
more while the user of a live chat has had no reply this turn: a `terminal` call whose `sleep`s add up to ≥ 60 s
(`background=true` is never refused), or a `process_manage` `wait` with `timeout` ≥ 60 (none = the terminal default).
The message: reply now with what you know, then run the wait with `terminal(background=true, notify=true)`.
"Replied" is an `on_interim_message` with text, or (that hook is queued, so it can lag the tool call) a persisted
assistant row with text after the session's last user row in `state.db` (read-only, checked only on the block path).
Quiet for cron, Kanban (`platform=kanban` or `HERMES_KANBAN_TASK`), subagents, a session whose turn start the coach
did not see, and an ask that requests the delay (`wait`, `later`, `after`, `in N min`). Held once per turn: the same
wait again goes through, logged `long_wait_repeat`. Origin: self-heal agent-f1f8b24e9d (a `sleep 135` "waiting for
telemetry" after the update had already finished). Tests: `tests/test_agent_channel.py -k long_wait`.

`live_chat_sleep` (same module, `check_stale`) covers what that rule leaves: a foreground `terminal` wait of ≥ 60 s,
or any loop with `sleep` (unbounded), in a live chat whose last status (interim message, or assistant text in
`state.db` when that hook lags) is older than 120 s. The message: reply with the status (what is done, what you are
waiting for, until when), then wait with `terminal(background=true, notify=true)` or a scheduled card and end the
turn. Same quiet cases; skipped in a turn `long_wait_pending_reply` already held (one redirect per turn); held once
per turn itself, the repeat logged `live_chat_sleep_repeat`. Origin: self-heal agent-57d0cd6941 / agent-9dd87a311d
(one early interim line, ~25 tool calls, then a foreground `sleep 200; … ship` after a quota brake, and "why are you
not answering me"). Tests: `tests/test_live_chat_sleep.py`.

`scheduled_kill` (`scheduled_kill.py`) holds the first `process_manage kill` of a running background job that is
still sleeping toward a scheduled run: a literal `sleep` of >= 60 s or a computed `sleep $secs`, outside a poll loop.
The refusal states the computed wake time (start plus the `sleeping N` the job printed, else its literal sleep) in
local and Pacific time, and asks for a tool check of the target before the kill, not in the same batch. It applies to
any session type. It is held once per (session, job), and the repeat is logged `scheduled_kill_repeat` and goes
through. A job whose sleep is over is never held. Origin: self-heal agent-d483b8fda1. The agent killed a valid
00:01 PT job (`sleeping 10185`) because its own arithmetic said "~50 minutes", in the same batch as the `date` check
that proved the job right. Tests: `tests/test_scheduled_kill.py`.

## Answer first (stop demand, plain question)

`answer_first.py` classifies the live user's own message at `pre_llm_call` (notices, `[System note…]` and compaction
rows are not his words; Desktop's `[Turn stopped…]` prefix is stripped):
- **stop**: a demand to stop acting or just answer ("stop", "stop doing things", "answer my question", "just answer")
  with no new action asked for ("stop the gateway", "stop and revert that" are actions). `pre_tool_call` refuses
  every tool call of that turn (`agent_block rule=answer_first kind=stop`): reply in text from what you know.
- **question**: an explain/why/what/status question with no action verb in imperative position ("i asked to set up
  X" is narration; "can you set up X?" is a request). Reads are fine; after 6 calls or 120 s with no text to the user
  the next call is refused once (`kind=question`), the repeat goes through (`answer_first_repeat`).
Quiet for cron, Kanban workers, subagents; `COACH_ANSWER_FIRST=0` disables. Origin: self-heal agent-e9ebbbb4cd (an
"explain what this session is doing" got 13 silent calls, and after "STOP DOING THINGS< ANSWER MY … QUESTION" two more,
one filing an approval request). Tests: `tests/test_answer_first.py`.

Runtime memory-context blocks and image attachment markers are removed before the short-question
length limit is applied. Reasoning-only interim text does not count as an answer.

## Narrate silent tool chains

`narrate.py` allows four consecutive tool calls without public assistant text, then refuses the
next call once per turn (`agent_block rule=narrate calls=4`). The reminder asks for one plain
visible line explaining what is being checked and why; retrying the call is allowed. A visible
interim line or text stream delta resets the streak; reasoning deltas and think/memory blocks do
not. The refusal does not consume answer_first's six-call budget. Stop demands retain priority.
Cron, Kanban workers and subagents are exempt. `COACH_NARRATE=0` or the coach per-rule off-list
disables it. Tests: `tests/test_narrate.py` (runtime-shaped hook replay plus core-free counters).

## Traceback attribution

Bug detection decodes JSON tool envelopes before inspecting frame paths and exception tails.
Bundled Python under `tools/python-*/lib` is not Hermes source. For `execute_code`,
executor frames above the last `<cell>` frame do not establish a core defect; real Hermes
frames below that boundary still do. Successful cell output quoting a traceback is ignored.
Qualified exception names are retained instead of collapsing distinct failures to `traceback`.

Regression coverage: `tests/test_bug_traceback_attribution.py` exercises raw/dict/JSON/guidance-suffixed
results, three JSON parsing failure shapes, true core failures, and observer recording.
`tests/test_agent_channel.py` retains the existing raw traceback and infrastructure/refusal checks.
This changes defect attribution, not the execution or parsing of caller code.

## Per-rule off switch (`off.py`)

Any coach rule can be turned off on its own:

```yaml
plugins:
  entries:
    coach:
      settings:
        off: [poll_loop, long_session, tip:kanban]   # or a comma string
```

`COACH_OFF=poll_loop,long_session` (env) wins over the config; `COACH_OFF=none` clears it. The default is an empty
list, which changes nothing. A listed rule never fires, wherever it would have fired:

| Path | Names it accepts |
|---|---|
| Agent hints (`AgentCoach._fire`) | the hint's rule: `no_checkpoint`, `poll_loop`, `empty_wait`, `repeat_failure`, `search_cap`, `card_claim`, `plan_first`, `cleanup_sweeper`, `kanban_db_write`, `gated_dispatch`, `metric_split`, `hub_ssh_heavy`, `widget_send`, `live_checkout`, ... |
| Agent blocks | `live_checkout`; `long_wait` (both waits) or `long_wait_pending_reply` / `live_chat_sleep` |
| Reply check | any reply rule (`report_only`, `handoff`, `confirm`, ...), dropped from `reply_check.settings()["rules"]` |
| Desktop panels (`Store.gate`, reason `off`) | the panel rule (`hermes_bug`, `move_to_board`, `long_session`, `still_broken`, `screenshot_midturn`, and the peer panels sharing the gate); `tip:<id>` for one tip, `tips` for all |
| Turn-start hints | `stalled_goal`, `status_plain`, `status_fresh`, `relay_repeat`, `answer_first`, `compute_envelope`, `lessons` |

The existing switches (`COACH_REPLY_RULES`, `COACH_LESSONS`, `COACH_TIPS`, `COACH_STALLED_GOAL`, ...) keep working
beside it. The first time a listed rule would have fired in a session, coach logs `{"event": "off", "rule",
"session_id"}` once, so stats show it as off rather than quiet. Config is re-read at most every 15 s.
Tests: `tests/test_off_switch.py`.

## Agent channel (invisible to you)

The plugin watches the agent's own tool calls. When it spots a known anti-pattern, it attaches a one-line hint to the
tool result the model reads next: a `coach_hint` key on JSON results, otherwise a `[coach] …` line. A hint still
pending at the end of a turn rides the next turn's `pre_llm_call` context. Each rule fires once per key per session.

| Rule | Trigger | Hint |
|---|---|---|
| `repeat_failure` | the same (whitespace-normalized) command or code fails 3× | stop retrying, reproduce, form one hypothesis, test it (systematic-debugging) |
| `poll_loop` | `sleep` inside a `while/until/for` loop, or ≥3 sleep/poll calls in the last 10 | `terminal(background=true, notify=true)` or a Kanban card, then end the turn |
| `no_checkpoint` | 40 tool calls in one user turn | write a state summary before more tool calls |
| `live_checkout` | `write_file`/`patch` under the running Hermes checkout, or `git commit/pull/reset/…`, `sed -i`, `npm run pack` there (HEAD moves, repacks and non-ignored file writes are refused up front by the guard below) | use `hermes-core-wt new/ship` |
| `kanban_db_write` | a `terminal` command or `execute_code` script that names a `kanban*.db` and runs `UPDATE`/`INSERT`/`DELETE` on `tasks`, `task_runs` or `task_events` (reads never count). Once per session, on the same call (also checked in `transform_tool_result`) | use the `kanban_*` tools; a PR contract on a repo with no required checks completes with `kanban_complete` `metadata.contract_waiver`; a damaged board: `hermes kanban recover` |
| `cleanup_sweeper` | a successful call that schedules a recurring job whose command archives, deletes, removes, kills, prunes, cleans or purges: a crontab or `/etc/cron.*` write with such a cron line, `cronjob_manage` create/update (not a one-shot `in …`/ISO schedule or `repeat=1`; direct or via `tool_call`), `systemd-run --on-*`, a `systemctl enable/start <x>.timer` whose `<x>.service` ExecStart (written this session) cleans up, or a launchd plist with `StartInterval`/`StartCalendarInterval` whose program cleans up. `crontab -l`, removals, one-off cleanups and failed calls stay quiet. Once per session, on the same call (also checked in `transform_tool_result`). agent-a5ac5f1cac | a sweeper hides a leak: load five-whys, find and fix the producer that failed to clean up, remove the job, or say in the reply why the producer can't be fixed |
| `metric_split` | a `kanban_complete` summary/result, `kanban_comment` body or `kanban_create` title/body (direct or via `tool_call`), or the turn's final reply, with a score (a decimal or a percentage, optionally `± x`) next to BPB, bits-per-byte, perplexity/ppl, accuracy/acc or loss, in a clause (split at sentence stops, `;`, newlines, table pipes) naming no split (val, validation, dev, test, train, held-out, eval). `$2.572`, integers ("0 rows") and labelled numbers stay quiet. Once per number per session; a handoff gets it on the same call (also checked in `transform_tool_result`), a reply with the next turn's context. Hint only, never a refusal. agent-05bb25439d | name the split and metric with every score ("1.787 val BPB"), read from the source table or README, so nobody tables a val score beside test baselines; a closed card gets a kanban_comment with the labelled numbers |
| `card_claim` | a `kanban_create` title/body, `kanban_comment` body or `kanban_complete` summary/result (direct or via `tool_call`) stating a fleet-wide state (`every/each/all [N] hosts/machines/workers/gateways/runners has/have/are/run ...`) or an absence (`stopped reporting/running/firing`, `went silent`, `hasn't reported since`) as fact, in a clause with no condition, plan or target (once, until, if, when, should, must, will, verify, next, by design) and not marked unverified/hypothesis. Once per claim per session, on the same call (also checked in `transform_tool_result`). Hint only, never a refusal. agent-2bdd943d68 | read back each host and compare with GitHub (`git ls-remote`), not a scratch clone's origin; read the trigger (workflow `on:`, cron interval) before calling a missing run a fault; cite the readback or mark it unverified; a closed card gets a correcting kanban_comment |
| `search_cap` | a successful `terminal`/`execute_code` GitHub read (command or code names `gh`, `github` or `graphql`, so a `token-broker exec --scope user/github -- script.sh` counts) whose output prints a count of exactly 1000: `n=1000`, `total: 1000`, `runs 1000`, or a bare `1000`/`1,000` line from `wc -l`/`jq length`. Numbers inside other numbers (`431000`, `1000.5`) and prose about the cap stay quiet. Once per session, attached to the same result (also checked in `transform_tool_result`). Hint only. agent-321e1c0705 | GitHub search and Actions run lists stop at 1000 and `--paginate` ends there silently: select `issueCount`/`total_count`, split the window under 1000 (`merged_since.py` exits 3), before any none/all claim |
| `gated_dispatch` | a `delegate_task` spawn whose result is `{"status": "dispatched"}` (background) and whose goal makes the work conditional on admission: "obtain/acquire … reservation/slot/admission … before editing", "if pacing/quota/admission … bars/refuses …", "only if/once/after … admitted/reservation". Once per delegation, attached to the dispatch result (`transform_tool_result`). Hint only; 5 of 2591 hub spawns over 14 days match, all real gates. agent-376c3d93de | the helper is dispatched, not started: report it as conditional ("starts only if admitted") until its result shows the slot, never "started", and say what happens if it is refused |
| `hub_ssh_heavy` | a `terminal` command, in a session not on the hub, whose `ssh <hub>` (or `hub-admin`) remote command runs a suite or CI wait: `pytest`, `run_tests.sh`, `wait_for_ci.py`, `vitest`, `npm test`, `test-all`, `unittest`, `hermes-core-wt test`. Hub = `hermes-hub`/`hub`, `COACH_HUB_HOSTS`, or an IPv4 one of those names resolves to. Hub-runtime commands (logs, board, reproductions) never count. Once per session, on the same call (also checked in `transform_tool_result`). agent-24dac018a6 | raw ssh skips the hub's CPU admission gate: a pool-worker card (`runs_on=["pool:worker"]`) or `hermes-core-wt test`, which moves to a worker while the hub is over its gate |
| `widget_send` | a `write_file` (content) or `patch` (new_string) to an `.html`/`.htm`/`.xhtml` file that calls `hermes.send(` and either has a call whose result is never read (no `await`/`return` just before it, no `.then(` within 400 chars after) or uses `localStorage`/`sessionStorage`. `data-hermes-send` attributes alone never count. Once per file, on the same call (also checked in `transform_tool_result`) | the widget rules: 500 characters and one send per second, await the `{ok}` ack, retry when throttled, show other failures, chunk large data; no browser storage in the sandboxed frame, keep state in the widget's file |
| `empty_wait` | a finished `terminal` call or `process_manage` job whose command contains `wait`, exit 0, and output empty, `{}`, `[]`, `None` or `null`. Once per job, on the same result (also checked in `transform_tool_result`) | a wait that printed nothing may have matched nothing: check it watched the runs you expect; for dispatched GitHub runs use `wait_for_ci.py --run-id/--expect`, which exits 1 on an empty manifest |
| `plan_first` | the user's message is a new build ask (build/implement/extend/create… plus 25+ words, not a fix/bug report, not a "go"), the user has seen no reply in this session (no final reply, no answered `clarify`), and the agent makes its first project edit: `write_file`/`patch` outside scratch (`/tmp`, `$TMPDIR`, `~/.hermes/cache`, `~/.hermes/plans`; `COACH_SCRATCH_ROOTS` overrides), or a terminal `git commit` / `git worktree add` / `git apply` / `sed -i` / output redirect into a git repo, or the same `write_file`/`patch`/`terminal` helper calls inside `execute_code` (literal strings, string assignments, concatenation, f-strings, `os.path.join`/`Path(...)`/`/`, `expanduser`, `$TMPDIR` lookups, loops over string literals, imported aliases). A path with a dynamic tail is judged by its statically known prefix: `R + k` in a loop with `R` outside scratch fires, the same under `/tmp` or `$TMPDIR` does not. A path with no static prefix at all (a function's return value) is not inferred and stays quiet. Comments, code quoted as content and calls hidden behind user-defined functions do not count. Never for cron runs or subagents. Once per session | post the plan as the reply and end the turn for the user's go |

### Deterministic agent-hint outcomes

New `no_checkpoint` and `poll_loop` `agent_hint` records carry a unique `hint_id`.
Taking a queued hint for a string tool result (or the next turn's context) starts its
observation window. Legacy hints without IDs are delivered unchanged but never inferred
into outcomes. Non-string results leave hints pending rather than consuming them unseen.

`pre_tool_call` reserves the next five calls **started after delivery**, using
`tool_call_id`; `post_tool_call` supplies their observations. Thus neither the delivering
call nor already-running parallel siblings count, regardless of transform/post ordering.
A full window waits for all five terminal observations, even when they finish out of order.
Each resolved hint logs one `agent_hint_outcome` with `rule`, `hint_id`, `session_id`,
`heeded` (boolean), and short `evidence`:

- `no_checkpoint`: heeded by a subsequent nonempty `on_interim_message`/final report,
  or a successful direct `kanban_continue`, `kanban_comment`, or `kanban_heartbeat`
  result. Failure payloads do not count. A fully observed five-call window without
  either is false.
- `poll_loop`: heeded if the window contains fewer than three calls classified by the
  existing `is_poll` predicate and no foreground shell loop classified by `is_poll_loop`.
  A normally completed turn can close a shorter fully observed window, including zero calls.
  A background shell loop is not a foreground violation (its existing sleep classification
  still contributes to the polling-call count).

State and a reentrant lock survive in-process plugin reloads, isolated by session and
coach home. Repeated callbacks do not create duplicate outcomes. Correlation and recent
completion IDs are capped at 256 calls per session. Missing pre hooks/IDs, unknown or
cancelled observations, incomplete windows at a turn boundary, failed/empty turn endings,
and process shutdown/restart produce **no boolean outcome**, not inferred success/failure.
Tracking adds no model calls or per-tool database reads; events use the existing log sink.

Limits: this measures observable behavior, not whether a report is useful or a hint caused
it. Commentary is ordered by callback receipt: core's asynchronous hook only supplies
session/text, so a pre-delivery message whose callback arrives late cannot be distinguished
from a new message. Opaque `tool_call`/`execute_code` wrappers are not unpacked into checkpoint
successes; direct checkpoint tool hooks are covered. State survives plugin reload, not a
process restart; the latter leaves unresolved hints without outcomes. Tests drive both
hook orders, concurrent completions/commentary, boundaries, legacy delivery, failed
checkpoints, missing observations, and fresh-module reload adoption in
`tests/test_agent_hint_outcomes.py`; no production rollout is asserted by these tests.

The live checkout is the tree that `hermes_cli` is imported from. Override it with `COACH_LIVE_CHECKOUT`.
The `live_checkout` hint attributes each mutation to its own directory (`git -C`, the last `cd` including one after a
newline or inside `bash -c '…'`, or `workdir`) or to a live path in the same simple command, so `cd other-repo && git
pull; grep x ~/.hermes/hermes-agent/f.py` no longer fires; `$VAR` redirect targets and whole-line `#` comments don't
count. The hint is checked in `transform_tool_result` too, because core's sequential path runs that hook before
`post_tool_call` and the hint used to land on the NEXT (often read-only) call. Backtest over 102k past terminal calls:
hints 296 → 131 (0 new), blocks unchanged at 61 (one false block gone, one newline-`cd` live merge now caught).

**Live-checkout guard (`pre_tool_call`, blocks before running).** A terminal command that would move the live
checkout's HEAD (`git commit/pull/reset/checkout/switch/merge/rebase/am/cherry-pick/revert`, attributed per
command through `git -C` or the last `cd`), repack the running app (`npm run pack`, `hermes desktop --build`) or run
`hermes update` is refused, and the message points at `hermes-core-wt`. Why: each HEAD move makes every backend
report code skew, Desktop restarts, and in-flight turns die in every chat. On 2026-10-13 the MacBook Desktop quit
about 10 times this way. `git checkout -- <file>` (discarding live edits), read-only git, worktrees and scratch
clones pass. A backtest over 37.6k past Hermes terminal calls blocks 43, and every sampled one was a real live-tree
HEAD move or repack. Escape hatch for a change the user explicitly asked for: start the command with
`COACH_ALLOW_LIVE=1`. Blocks are logged as `agent_block` in `log.jsonl`.

**Live-tree file writes are refused too.** `write_file`/`patch` (incl. V4A `*** Update File:` paths) on a path in
the live checkout, `execute_code` that writes a tree path (or hands `terminal()` such a command), and terminal writes
there: output redirects, `sed -i`/`perl -pi`, `cp/mv/install/rsync/ln` destinations, `tee/rm/truncate/touch`,
`patch`, `git stash/apply/rm/mv`, and Python heredocs / `python -c` scripts that have a write call and name a tree
path (relative paths resolve against the last `cd`/`workdir`/`os.chdir`). Why: backends lazily import from the tree,
so even a transient edit can load live, and `hermes update` stamps the version `.dirty` (2026-10-28: a heredoc
`open(p,'w').write(...)` on `hermes_cli/kanban_wake_check.py`, reverted a minute later). Gitignored paths (`logs/`,
`venv/`, build output) and reads (`read_file`, `cat`, `grep`, `sed -n`, `git log/status/diff`, `git stash list`,
`git apply --check`) pass. `node_modules/` at the tree root or one level down (`web/node_modules`) is gitignored but
refused: `cp/mv/rsync/ln` into it (terminal), Python `shutil.copytree`/write calls naming it (terminal heredoc and
`execute_code`), and `npm/pnpm/yarn/bun install|i|ci|add|update|remove|...` run with cwd (`cd`/`workdir`) or
`--prefix`/`-C`/`--dir` in the tree (`-g` passes). It is the live dependency install the backends and the
`hermes update` tail resolve from (2026-10-29: a hand-copied `@rolldown/plugin-babel` not in package-lock.json broke
the web typecheck and the update tail failed 6x); the refusal points to a worktree with its own `npm ci`. Escape hatch: `COACH_ALLOW_LIVE=1` at the start of the command or in the `execute_code`
source; for `write_file`/`patch`, in the process env. Tests: `tests/test_live_checkout_writes.py`.
**Compute envelope (`compute_envelope.py`; `pre_tool_call` on `kanban_block` + `pre_verify`).** The standing rule
(rent-machine skill, `~/AGENTS.md`): after the user's go on a job that needs a GPU, an agent may rent one single-GPU
machine up to $25 total without asking. A deterministic classifier (no model call) catches a `kanban_block`
(direct or through `tool_call`) or a final reply with a sentence that asks for a decision (approve, may I, want me
to, reply "…") about compute or money (GPU, rent, Vast/RunPod, outside Slurm, budget, $N), in a text about compute.
It stays silent when any total is above the envelope without a bounded small top-up (hourly rates don't count),
the machine is multi-GPU / multi-node, or the sentence is about a credential (token-broker grant, SSH key, password,
2FA, sudo). Incremental single-GPU spend strictly under $20 is pre-approved even across the original $25 cap.
Explicit additional/extra/top-up amounts are bound to their numbers, with named prior spend/current budgets
used only to check the resulting total; a small unrelated figure cannot excuse a much larger cap. Authority also
accepts a total less than $20 above a user-approved budget (including persisted answered asks), but not a user
historical-spend mention or an explicit fixed limit. Plain new caps without incremental context retain the original
$25 check. An explicit increment of $20 or more and multi-GPU/multi-node keep their approval check.
`tests/test_compute_topups.py` covers reply/block/create, $19.99/$20 boundaries, later top-ups, arithmetic, and provenance.
The first hit
per session and surface holds the block / the turn once with a note to rent within budget and carry on (logged
`agent_hint` / `reply_nudge`, rule `compute_envelope`); a repeat goes through and is logged as `agent_fault`.
Origin: defect agent-962f3f10ff, where three blocks and an "approve $20 / use metta1 directly" menu left a ~$5-10
experiment blocked for 5 days; `tests/test_compute_envelope.py` replays both verbatim. Env:
`COACH_COMPUTE_ENVELOPE=0` turns it off, `COACH_COMPUTE_ENVELOPE_USD` changes the cap (default 25).
It reads only text addressed to a human (`block_text(..., human_only=True)`): replies, a `kanban_block`'s reason and
human_request, and a `kanban_create` only when it is created blocked or carries a human_request (body + request). A
card that runs at once is a worker's brief, never an ask to David: a running plan card listing "compute quote and
approval stages A/B/C" was held as a spend ask (`tests/test_compute_envelope_audience.py`). compute_authority still
reads every card body, but not a create's human_request (that is the ask itself). On a `kanban_block` it reads the
reason, and the human_request unless the answer decides over-envelope compute: when its consequence clauses
(`Unblock = ...`, `archive: ...`, `Yes = ...`, or `choices`) name a figure above the cap or multi-GPU, that compute is
the question put to David, not a declaration (`tests/test_compute_block_human_request.py`). A cap in the reason, or
beside an answer that decides no compute ("Unblock = continue"), is still held.
**Compute authority (`compute_envelope.py`; same hook, rule `compute_authority`).**
The other side of the envelope holds agent-declared GPU/rental caps above $25 or multi-GPU plans once,
including `kanban_create.body`, direct/deferred `kanban_block`, the reply's `pre_final_gate` and its
`pre_verify` backstop. User-only conversation scope is recovered with `goal_scope.recover_scope` (native
capture and verified compression ancestry); assistant/tool claims, dispatched briefs and unknown/remote
origin evidence do not grant an exemption. Matching user dollars or explicit multi-GPU permission exempt
the declaration. A bare yes ("approved", "yes", "go ahead") to a priced ask exempts up to the figure
that ask named (`answered_asks`): the ask must be an asking sentence ("Approve or decline $36 total ...",
"May I rent ... up to $40?") in the assistant text the reply directly answers (tool rows skipped, another
user row, a compaction summary or an observed row breaks the pair). The pair counts after compaction too:
for a would-be hold only, the check also reads the session's persisted display transcript
(`goal_scope.display_transcript`: core's display projection over the verified compression lineage, compaction
generations folded, rewound rows left out; another profile's session or one over 20,000 rows reads as empty),
because compaction moves an answered ask out of the live window but the approval does not expire with the
context. Each read logs `authority_persisted_read` (`ok`, `usd`); a failed read credits nothing.
A Kanban worker's approval lives in its card's origin chat, not in its own session, so for a would-be hold
`origin_authority.py` also reads the chat each origin sub names (`kanban_notify_subs` `platform='hub'`,
`{"reason": "origin"}`, chat `<gateway>/<profile>/<session>`): this gateway through `display_transcript`,
another gateway through the session-mentions Desktop relay (`authority_read`: the whole display transcript
paged oldest-first with compaction history, slimmed to each user row plus the last assistant text before it).
The same `answered_asks` rules apply, so only a typed yes in that chat counts; the card body, its comments and
agent relays into the chat never do. No live courier for the gateway, a Desktop without `authority_read`, an
unclaimed request (15 s) or a timeout (40 s) credits nothing; each read logs `authority_origin_read` (`origin`,
`ok`, `usd` or `error`) and is cached per origin (10 min, failures 2 min). A successful read is also recorded in
`<coach root>/origin_authority.json` (30 days): the origin is often a sleeping laptop and each Kanban run is a new
process, so a later failed read credits the figures that record holds (logged as `recorded_usd`), and the next
successful read replaces it. Declarations ("I will rent with a $3,000 cap"), the assistant's own or retold
"approved", an unpriced question in the same message, conditions ("approved, but ...") and runtime rows
inherit nothing; "Approve $50 or $100?" + yes credits $50. Only typed user text counts anywhere: notice
and relay rows (`[chat-closeout] ...`, `⏸ [hub:default] ...`) never grant dollars, even when they quote
the ask. Questions, denials and injected task/skill wrappers are not approval; teardown caveats
in a separate clause do not erase it. Genuine approval requests and historical spend reports pass.
A dollar figure is a declared cap only when a cap word governs it (`cap_amounts`): "$60 cap", "budget: $3,000",
"up to $3000", "spend $3000", "capped at $90", "$3000 GPU budget", "spend no more than $70", with only connecting
words (of, at, is set to, under, no more than, GPU, rental, ...) in between, in the same clause. Sharing a
sentence with a cap word is not enough, so an account or spend readback ("**Spend:** credit is $103.49",
"Spend so far is $0.56 of the $36", "budget: $40 left"), a quoted example ("OK to spend $500/month?") and a
figure in prose about the check itself ("the $36 check runs before the lock") pass; the cap is caught where it
is declared, not where a readback later mentions it.
The nudge quotes the standing single-GPU/$25 rule and directs calibration inside it, then a blocked card
asking for a number. A repeat logs `agent_fault` and passes: this is deterministic coaching, not a hard
purchase or budget authorization boundary. Ambiguous language can still require agent judgment.
Tests: `tests/test_compute_authority.py` covers all three surfaces, deferred creation, the reply backstop,
$215 approval, $20 caps, past spend, provenance, numeric/word GPU counts, one-shot behavior, and the
answered-ask flow with its negatives, the cap binding (`test_readbacks_quotes_and_unbound_figures_are_not_caps`:
the six live false holds of 10-31 .. 11-02 verbatim plus two readback shapes; `test_bound_cap_phrasings_are_held`)
; `tests/test_compute_authority_persisted.py` replays the 2026-11-01 live
false hold (David's "approved" to the $36 ask, compacted out of the window, then "Spend so far is $0.56 of the
$36 cap") through a real SessionDB on all three surfaces, and covers a rewound yes, an unpriced ask, a summary in
the live or persisted transcript, the read only on a would-be hold, a failed read, and the empty cases;
`tests/test_compute_authority_origin.py` replays the hub worker of card t_01a193e011b0a776 (origin chat on
gateway `macbook`, served by a fake Desktop courier from a real SessionDB): $36 passes on all three surfaces and
$100 is held, a card body alone, an agent relay, an agent's retold approval and an unpriced yes credit nothing,
and no courier, a stale Desktop and an unclaimed request all hold;
`tests/test_compute_envelope.py` preserves the original under-use behavior.

**Block-time handoff (`pre_tool_call` on `kanban_block` / `kanban_create` / `tool_call`).** A Kanban ask to the user
ends the worker's run before the reply check below ever runs. So a `kanban_block` with kind `needs_input`/`capability`
or a `human_request`, or a `kanban_create` with a `human_request` (direct or through `tool_call`), is judged with the
reply judge's `handoff` rule (same threshold), using the block text and the turn's tool log. On a hit it is held ONCE
per session and card with a nudge to try it first (terminal fetch of a private URL, the public site's tab, vault,
token-broker); the same block again goes through, so it can't loop. Logged `agent_block` / `block_checked` /
`block_handoff_repeat` (rule `block_handoff`). Judge errors fail open. Origin: defect agent-19492bff76, a worker that
asked David to open a tailnet URL and click Create after one refused browser call. Off: `COACH_BLOCK_TIME=0` or
`plugins.entries.coach.settings.block_time: false`; it also follows `COACH_REPLY_RULES` (no `handoff`, no check).
Tests: `tests/test_block_handoff.py`.

### Reply check (`pre_verify`, before the turn ends)

When the agent stops with its final message, `reply_check.py` looks at it once per turn. A regex prefilter
finds candidates. The aux task `coach_reply` then judges them, given the user's ask, the turn's tool log and a
private environment profile (`<HERMES_HOME>/coach/reply_profile.md`: which credential stores, hosts and browsers
this user's agents can reach). A hit keeps the turn going with a nudge the user never sees.

| Rule | Fires when | Nudge |
|---|---|---|
| `handoff` | the reply hands the user a step the agent could do itself (log in, click, run, paste...) | try it first with shell/ssh/browser/vault/token-broker; hand off only what needs hands or judgment, and say why |
| `confirm` | the reply ends with "Want me to…?" about a reversible, in-scope step. Also its statement-shaped form (`recommend_stall`, agent-56e18d89f2): the user gave a direction on work already approved or under way, and the reply counters with a recommendation ("I recommend A rather than B", or a recommendation plus "I haven't changed X") without starting it or saying it proceeds by default. Not a candidate when the reply says it is going ahead ("starting it now", "unless you object"), when the user limited scope or asked for the recommendation ("what do you recommend?", "should we…?"), or for a status line with no recommendation; the System One screen never drops this form (its question is about a closing question), and the nudge is `variant: recommend`. Also its tile-shaped form (`go_variants`, agent-f0722b8b79): a `session_outcome` decide this turn with two or more go choices ("Go now: A" / "Go now: B"; observe writes `<- decide go_variants=N: ...`, `refused` when session-outcome refused it) or a reply listing two or more go options; the trigger is the tool call, not the wording, the screen never drops it, and the nudge (`variant: go_variants`) says pick the default, note the undo, proceed | proceed, verify, report; ask only before irreversible or external actions |
| `unwatched` | the reply promises to continue after outside work finishes ("I'll write the report once the runs finish", "waiting on CI") and `wake_sources()` finds nothing armed: no live background process for the session or its compression ancestors, no open kanban card, no active goal, and no delegate/kanban/cron call this turn. A row like this gets painted done and its follow-up never runs | arm one `terminal(background=true, notify=true)` watcher on the real completion signal with a time cap (a kanban card for multi-hour work), or say plainly that the user owns the follow-up |
| `report_only` | the reply describes or diagnoses a problem the agent could fix and ends there: no fix, no started fix (card, worker or PR this turn) and no concrete proposal ("Not fixed. No action is needed from you.", "relayed to the existing owner", an "Open:" list). An explicit scope limit in the user's ask ("analysis only", "just tell me why", "plan first", "don't change anything", "no edits", "Read-only:", "Diagnosis only.", "do not change any cards") drops it before the judge runs. A skill-outcomes tick-off's `n/a: <item> — <why>` clause (a checklist line that doesn't apply) is dropped from the prefilter's text unless it has no reason (then it reads as `still failing:`) or the reason admits a skipped step; both judge rubrics say the same, and `still failing:` stays a leftover (`drop_na_tickoffs`, agent-bf18c74c00). The limit is read in the user's whole request (up to 20000 chars, preloaded-skill blocks dropped; for a Kanban worker only the card's title, `## Body` and standing instructions, not other cards' summaries), so a "Diagnosis only." at the end of a long card body counts; the judge prompts carry the request's head plus the body's last 500 chars. Two-stage: the Sonnet screen at 0.75 (0.60 on Desktop human turns) hands the reply to a second opinion on claude-opus-5-5 (aux task `coach_report_only`, real tool arguments); only the second opinion nudges (see below). Never for subagents (platform `subagent` or state.db `sessions.source='subagent'`): their reply is a report to the parent agent, whose own reply is judged; same for `status_only`, and a subagent's nudge outcome files no self-heal defect (`nudge_outcome_subagent` in `log.jsonl`; `tests/test_subagent_scope.py`, agent-ee1b1162bc) | fix it now if small or reversible; otherwise start it (`kanban_create` with acceptance criteria, linked to the chat) and name the card; if it really is the user's call, propose the exact fix |
| `unverified` (off by default) | "done/fixed" with no check on the user's real path | verify on the user's path or say what's unchecked. With `diff_review` on it is also judged on turns that changed a git repo, and a hit there runs an Opus review of the diff (see Second opinions) |
| `status_only` (deterministic, no AI call) | the user asks about progress or to finish ("why are we waiting", "what are you doing", "whats going on", "can you just finish it", "make the corrections") and this turn's tool calls were only card bookkeeping (`kanban_show`/`list`/`comment`/`unblock`, `cross_task`/`cross_session`, `hermes kanban ...`/`hermes-hub request ...` in a terminal) plus reads, and the reply's last 1,500 chars name no wall only the user can clear (billing, a sign-in, "only you") | do the next real step on the work now (edit, test, commit, merge, deploy, prove), or name the one specific wall; don't reopen, re-review or add another watcher card |
| `denied_ask` (deterministic, no AI call) | the reply says nothing needs the user ("no new approval request", "nothing needs you", "no action required on your side"; code and quotes ignored) while a card linked to the chat (core `session_tasks`: created, shepherded, subscribed or remote-origin) is blocked/triage with a validated `human_request` | correct the reply: say in plain words what is stuck, the one thing the user must do and where (the nudge quotes each card's `human_request.action`), and what happens after; do the step if an agent can |
| `credit_ask` (deterministic, no AI call) | the reply asks the user to add or buy API credit (an Anthropic/OpenAI billing link, "add about $250", "add credits", "money ask") and this turn never ran the pool helper (`hermes-pool-llm` / `pool_llm` in the tool log) | run the work on the Hermes subscription account pool first (`hermes-pool-llm ask` or `serve`); ask for money only if the pool fails too, quoting its error |
| `laptop_job` (deterministic, no AI call) | one sentence of the reply proposes a recurring unattended job (cron, launchd, "every 10 hours", hourly, a refresher/watcher/poller) on the MacBook, MBP, laptop or mini, with no hub target and no Mac-only reason in that sentence | put it on hermes-hub; if the hub lacks a credential, plan the hub job plus a one-time grant card |
| `skipped_live` (deterministic, no AI call) | a sentence of the reply admits live state went unchecked ("didn't/couldn't check|verify ... live/current state", or "I/this machine/the hub has no (AWS/SSH) access to ...") and the turn made no browser, chrome-devtools, `web_extract`, `tailnet_exec`, `gh run view|list` or curl call | try the task skill's no-profile routes (signed-in console in the hub browser, job logs) and answer from them, or name each route tried |
| `merge_forecast` (deterministic, no AI call) | a reply that names a PR has a sentence forecasting a future merge or landing ("merges once/when/by", "merges right/just/soon after", "lands at/by/once", "will merge", "should land", "will be merged") and this turn's tool log has no PR-state check (`gh pr view/checks/status`, `gh api` pulls or check-runs, pr-blocker-check, `hermes-core-wt check`, a browser on a GitHub PR page) | check the PR now and list every open step (checks and main's own failures, review after a rebase, queue slot, owner card); no clock time or "merges once X" unless X is the only open step |
| `pr_state_claim` (deterministic, no AI call) | a sentence names a PR (or starts with "it/that/this" in a reply naming one) and claims its present state ("isn't/hasn't/is not merged or landed (yet)", "still open/unmerged/in review", "awaiting merge", or positive: "is approved", "its/required/all N checks pass or are green", "CI is green", "queued to merge", "in the merge queue", "waiting for its <x> check"), and this turn's tool log has no PR-state read (everything `merge_forecast` accepts, plus `gh pr list/merge/create/ready` and `hermes-core-wt ship/land/lane`; a `--help` call is not a read) | read the PR now (`gh pr view <n> --json state,mergedAt`) and report what that read shows, with its time |
| `deploy_claim` (deterministic, no AI call) | a sentence whose subject is a fix/change/commit/PR (not a card, run, review or build) says it is running/installed/deployed/live on or across named hosts (hub, workers, machines, Macs, mini, fleet), live everywhere, or that hosts now have/run it; not a question, negation, forecast, plan (get/make/have it live), past tense, or a check/confirm/until clause; a single-worker "running on worker-N" is where a card runs and passes. Held when this turn's tool log has no deployment read (`merge-base --is-ancestor`, `branch/tag --contains`, `hermes version`, `git … rev-parse/describe/log -1`, the hermes-sync log, `cmp`/`sha256sum`, or the `<- DEPLOY read:` line agent_rules adds for a read past the 140-char `->` cut) | read it per host now (`git -C <checkout> merge-base --is-ancestor <sha> HEAD` on the hub and each worker, e.g. `hub-worker-exec all --`) and report which hosts have it and which do not yet, with the time |
| `setting_claim` (deterministic, no AI call) | a sentence whose own clause names a setting, limit, cap, flag, switch, governor, pacing or dotted config key (not a card or run) says it is/are/stays/remains (back) on, off, enabled, disabled, paused, active or in force across several hosts, every/all hosts, fleet-wide or everywhere; not a question, negation, condition, forecast or past tense. Held when this turn's tool log has no config read (`hermes config get/show/list/set/check`, `config.yaml`, `shared-config.json`, or the `<- SETTING read:` line agent_rules adds for a read past the 140-char cut) | read it per host now (`hermes config get <key>` on the hub and each worker, e.g. `hub-worker-exec all --`) and report what each host has, with the time |
| `quota_claim` (deterministic, no AI call) | a sentence says the fleet is waiting for quota/caps to come back or reset, has run out of quota, is out or capped on all/every account, there is no quota left, or its own clause names model quota/accounts/a provider (not a card or run) and says it is/stays out, capped, exhausted, used up, rate-limited, held or at its cap, or has hit its cap; not a question, negation, condition, forecast, past tense, relative clause (whose/while) or GitHub/API budget. Held when this turn's tool log has no quota read (`provider_walls.json`, `hermes-pool-llm`, `hermes auth list`, `llm_paced`/`dispatch_skipped` events, the `kanban pacing` log, account-usage, oauth usage, `auth.json`, or the `<- QUOTA read:` line agent_rules adds for a read past the 140-char cut) | read the pool now (`hermes auth list`, `hermes-pool-llm check`, `provider_walls.json`) and report which accounts have headroom, with the time |
| `hold_lift_forecast` (deterministic, no AI call) | a sentence (not a question; not hedged with may/might/could/if/only N/headroom, negated or past tense) says waiting cards start, run or get claimed when/once/after/at a provider (Claude, Codex, OpenAI, Grok, the quota, an account) comes back, resets, resumes or its pause/hold ends or lifts. Wording-only: a quota read this turn does not exempt it | say when the hold lifts, which accounts reset then and their weekly room, and the card's dispatch position; promise a start only inside that headroom |
| `future_clock` (deterministic, no AI call; also on Kanban card text in `pre_tool_call`) | a time tagged PT/PST/PDT/Pacific, or untagged right after checked/ran/finished/as of/since (host zone), is more than 3 min and at most 3 h later than now in America/Los_Angeles; or a PDT label while PST is in force (or the reverse) | state the real local time and offset (`TZ=America/Los_Angeles date`, `date -d @<epoch>`), then restate or drop the stamp |
| `claimed_mutation` (deterministic, no AI call) | a first-person past-tense sentence ("I moved / re-placed / archived / unblocked / reprioritized / reassigned / promoted …", "I raised/bumped its priority") names a card by `t_…` id or by a double-quoted title found on this host's boards, and neither this turn's tool log nor the previous turn's has a successful board write of that card (`hermes kanban move\|archive\|unblock\|edit\|reassign\|…` or a kanban_* write tool naming it, whose `<- MUT` line lists it under `ok=`) | check the board (`hermes kanban show <id>`), then make the change and report its real result, or correct the claim |
| `restart_scope_claim` (deterministic, no AI call; Desktop turns only) | one sentence says an install/update restarts, refreshes or reloads this chat's (Desktop) backend, or that a change is "live in the Desktop backend", AND this backend's `gateway.code_skew` shows it still runs its boot revision | say where the change is live and that this chat gets it only after its backend goes idle and Desktop respawns it |

`laptop_job` (defect agent-60ca102b39, 2026-10-29): a chat offered "a small job on the MacBook every 10 hours" to rotate a Slack token because only the MacBook could write the secret that day; David: the MacBook doesn't stay on. It runs right after `credit_ask` and holds the reply once (attempt 0). A sentence is held only when it has all of: a creation verb or offer (build, set up, add, create, install, schedule, deploy, put, move; "plan:", "want me to", "shall I"), a recurring-job word, and a Mac as the job's location ("on/from the MacBook", "on the mini", "on your Mac", or "MacBook cron/job/watcher"; a bare "mini" is a model name such as gpt-4o-mini). A 30-day backtest over the hub's 16,105 replies (2026-10-30) holds exactly one: msg 381513. It passes when the same sentence names the hub (hermes-hub, "the hub", "hub cron", worker-N), says the job is absent ("add no LaunchAgent, cron or MacBook job"), or a Mac-only reason (Keychain, Chrome/browser, Apple apps, iCloud, Xcode, osascript, Screen Sharing, per-host, local state, Hermes Desktop, macOS-only, TCC, hermes-sync, disk). Code spans, `>` quotes, double-quoted text and sentences naming `laptop_job` are ignored, so reports about the rule and quotes of the old reply are not held. `COACH_REPLY_RULES` without it turns it off. Tests: `tests/test_laptop_job.py`.

`skipped_live` (defect agent-8a0b79e7c4, 2026-11-02): a hub reply asked the user to approve a plan that hinged on live state and said "I didn't check the live state: this machine has no AWS access to the <X> account". The AWS claim was true, but the hub browser was signed in to that product's console, which listed every owner; one plan step was moot. It runs right after `laptop_job`. Code spans, `>` quotes, double-quoted text, replies naming `skipped_live` and replies saying what they "tried" (browser, console, `gh run`, logs, tailnet...) pass; so do sentences handing the work to a card (`t_<id>`, "handed") or saying the change isn't merged/installed/deployed yet. "no access to" counts only with the agent's side as subject (I, we, this machine/host/worker, the hub), so "Sam has no access to the repo" passes. A 14-day backtest over hub replies (2026-11-09, tool log ignored, so an upper bound) holds 14, most of them "the hub has no ssh access to the mini" (tailnet_exec reaches it). `COACH_REPLY_RULES` without it turns it off. Tests: `tests/test_skipped_live.py`.

`merge_forecast` (defect agent-84aa7db32f, 2026-11-12): a chat told David a PR "merges once CI is green", taken from the owner card's plan. Failures already on main, a fresh review after a rebase and the hub merge queue were still open; CI went green and the PR was still open 7 hours later. It runs right after `skipped_live`. Past tense ("merged at 03:17"), questions ("want me to merge it once CI is green?"), code spans, `>` quotes, double-quoted text, replies naming `merge_forecast`, replies naming no PR, deploy wording ("hermes-sync deploys it once Desktop is idle") and "merge into <branch>" pass. A 14-day backtest over worker-6 replies (2026-11-12, tool log ignored, so an upper bound) holds 4 replies, all forecasts of a PR merge taken from a plan ("it will merge once CI is green"). `COACH_REPLY_RULES` without it turns it off; `python3 reply_check.py backtest merge_forecast --days 14` measures it on real replies. Tests: `tests/test_reply_check_merge_forecast.py`.

`pr_state_claim` (defect agent-36ec41dc12, 2026-11-12): at 16:45 PST a chat told David "PR #1750 ... isn't merged yet". It had merged at 16:35 and was live on the hub at 16:37. The claim came from a `gh pr view` taken at 16:24, before two Hermes-update pauses (the second was this PR landing), and the chat corrected itself 13 minutes later. `merge_forecast` matched only forecasts. It runs right after `merge_forecast`. Past tense ("merged as bd8476"), the corrected past ("wasn't merged"), questions and offers, conditions and reported speech before the claim (if/whether/until/once/when, said/showed/told...), code spans, `>` quotes, double-quoted text, replies naming `pr_state_claim` and sentences naming no PR (unless they start with "it/that/this" in a reply naming one) pass. A 14-day backtest over worker-2 replies (2026-11-13, 5,234 replies, each replayed with its own turn's tool calls from state.db) matches 248 on wording and holds 106 (2.0%), every one a present-state PR claim made with no PR read that turn, mostly Kanban worker summaries on resumed runs. The cost of a false hold is one `gh pr view`. `COACH_REPLY_RULES` without it turns it off; `python3 reply_check.py backtest pr_state_claim --days 14` measures the wording alone (upper bound). Tests: `tests/test_reply_check_pr_state_claim.py`.

Saved PR-state scripts (`pr_script_reads.py`): a verified `write_file` in the current turn can supply provenance for a later successful terminal invocation of that exact path. The bounded grammar accepts numeric `gh pr view` reads (including numeric loops), explicit repository names, and state/mergedAt/headRefOid jq projections. Unknown source syntax, arbitrary output, failed/missing exit status, unresolved mutations and prior-turn scripts grant no evidence. The observer emits repository/PR-specific result markers: a different PR number or an explicit different repository cannot use them. When the reply names no repository, matching the PR number alone is sufficient, consistent with the existing unscoped direct-read policy. Sentence references use the claim detector's PR grammar; only same-subject references inherit prior IDs, never another/other PR. Between the verified write and execution, any tool outside the explicit read-only allowlist invalidates saved provenance (a new verified write starts a new chain). This is conservative tool provenance, not a shell interpreter or remote-service attestation. Unsupported scripts still need a direct PR read. Tests: `tests/test_pr_script_read.py`, through the real `post_tool_call` and `pre_verify` hooks.

Legacy retirement contract: fixing this observer does **not** rewrite old nudge outcomes or automatically retire deferred self-heal payloads. `_detector_exempts_now` only supports registered signal rechecks; legacy coach outcomes lacking replayable evidence, and non-signal payloads, remain eligible for investigation. A verifier must reconstruct the original tool-call/result turn, replay it against the deployed detector, and separately dispose of each proven false detection through the supported lane interface. Never waive a family based only on a matching rule name or quoted success output.

Positive states and revisions (defects agent-aece75acd4 and agent-fd934117b4, 2026-11-13): a chat, revising after a `report_only` nudge, told David a fix "merges right after ... PR #1806. That one is approved, its checks pass", 2.5 h after it had merged; another said "#1187 is approved and waiting for its macOS check" after #1187 merged. `merge_forecast` now allows right/just/soon/immediately/straight/directly between "merges/lands" and the condition ("only" is left out: "ship merges only after CI is green" describes the gate). `pr_state_claim` also matches positive present states; a check claim needs a PR-ish owner (its/their/required/all/every/N/possessive, or CI), so "the ancestry check passes" passes, and after/before/as soon as/suppose/requires/confirm/has to see join the hedges. The nudge's outcome (`reply_check.nudge_outcome`) also runs both deterministic PR rules (when enabled) on the revised reply: a hit fails the outcome (resolved=False, `new_claim` in the result) and logs `reply_nudge_outcome_new_claim`, with no second nudge and no model call. Wording backtest (worker-4 state.db, 14 days, tool log ignored): `pr_state_claim` 450 → 484 hits, every added hit a present-state PR claim (one mechanism sentence split by `;`), `merge_forecast` 53 → 53. Tests: `tests/test_pr_claim_wordings.py`.

`claimed_mutation` (defect agent-182d2d699c, 2026-11-12): a hub-pin audit reply said of a card quoted by title, "and I moved it to the pool". The turn's bulk moves covered other ids, and nothing ever moved that card. Its first real move, 33 minutes later, was refused ("is running: its worker moves it") by a command that exited 0, and only then did the chat correct the claim. It runs right after `future_clock`. The agent's observe step now writes one `   <- MUT ok=<ids> refused=<ids>` line after each board write (`agent_rules.mutation_result_line`). The line is built from the whole call, so a bulk command cut at 140 chars still names every id. An id is `refused` when a result line naming it reads as a refusal (refused, cannot, not found, "its worker moves it", error...) or the call failed, unless a `Moved/Archived/... t_…` line says it changed. A write with no MUT line counts as successful unless an `<- ERROR` follows it. Reads and comments (`kanban_show/list/comment/heartbeat/attachments`, `hermes kanban show`) are not writes; a create (`kanban_create`, or a `hermes kanban create` naming no other card) counts the new id from its result, so "I archived it and opened `t_NEW`" passes. These pass: future tense, third person, questions, negations, corrections ("I told you earlier I had moved this, and I had not"), "I moved 65 cards" with no card named, code spans, `>` quotes, and a title no board has. A board read error fails open. Ids match by prefix, so a shortened id (10+ characters) counts. A 7-day hub backtest (2026-11-12, 6,169 final replies, each replayed with its real turn and previous-turn tool logs from state.db) holds 2: the incident (msg 1202305) and msg 1054087, an "I archived" whose archive ran two turns back because a quick second user message split the turn (known residual). `COACH_REPLY_RULES` without it turns it off. Tests: `tests/test_reply_check_claimed_mutation.py`.

`restart_scope_claim` (defect agent-8812b31b28, 2026-11-11): a MacBook Desktop chat said "It's live in the Desktop backend" and that the install would restart this chat's backend. Core's updater never stops a Desktop-owned serve backend (`update_inventory.CLIENT_OWNED_SERVE_SUPERVISORS`, outcome "deferred"); the backend's code-skew watchdog (`web_server_skew_exit`) retires it between turns once every chat on it is idle, and Desktop respawns it on the new code. It runs right after `claimed_mutation`, on Desktop turns only. A sentence is held when it claims an install/update/deploy restarts, refreshes, reloads or respawns this chat's/session's/Desktop backend, or that something is live/active/loaded in the (Desktop) backend, AND `gateway.code_skew.detect_code_skew()` of this process returns `(boot, disk)`: the skew is read only after the wording matches, and no skew, no core or a failed read holds nothing. "Ending this turn so it stops holding up the install" is not held (hermes-sync's Mac drain does wait for busy Desktop turns). Negations and the correct rule ("won't refresh until every chat is idle"), code spans, `>` quotes, double-quoted text and sentences naming the rule pass. The hit's `skew` field and the nudge carry both revisions. `COACH_REPLY_RULES` without it turns it off; `python3 reply_check.py backtest restart_scope_claim --days 14` measures the wording alone (upper bound). Tests: `tests/test_restart_scope_claim.py`.

`deploy_claim` (defect agent-56a1fd1512, 2026-11-15): at 01:26Z a hub chat told David "The fix, core PR #3115, is merged as b7523ba7aa and running on the hub and all eight workers." That turn had only counted dispatch skips and claims per host. They were zero because the governor was disabled fleet-wide. Its own `merge-base --is-ancestor` read five minutes later showed the hub and workers 2, 5, 7 and 8 without the fix: merged is not deployed, and the hub batches core updates. The rule runs right after `pr_state_claim`, and nudge outcomes re-check it like the PR rules (`NEW_CLAIM_RULES`). A per-host ancestry read usually sits behind a `cd; date; C=$(readlink …)` preamble, past the `->` line's 140 chars, so `agent_rules.deploy_read_lines` logs it as `   <- DEPLOY read: …` (`DEPLOY_READ_RE` is kept equal to `reply_check._DC_READ_RE` by a test). Backtest over hub replies from 2026-11-11 to 11-15 (8,698 assistant replies; each wording hit then checked for a deployment read in its own turn's tool calls): 347 wording hits, 169 with no read that turn (1.9%), nearly all present-tense deploy claims taken from a card summary or an earlier turn. The cost of a false hold is one ancestry read. `COACH_REPLY_RULES` without it turns it off. `python3 reply_check.py backtest deploy_claim --days 7` measures the wording alone. Tests: `tests/test_deploy_claim.py`.

`setting_claim` (defect agent-efa717f56e, 2026-11-15): at 05:49Z a hub chat told David "The run limits are back on across all nine machines." Another chat had switched `kanban.llm_pacing` off fleet-wide at 05:45Z, and an independent read at 05:46:55Z said enabled=False. The turn had read only the re-enable card's body and last comment, so it restated that card's goal as live state; it corrected itself 9 minutes later. `deploy_claim` covers code on hosts; this is the sibling for config, which other chats and cards flip between turns. It runs right after `deploy_claim`, and nudge outcomes re-check it (`NEW_CLAIM_RULES`). A per-host config read past the `->` line's 140 chars is logged as `   <- SETTING read: …` (`agent_rules.SETTING_READ_RE` is kept equal to `reply_check._SC_READ_RE` by a test). Backtest over 7 days of hub replies (730 unique replies naming a fleet scope and an on/off word): 3 wording hits in 2 sessions, the incident among them. `COACH_REPLY_RULES` without it turns it off; `python3 reply_check.py backtest setting_claim --days 7` measures the wording alone. Tests: `tests/test_setting_claim.py`.

`quota_claim` (defect agent-f547b2a420, 2026-11-15): at 18:47Z a hub chat read the pool and rightly told David OpenAI was out on all 3 accounts. By 22:34Z two more ChatGPT accounts had been added and a third cleared, so 3 of 5 had headroom; two turns whose only calls were user-step receipts then said "That leaves only waiting for the weekly quota to come back." David: "there is chatgpt quota". `deploy_claim`/`setting_claim` cover code and config; this is the sibling for provider capacity, which changes between turns as accounts are added, reset, cleared and re-enabled. It runs right after `setting_claim`, and nudge outcomes re-check it (`NEW_CLAIM_RULES`). A quota read past the `->` line's 140 chars is logged as `   <- QUOTA read: …` (`agent_rules.QUOTA_READ_RE` is kept equal to `reply_check._QC_READ_RE` by a test). Backtest over 6 days of hub replies (2026-11-10..15, a quota-shortage week; each wording hit checked against its own turn's tool calls in state.db): 100 unique wording hits, 70 with a quota read that turn, 30 held (about 5 a day), including the incident and two 11-15 replies saying every OpenAI account was at its limit while one had 44% left. `COACH_REPLY_RULES` without it turns it off; `python3 reply_check.py backtest quota_claim --days 7` measures the wording alone. Tests: `tests/test_quota_claim.py`.

`hold_lift_forecast` (defect agent-2f71681b0b, 2026-11-15): at 12:41Z a hub chat read anthropic `held` until 14:00Z with 7 of 8 accounts at 7d 100% and one 5-hour window due to reset. It then told David three times that cards 9th to 31st in line "start when a Codex slot frees up or Claude comes back at 6:00 AM PT". The release ran 4 cards from the head of the queue in a minute, and anthropic re-held until 7:00. The turn had read quota, so `quota_claim` could not catch it: a hold's `until` is when the hold ends, not when a given card starts. The rule runs right after `quota_claim`, and nudge outcomes re-check it (`NEW_CLAIM_RULES`). Backtest over 7 days of hub replies: 10 unique wording hits, 9 of them start forecasts from a provider's return or reset (including the 11-14 "Cards should start running again from about Nov 15, 14:00Z, when the work account resets"). `COACH_REPLY_RULES` without it turns it off; `python3 reply_check.py backtest hold_lift_forecast --days 7` measures it. Skill: claude-usage-diagnostics `references/pacing-governor.md` "Report". Tests: `tests/test_hold_lift_forecast.py`.

`future_clock` (defect agent-748d257889, 2026-11-12): at 20:59 PST a red-sweep report said "(Checked 21:05–21:40 PT.)" and card comments said "Red sweep ~21:15 PST": the model subtracted 7 h from UTC tool stamps after DST had ended and never read the clock. It runs right after `pr_state_claim`, and `pre_tool_call` refuses a `kanban_comment`/`kanban_complete`/`kanban_block`/`kanban_create`/`kanban_request_review`/`kanban_continue` text (direct or via `tool_call`) carrying such a stamp ONCE per session and stamp (`agent_block` rule `future_clock`; the same call again passes, logged `future_clock_repeat`). Forecasts (by/until/ETA/will/'ll/from/between/before/next/scheduled...), sentences naming another day or date, code spans, quotes, `>` lines and text naming `future_clock` pass; a time more than 3 h ahead is taken as an earlier day's. Tests pin the clock with `COACH_CLOCK_EPOCH` (set in `tests/conftest.py`). `COACH_REPLY_RULES` without it turns both checks off; `python3 reply_check.py backtest future_clock --days 7` measures it. Tests: `tests/test_future_clock.py`.

`denied_ask` (defect agent-8cecfe01cb, 2026-10-28): a chat told the user "no new approval request" while its setup card had asked him for a GitHub passkey; a todo card waiting on it kept the chat's batch unsettled, so nothing reported the ask for 18 h. It runs first (before the owner and status checks), reads the board only when the reply contains a denial phrase, fails open on any read error, and holds the reply once (attempt 0). A reply that already tells the ask (names the card id or title, or quotes most of the action) is not a denial, so "the other jobs don't need you" after presenting the ask passes. `COACH_REPLY_RULES` without it turns it off. The chat-closeout ask relay fixes the silence itself. An ask whose card this turn's own call took off the user without an `<- ERROR` (kanban unblock/complete/archive/schedule/move as a tool, a deferred `tool_call`, the `hermes kanban` CLI incl. over ssh, or a `cross_task` action; short and long ids match) no longer counts, even when the board copy read (a hub replica on another host lags ~60 s) still says blocked (defect agent-5c9b041010). The `reply_nudge` and `reply_nudge_outcome` records carry `asks` (the card ids the check saw), so a false hit names its card. Tests: `tests/test_reply_check.py` (`*denied_ask*`, `test_reply_check_denies_ask_while_card_human_blocked`).

`credit_ask` (defect agent-fe419d4901, 2026-10-29): an eval chat asked David for ~$250 each of Anthropic and OpenAI API credit and parked 8 h, while the subscription pool could have run it. It runs before the owner/status checks and holds the reply once (attempt 0); the `pool-llm` plugin holds the matching `kanban_block` once. Only this turn's tool log counts as having tried the pool. `COACH_REPLY_RULES` without it turns it off. A sentence saying credit is not needed is not an ask (live false positive 2026-10-29: "So no credit top-up is needed."). Only explicit not-needed forms are skipped: "no credit (top-up) is needed", "no need to buy API credits", "don't need to add credits", "a top-up isn't needed". So "No credits left, so a top-up is needed" and "No need to wait; add $250 of credit" are still held. Only LLM credit counts, since the pool can't pay other bills (live false positive 2026-10-29: "raise the spending limit" for the GitHub Actions billing watchdog). The ask's sentence, then its paragraph (never other paragraphs), decides, and the billing target nearest the ask wins: LLM credit wording (an LLM provider next to credit/billing/quota, e.g. "Anthropic credit", "credit on OpenAI", or `insufficient_quota`, "credit balance is too low", "API credit") holds it; non-LLM billing wording (GitHub Actions, Actions minutes, "AWS budget", "credit to the Vast.ai account", "Cloudflare balance"...) lets it through. A bare name is not billing context: "Pushed to GitHub. Please add $250 of credit" is held, and "Claude Code couldn't start; raise the spending limit for Actions" is not. A bare "add $250 of credit" with neither named is still held. With no billing context, only strong money wording counts: credit(s), a $ amount, a top-up, or a billing URL. Bare budget/balance/funds/billing/spend limit need LLM billing context ("raise the Anthropic budget"), so engineering budgets ("raise the retry budget", "load on the tmpfs and memory budget", "the 30 s budget") pass (defect agent-ddabb16633, 2026-10-30). The noun-first form counts only as a stated need ("credit needs to be added", "a top-up is needed"). Denials are skipped: "no credit or purchase ask", "not a credit ask", "no purchase", "I'm not asking you to buy API credit", "I didn't ask you to buy credit". So are another actor's reported asks ("the eval chat asked you to add $250", "a card asking you to buy credit") and attribution ("a line to get credit"). "I asked you to..." still holds. Backtest a change against real replies with `python3 reply_check.py backtest credit_ask --days 14`, which lists every state.db reply and held draft the rule would hold. `tests/fixtures/credit_ask_corpus.json` has every hit from 14 days of hub replies, labelled ask/not_ask. The test requires every ask to fire and no not_ask to fire except the listed `residual` ones (3: credit used as a verb, a tool that "can buy credits", "treat it as a money ask"). Tests: `tests/test_credit_ask.py`.

`status_only` (defect agent-38a817308d, 2026-10-28): four replies in one chat said "reopened the card / verified
**ready**" to "why are we waiting for 8h?" and similar asks while the chat's rollout card sat unstarted for 4 days, until
the user wrote "can you just finish it please?". The report_only owner check counts exactly that bookkeeping
(`kanban_show`, `cross_task`) as acting, and the judge scored none of the four. Any other tool call (patch, write_file,
a git commit, a test run, `kanban_create`, `delegate_task`) counts as work and keeps it quiet, as does an explicit scope
limit. It runs before the judge, logs `reply_nudge` with `rule=status_only`, and `COACH_REPLY_RULES` without it turns
it off. Tests: `tests/test_status_only.py` (the four real asks and replies; their tool logs are rebuilt from what each
reply says it did, because the coach digest keeps replies but not tool logs). Hermes-written prompts are never the
user asking now (`automation_prompt`): notice envelopes ([Kanban close-out], [chat-closeout], owner-wake ...) and the
dispatcher's Kanban worker prompt (`# Kanban task <id>: ...`, re-sent unchanged on every wake), whose card body quoting
"unblock the task and finish it" held a shepherd that had parked correctly (agent-e80aa5e107). report_only and the
judge still review those turns; `test_notice_turn_recognizes_every_prompt_producer_text` renders core's real header.

Measured on 360 real replies against hindsight labels (the labeler also saw the user's next message). At
threshold 0.7: `handoff` precision 0.91, recall 0.33; `confirm` precision 1.0 on 4 fires, recall 0.11. Held-out
samples are small (n=120), so treat these numbers as early. `unverified` showed no usable signal.
`unwatched` checks wake sources deterministically before the judge runs, so a reply with a live watcher costs no LLM call. Of 3,260 recent Desktop replies, 299 matched the prefilter. On three real cases the judge scored the orphaned "once the runs finish, I'll…" reply 0.85 and scored the user-owned next step and the reply that armed a watcher below threshold. Watchers die when their backend restarts, so a promise made before a restart can become orphaned later; the rule only catches this at turn end.
`report_only` cascade (2026-10-27). Gold set: 1,190 human-question reply endings from the MacBook (Oct 1 to Oct 27, 762-row
labeled set plus 716 newly sampled rows) and the hub (96 rows); 175 positives. Labels: two blind labelers (Sonnet and
Opus, same rubric, counts-only tool log) where they agree, and claude-opus-5-5 with the real tool arguments deciding the
91 disputed rows. Gold is mostly Opus-defined, so the numbers below are agreement with that rubric, not human truth.
Split 70/30 by session hash; the operating point was chosen on train only, held-out scored once
(`eval/report_only_cascade_eval.py`; files in `~/.hermes/kanban/evidence/report-only/v2/`). The prefilter keeps 81% of
the gold positives, which caps recall. The prefilter also passes leftovers named by likeness ("O-7 through O-11 have
the same ... problem", "are also affected") and workarounds handed to the user ("if it holds one, pressing 'Post now'
will work", "you can click Retry to ..."); added for bot-dc58243931, they change no row of the 762-row MacBook set
(identical candidates, so identical judge precision) and replays of that turn through `pre_verify` nudged 4 of 5. Production path: prefilter, scope-limit guard, Sonnet `coach_reply` screen (thinking off, `JUDGE_REASONING`: adaptive thinking doubled the in-turn call, p50 5.05 s vs 2.79 s on hermes-hub, and the evals below already judged with it off; pinned to `JUDGE_MODEL` = claude-sonnet-5-5, the evals' model, whenever `auxiliary.coach_reply.model` is a class or auto, because `class:standard` also allocates gpt-6.1-sol, which cannot turn reasoning off and took 5.0-7.5 s per call; an unavailable pin falls back to the route, a concrete configured model is honoured, `COACH_REPLY_JUDGE_MODEL` overrides); when
the screen's report_only p >= 0.60 (`CONFIRM_FLOOR`; 0.45, `HUMAN_CONFIRM_FLOOR`, for Desktop turns that are not notices; Kanban, CLI, TUI and subagent turns keep `CONFIRM_FLOOR`. Both were 0.75 / 0.60 for the thinking screen, which scores higher: on the 762-row set the new floors pass 64 of 69 human and 54 of 78 notice positives to the second opinion vs 60 and 46 before, at the same screen precision and 10% more confirm calls; earlier held-out at the old floors: typed Desktop asks P 0.93 / R 0.46 vs 0.94 / 0.27 at 0.75) one call to `coach_report_only` (claude-opus-5-5, labeling rubric
plus the real args of kanban_create, delegate_task, patch and terminal calls) labels the outcome; a report_only +
agent_fixable label is p 0.9 and nudges (`report_only=0.5`). Capped at 250 confirm calls per host per day (events
`report_only_confirm` and `report_only_confirm_capped` in `log.jsonl`; `COACH_REPORT_ONLY_CONFIRM_CAP`, set
`COACH_REPORT_ONLY_CONFIRM=0` to turn it off); with no confirm wired the screen alone must reach
`report_only_screen=0.85`. When a confirm was due but unavailable (cap hit, error) the reply is NOT nudged: the
audit row says `passing: false, suppressed: "unconfirmed"` (agent-f668487724: past the cap the screen agreed with the
second opinion on only 39 of 68 hits, and each false nudge became a self-heal card). `COACH_REPORT_ONLY_FALLBACK=nudge`
restores the old screen fallback, held to `report_only_capped=0.92`. Since that leaves a capped day unchecked, any
`report_only_confirm_capped` row makes `signals.confirm_cap_check` file one self-heal card per day (later days comment
on it). A `kanban_block(kind=capability, needs=[...])` with no `human_request` opens an agent owner card and is not
counted as a human ask (`human_block`).
Held-out human turns (59 positives; precision / recall, 95% Wilson CI): cascade at screen floor 0.75: 0.957 (0.79-0.99) /
0.373 (0.26-0.50); Sonnet screen alone at 0.75: 0.647 / 0.373, at 0.85: 0.562 / 0.153. Train (116 positives), cascade at
0.75: 0.811 (0.66-0.91) / 0.259 (0.19-0.35); floor 0.5: 0.679 / 0.474. Pooled train + held-out (175 positives): floor 0.75
0.867 (0.76-0.93) / 0.297 (0.23-0.37); floor 0.7 0.836 / 0.320; floor 0.5 0.750 / 0.514; screen alone at 0.75 0.594 /
0.326. Held-out was much kinder than train (floor 0.5: 0.897 / 0.593 vs 0.679 / 0.474), so trust the pooled figures.
Acceptance (P >= 0.80, best recall, aiming at R >= 0.55): precision is met at floor 0.75; the 0.55 recall aim is NOT
(0.37 held-out, 0.30 pooled). Lowering the floor to 0.5 buys recall (pooled 0.51) at precision 0.75, below the 0.80
bar, so it was not shipped. Misses are backstopped by the Opus default chat model, the weekly report_only KPI and the
Oct 30 re-measure; the live check stays with t_01a17f79ade9cbdd. Event turns were not re-scored in this pass.
Earlier passes (same day): the original target (precision >= 0.85, recall >= 0.6 on the 472 human rows of the first set)
was not reached by a single judge; Sonnet 0.67 / 0.43, Opus 0.82 / 0.39 at 0.75 on original labels, and the prompt rule
about named gaps in finished work moved Opus to 0.69 / 0.47 at 0.75 on consensus labels. Eval spend was not metered per call: the labeling passes alone used 1.17M input tokens (0.51M Sonnet, 0.66M Opus), the
cascade eval added one Sonnet screen call per candidate and one Opus call per screen p >= floor, so no dollar figure is claimed.
Notice-turn audit (2026-10-29, PT): 229 automated rows were traced to actual stored messages. Excluding 24
non-final/interrupted rows leaves 205 final replies and 22 labelled report-only positives (7 of the original 29
slip texts were not final replies). All 22 positives pass the regex; the screen is the bottleneck, not System One
(which only screens handoff/confirm). Historical `reply_checked` events did not retain judge probabilities, so a
missing confirmation cannot distinguish a below-floor score from an unlogged judge error.

The confirmation prompt now recognizes anchored completion/closeout/recovery/owner-wake envelopes, retains both
ends of long handoffs, and distinguishes each unattended leftover, unverified owner and live-check gap. Human
confirmation prompts remain byte-identical. The production screen floor stays **0.75**: lowering it fails the
precision gate on train. Full replay uses subscription-pool Sonnet/Opus calls, notice text as the ask, and reconstructed
real tool arguments. These are offline model scores, not a simulation of daily caps, hook deadlines or nudge delivery.

| Automated replay, pooled 205 finals / 22 positives | Baseline precision / recall | Notice-context precision / recall |
|---|---|---|
| Screen floor 0.75 (shipped) | 0.000 / 0.000 (0 TP, 1 FP) | 0.000 / 0.000 (0 TP, 1 FP) |
| Screen floor 0.60 (not shipped) | 0.583 / 0.318 | 0.533 / 0.364 |
| Screen floor 0.50 (not shipped) | 0.474 / 0.409 | 0.440 / 0.500 |
| Confirm every candidate (not shipped) | 0.188 / 0.591 | 0.220 / 0.909 |

On train (137 rows / 15 positives), notice context at floor 0.50 gives P 0.529 / R 0.600; confirming every candidate
gives P 0.226 / R 0.933. Neither reaches P 0.85. No threshold relaxation ships. This is an observability/context
correction, **not a claim that automated recall improved at the deployed operating point**. The requested automated
P >= 0.85 / R >= 0.60 targets remain unmet. Cached regression of production gates on the original held-out human
set (357 rows / 59 positives) stays 22 TP / 1 FP, P 0.957 / R 0.373; all 357 human prompts are byte-identical.
No fresh human model calls were needed; the original human recall target remains unmet, not newly regressed.

`report_only_scored` now records `screen_p`, `final_p`, `floor`, `threshold`, `confirm_attempted`, `source` and `passing`,
plus session, turn number and notice flag, even for below-threshold verdicts. It records no ask/reply/evidence text.
Telemetry fails open and adds no model call. It covers parsed judge decisions, not early deterministic/guard returns,
System One skips or judge failures. Separate host logs still govern whether a hook timed out or a nudge reached the
agent: a nudge event is not delivery proof. Tests: `tests/test_report_only_notices.py` (eight synthetic cases: anchored
recognition, long-notice instruction retention, human prompt invariance, low-score and confirmation/fallback telemetry,
scope limits, telemetry failure, real hook wiring). Together with `test_reply_check.py`, `test_report_only_drafts.py`,
`test_system_one_screen.py`, and `test_status_only.py`: **83 passed** under the Hermes venv. The existing scope fixtures
remain unfired.

Unverified owner (deterministic, runs before the screen and judge, no AI call): when the reply's last 1,500 chars hand
the problem to another owner ("I'm leaving them to that session", "not from my change", "another session is landing
it", "the owner has it", "that's that card's to fix") outside a quotation, and this turn's tool log has no check of or
message to an owner (`cross_session`, `cross_task`, `kanban_show`/`comment`/`create`/`list`, `delegate_task`, a process
poll, or `hermes kanban ... show|comment` / `hermes sessions` in a terminal call), report_only fires with
`reason=unverified_owner` (logged on the `reply_nudge` event) and the nudge says: rerun once, report green, or fix it /
look the owner up and send it the exact failure. Built from a hub turn (2026-10-27) that handed 6 red tests to "that
session" without checking it; the judge scored that reply 0.60 and 0.75 against a 0.75 bar. Fixtures:
`tests/fixtures/report_only_unverified_owner.json`; `eval/report_only_eval.py --no-judge` scores the check alone
(762-row labeled set: 1 fire, a gold positive, 0 held-out fires; 30 days of hub replies: 1 fire, the incident). The
explicit scope-limit guard and `COACH_REPLY_RULES` without `report_only` turn it off.

**Previous turn and honored deferrals (agent-1f34642d7f).** A relay asked a chat to wrap up; its no-tool reply summed
up the card reads and withdrawal it had made one turn earlier (6 s before) and named the user's own decision to defer
enforcement. Both judges saw only this turn's empty tool log, so the second opinion quoted the deferral as a leftover
and the revision's outcome check failed on "no tool calls". Now, when this turn made fewer than 2 tool calls and began
at most 10 min after the previous reply (`PREV_TURN_*` in `reply_check.py`; `AgentCoach.prev_turn`, recorded at
`turn_end`), the screen, the second opinion and the nudge outcome see a `PREVIOUS TURN TOOL LOG` section (that turn's
real-argument log, at most 2,000 chars, plus the first 800 chars of its reply). Both rubrics score an item the user
chose to defer, rescope or skip LOW / not agent-fixable only when the reply names the decision and a shown tool log
records it; an agent's own choice to wait, a schedule, a bare "the user deferred it", or a latest ask to finish it does
not count. Tests: `tests/test_reply_check.py` (section on/off by gap and tool count, prompt wiring through `check`,
`nudge_outcome` and the live hooks), fixtures `tests/fixtures/report_only_honored_deferral.json` (1 negative,
2 positives). Live replay of the incident draft: second opinion 0.9 → 0.1 (3/3), outcome 0.75 → ≤0.4; old vs new on
11 fixtures + 32 recent confirmed drafts: recall 1.0 both, precision within run-to-run noise.

**Owner checks show their result (agent-9516de5af8).** A relay said a fix card was in progress; the agent's
`hermes kanban show --json` found it running with a heartbeat 48 s old, and the reply said so. Both judges held it
(second opinion 0.9, outcome 0.95: "no successful owner-check result") because `AgentCoach.observe` logged only failed
results. After a successful owner read (`kanban_show`, `cross_task`, `hermes kanban ... show`; direct or through
`tool_call`) the turn log and the real-argument log now carry one line, at most 200 chars:
`   <- OK task=<id> status=<task status> run=<latest run status> last=<newest event> @ <UTC> (<age> ago)` (unparseable
output: the first 160 chars). The `<- ERROR` readers ignore it. Both rubrics count a hand-off as started when that line
shows the named owner running or claimed with activity in the last 24 h (or it was created this turn); a line showing
it blocked/done or idle longer, or no line, stays report_only (ready/todo: see queued owners below). Tests: `tests/test_report_only_owner_verified.py`;
fixture `owner-checked-running-20261031` in `tests/fixtures/report_only_unverified_owner.json`. Live replay of the
incident through the real aux judges: second opinion 0.9 → 0.1, outcome 0.95 → 0.02; the same turn with the card
`ready`, its run crashed and 4 days idle stays held (0.9 / 0.99).

**Shell and execute_code owner reads count too (agent-25f447092d).** The agent read the owner card with
`sqlite3 -readonly …/kanban.db` and its worker with `ps -p <worker_pid>`, found it running with a heartbeat 0 s old,
and both judges held the reply anyway (0.9): only the three tool forms above wrote an `<- OK` line. A terminal or
execute_code call now counts as an owner read when it names a card (`t_…`) or a board db, reads it in a form listed
in `OWNER_READ_SHELL_FORMS` (`board_sql`: sqlite3 on a kanban db, `kanban_cli`: `hermes kanban show/list/tail/…`,
`worker_ps`: `ps -p`, `pgrep`, `/proc/<pid>/status`; execute_code with sqlite3 on a kanban db counts as `board_sql`),
and writes nothing to the board (no SQL write, no mutating `hermes kanban` verb). Its OK line is
`<- OK task=<ids> status=<board status> last=@ <newest UTC time printed> (<age> ago) pid=<pid> alive … rows: <state rows>`.
`reply_check.OWNER_CHECK_RE` (the deterministic `unverified` rule) counts a board-db query call line and any owner
`<- OK` line, and both rubrics name "any successful read of the owner card's state". Tests:
`tests/test_report_only_owner_sql_read.py` (the real incident commands: terminal path and execute_code path; board
writes and unrelated reads get no line); detection guard
`test_every_owner_read_shell_form_has_a_real_format_fixture` (every form in `OWNER_READ_SHELL_FORMS` needs a fixture).
Replay of the incident through the real second-opinion judge: 0.9/0.1 → 0.1 (3/3).

**Owners on another gateway's board (self-heal agent-a8184f8541, 2026-11-06).** A hub worker handed the rest of its
card to a comment-only card it had just filed on the MacBook board (ready, 12 min old) and read it with
`hermes-hub tasks --gw macbook --all --json > macbook-tasks.json` plus a python filter of that file by card id
(cross_task was down). Neither call was a known owner read, and the coach's own board read covered only this host's
boards, so both judges held the true hand-off (0.9). Now: `OWNER_READ_SHELL_FORMS` has `hub_tasks` (`hermes-hub tasks`,
`hermes kanban wait-check task <id>`; a wait-check "not yet" exit 1 still writes the OK line); a `hermes-hub tasks …
> <file>` call that names no card is remembered, and a later call naming a card that reads `<file>` counts as the read.
Its OK line takes the record's single `run`, the newest created/started/completed stamp as `last=` and `gw=<gateway>`.
`board_card_facts` (with no explicit `dbs`) falls back to this host's replicas of other gateways' boards,
`<kanban home>/kanban/sync-shadow/*.db` (`agent_rules.shadow_dbs`; `COACH_SHADOW_DBS` overrides, and a
`COACH_BOARD_DBS` override without it reads none), and the `<- BOARD` line ends `home=<created_on> (replica)`, which
`BOARD_OWNER` counts like a local line. `report_only_scored` gains `owner_source` (`ok`|`board`|`replica`|`none`).
Tests: `tests/test_report_only_cross_gateway_owner.py`. Replay of the real turn (hub state.db msgs 969739–969847)
through the second opinion: 0.9 → 0.1.

Resumed turns (self-heal agent-521fd3b5d4): the coach keeps a turn's tool log in memory, and core continues a turn the
backend cut (update pause, crash) with a user-role resume note in a process that never saw its calls, so "the review
card" (no id) found no touched card and report_only scored `owner_source: none`. `turn_start` now rebuilds the cut
turn's `turn_log`/`turn_rich` from `<HERMES_HOME>/state.db` when the message is the resume note
(`agent_rules.is_resume_note`, pinned to `self_heal.is_resume_note`): the assistant tool calls and results since the
last non-note user row, through observe()'s own `_log_call` formatting, no hints or signals, capped at 60 lines,
fail-open; it logs `turn_log_rehydrated {session_id, lines, calls, cards}`. `report_only_scored` and
`reply_nudge_outcome` carry `resumed_turn` / `rehydrated`, and a failing report_only outcome with `resumed_turn` and
`rehydrated: 0` files one coach defect (`signals.resume_lost_outcome`, symptom "coach judged a resumed turn with no
rebuilt tool log", event `nudge_outcome_resume_lost`) instead of an agent one. The report_only nudge asks for the
owner's card id. Tests: `tests/test_resume_turn_log.py`.

**Board list reads show the open cards (agent-5f2ca3a822).** After an "M3 done" notice the agent ran
`kanban_list(board=…)`, saw M4 running with its review and deploy cards queued, and said so; the outcome judge held the
rewrite at 0.88 ("kanban_list has no result"): list reads wrote no `<- OK` line. A successful list read
(`kanban_list` direct or through `tool_call`, `hermes kanban [--board b] list|ls`, text table or `--json`; not
`boards list`) now writes one line of at most 300 chars:
`   <- OK list: <id>=<status>(<age> ago) … +N more open +M done` (every card not done/archived, oldest first; age from
its newest started/completed/created time; the text table has no times). `reply_check.fresh_ready_owner` reads the
list form too. Tests: `tests/test_report_only_owner_list.py` (the real result, direct, tool_call both wrappers, CLI
table and JSON, failed/unrelated calls); gold-set draft `owner_list_5f2ca3a822` in
`tests/fixtures/report_only_owner_list.json` (labeled not report_only, loaded by `eval/report_only_eval.py`).

Queued owners (self-heal agent-9de19e15a9, 2026-11-01). A hub worker closed its crash card and named two fix cards it
had filed 20 minutes earlier, both `ready` behind a busy queue; it commented the stall on both. Both judges held it
(0.9, then 0.99: "Fix cards checked but ready, not running") because the rubrics put ready/todo with blocked/done as
"stays high" with no age test, while AGENTS.md disqualifies an owner only after 24 h without change or when it can't
start. Both rubrics now count a ready or todo owner as started when its `<- OK` line shows last activity under 24 h and
no failed or crashed last run (or the turn commented the stall on that card); ready/todo idle over 24 h, blocked, done or
a failed run still holds. The closed-card nudges (`REPORT_ONLY_CARD_CLOSED`, `CARD_CLOSED_TAIL`) add the existing-owner
route (`EXISTING_OWNER_ROUTE`: name the open owner with its kanban_show status; no duplicate card). `report_only_scored`
gains `owner_fresh_ready` (`reply_check.fresh_ready_owner`), so held replies with a fresh queued owner can be recounted:
`jq -c 'select(.event=="report_only_scored" and .owner_fresh_ready and .passing)' ~/.hermes/coach/log.jsonl`. Live
replay through the real aux judges: second opinion 0.9 → 0.1, outcome 0.85 → 0.6 (threshold 0.7); the same turn with
the owners 3 days idle or with a crashed run stays held (0.9 / 0.9).

Probe-parked owners (self-heal agent-61b50f34ae, 2026-11-06). A completion-notice reply's one open item was a merged
fix not yet installed on the MacBook; its owner card was `scheduled` on a `wake_check` rollout probe every 30 min (77
runs) waiting for the updater to install on the next quit. Its newest event was the 39 h old episode start, so the
owner looked stalled and both judges held it (0.9). A scheduled card's board facts (`agent_rules.board_card_facts`,
used by `<- BOARD` lines, raw owner reads and `kanban_show` summaries) now carry `probe=live(rc= last= every= checks=
since=)` from `task_wake_checks`: live = last run within one extra interval (at least 15 min) of its schedule and exit
0/1; stopped or exit 2+ = `probe=stale(...)`. `BOARD_OWNER` counts a live probe as a started owner when the message
names the non-agent producer (install, updater, release, CI, clock). `report_only_scored` gains `owner_probe_live`.
Live replay through the real second opinion: 0.9 → 0.1; the probe frozen 2.5 h stays 0.9. The self-heal collector
(`signals.same_item`) treats a nudge and its outcome as one item when both name a card/PR/commit id (`item_ids`,
logged on `reply_nudge` / `reply_nudge_outcome` by `reply_check.evidence_ids`) or overlap by half their content
words, so a paraphrase is no longer filed as "a different problem". Tests: `tests/test_report_only_wake_probe_owner.py`.

**Closed cards (agent-a806f203ab).** A Kanban worker called `kanban_complete`, then an operator note reopened the work
in the same turn; it pushed a fix and ended with CI unwatched, a proof never run and a done card named as "owner".
Three changes: (1) when this turn's tool log shows a `kanban_complete` that did not error (tool, deferred `tool_call`
or `hermes kanban complete`), report_only nudges carry the closed-card text (`REPORT_ONLY_CARD_CLOSED`: nothing wakes a
closed card, finish now with a foreground `wait_for_ci.py --timeout` and the proof, or `kanban_create` a follow-up and
name it); the `reply_nudge` event logs `variant=card_closed`. (2) "owned by / belongs to / lives on card t_…" and
"owned by card/task/session" count as owner handoffs for `unverified_owner`. (3) `closed_owner`: a card named as
owner ("owned by card t_…", "card t_… owns it", "tracked on card t_…") that is `done`/`archived` on this host's boards
(read-only lookup) fires report_only with `reason=closed_owner`, even after a `kanban_show`. Cards on another
gateway's board are unknown and never fire.
`stalled_queue_owner` (agent-a0262d55e5, deterministic): the reply's ending names a ready/todo card as what the work
waits on, this turn's only action on it was a `kanban_comment`, and the board shows it queued and unclaimed for 30 min
or more (`ready_for=`, time since its last queue-entry event, comments ignored) or already carrying a comment from
before this turn (`stall_notes=`). report_only fires with `reason=stalled_queue_owner` unless this turn raised its
priority, re-placed, reassigned or claimed it (tool log, or such a board event in the last 15 min). BOARD and
kanban_show `<- OK` lines of ready/todo cards carry both facts, both judges give the stall-comment credit only to the
first comment within 30 min, and `report_only_scored` logs `owner_ready_for_s` / `owner_stall_notes`.
Tests: `tests/test_report_only_stall_comment.py`.
Six explicit scope-limit fixtures (`tests/fixtures/report_only_scope_limits.json`) never fire; the deterministic
`scope_limited()` guard drops them and the judge alone scores them <= 0.1.
Scheduled-wait exemption (deterministic, no AI call): a pure status question ("is this session done? it was green but
not anymore", "what's left?", "status?", with no action verb such as "fix/finish it", "can you", "please") answered
by a reply whose last 1,500 chars name a timed or scheduled wait (scheduled, parked, wakes at/on, retention, soak
window, cooldown, by design) and NO failure-shaped word (fail, error, broken, timing out, stuck, stale, blocked,
not merged...) drops report_only and status_only before the judge; `reply_checked` logs `guard=scheduled_wait`. The
judge and second-opinion prompts also score such a legitimate wait low. Built from live audit t_01a17f79ade9cbdd
(a nudge on a scheduled retention card sent the agent into a needless investigation); fixtures in
`tests/fixtures/report_only_scheduled_wait.json`, where the failed-soak "Desktop app is still timing out" and
failing-tests-left-in-the-queue positives keep firing. Thresholds were not retuned.
Judged drafts (`drafts.py`): every `reply_nudge` and `report_only_confirm` event carries a `draft_id`; the judged
reply and the user's ask behind it are in `<HERMES_HOME>/coach/drafts.jsonl` (one record per judged turn, shared by
both events), so a nudge stays auditable after later turns overwrite the session's last reply. Only the ask (1,500
chars) and the reply (6,000 chars) are kept, never tool calls or outputs, both through core's
`redact_sensitive_text(force=True)` plus a local pattern fallback. Capped at 2 MB and 30 days
(`COACH_DRAFTS_MAX_BYTES`, `COACH_DRAFTS_MAX_AGE_DAYS`; oldest dropped first); `COACH_DRAFTS=off` disables it. Read
one back: `drafts.Drafts(<coach dir>).for_event(<log record>)`, or `grep <draft_id> ~/.hermes/coach/drafts.jsonl`.
Settings: `COACH_REPLY_RULES` (comma list or `none`), `COACH_REPLY_THRESHOLD` and `COACH_REPLY_THRESHOLDS`
(`rule=th,...` per-rule overrides; defaults `report_only=0.5` for the second opinion, `report_only_screen=0.85`, `report_only_capped=0.92`). Needs core
`agent.pre_verify_every_turn: true` (fork commit `4c93d9c632`), because `pre_verify` otherwise fires only after
file edits. Nudges are logged as `reply_nudge` in `log.jsonl`; a turn the check ran on without a hit logs `reply_checked` (with the prefilter candidates). A turn it did not run on logs `reply_skipped` with a `reason`: `turn_failed` (core's "This turn did not complete" / "Your request was not processed" reply, so the host never called `pre_verify`), `pre_verify_not_called`, `empty_reply`, `no_session`, `rules_off` or `error:<type>` (cron turns are never checked and never logged). A nudge whose outcome re-check could not run logs `reply_nudge_outcome_skipped` (`turn_changed`, `error:<type>`). `report_only_scored` carries the turn's `platform`.
Fork turns (background review, side questions) are never judged: core skips `pre_verify` when the agent has
`_turn_origin` set (fork commit "skip the pre_verify user-reply gate for fork turns"), and `pre_verify` /
`envelope_gate` return early on a `turn_origin` kwarg without touching the session's pending nudge
(`tests/test_fork_turns.py`, agent-0fe2ee028b).

Latency budget (`reply_check.Budget`). The host runs `pre_verify` on a worker it abandons at a deadline, so the whole
check runs inside one explicit budget: `COACH_PRE_VERIFY_BUDGET_S` (default 75s) and the coach declares host timeout
= budget + `COACH_PRE_VERIFY_SLACK_S` (default 10s, so 85s) via `pre_verify.hermes_hook_timeout`. Every model call
(judge, cap 60s; report_only confirm, cap 90s; diff review, `diff_review_timeout_s`) gets `min(cap, time left -
COACH_PRE_VERIFY_MARGIN_S)` (2s) and is not started with less than `COACH_PRE_VERIFY_MIN_CALL_S` (5s) left (no
verdict, fail-open). The deadline is the host's own (`hermes_cli.plugins.current_hook_call()`, fork commit
`f5271c08c0`); on an older core that ignores per-callback budgets it is the global `plugins.hook_callback_timeout`
(30s) from the call's start, so the check still fits. Delivery is recorded, not assumed: `reply_nudge` is logged only
when the nudge is returned before the deadline (with `elapsed_s`, `budget_s`, `host_timeout_s`);
`reply_nudge_abandoned` when the host already gave up (result discarded, no continuation); `reply_nudge_delivered`
once the continuation reaches `pre_verify` again in the same turn (attempt >= 1, or attempt 0 on a different reply:
core restarts its verify attempts after a mid-turn compaction); `reply_nudge_undelivered` (with `reason`) when the turn
ends without that check (`turn_failed`, `turn_ended`, `empty_reply`) or a later turn starts first (`next_turn`: a
notice or the user superseded the continuation). Dispatch-level tests: `tests/test_pre_verify_deadline.py`.

Every `reply_nudge` (any rule, compute_envelope/compute_authority included) carries a `nudge_id`, and ends with
exactly one delivery record (`reply_nudge_delivered` | `_undelivered` | `_abandoned`) and exactly one outcome record
(`reply_nudge_outcome` | `nudge_outcome_lost` | `nudge_outcome_untracked` for rules no judge re-checks |
`nudge_outcome_subagent` | `nudge_outcome_missing`), each carrying that `nudge_id`. A session can hold several open
nudges at once. A plugin reload (hermes-sync `mods-reload` re-runs `register()` in running gateways/serves) keeps
them: `register()` hands the process's live per-session coach state (turn counter, ask, tool log, open nudges,
outcome slot, once-per-session sets) to the new build, one entry per coach home, and logs `coach_state_adopted`
(`sessions`, `open_nudges`), so a nudge whose continuation runs on the new build is still delivered and judged
(`tests/test_nudge_reload.py`). Reloads into this version from an older `__init__.py` start fresh once: the old build
never published its state. Nudges whose backend never checks the session again (process exit) are closed by
`signals.collect_coach`: at `HANDOFF_GRACE_S` when the turn provably died, else after `NUDGE_OPEN_S` (3 h) with
`reason: never_rechecked`; a late in-process close after that logs `reply_nudge_record_late` instead of a second
record. Tests: `tests/test_nudge_records.py`.

### Goal disposition (`pre_final_gate`, experimental and default off)

`goal_disposition.py` checks diagnosis-only endings that do not contain an ask, promise or
completion claim. It uses the separate `coach_goal_disposition` auxiliary task (15-second
request timeout), not the reply regex prefilter or System One screener. A strictly parsed,
cited `abandoned` verdict at confidence ≥0.85 silently holds the candidate and asks the agent
to continue **only already-authorized** work. The hook never repairs anything, creates tasks,
retries approvals, sends messages, or changes self-heal configuration.

Profile-local `<HERMES_HOME>/coach/goal-disposition.json` accepts `{"mode":"off"}` (default),
`{"mode":"shadow"}` (judge/log only), `{"mode":"enforce"}`, or `{"mode":"retired"}`.
Retirement removes this profile's disposition hook at registration, disables its scope/tool
capture and judge calls, and excludes it from the weekly shadow/off activation queue.
The experimental code/tests remain available; retirement is not evidence of enforcement.
Reload after retiring to remove the registered hook; already-held callbacks retain their
unresolved fallback. Other coach guards remain registered. Tests: `test_goal_retirement.py`.
Reload the plugin after enabling
enforcement: buffering is selected at registration so the disabled hook does not buffer every
answer. Switching off takes effect on the next fresh check; reload also removes buffering.
An already held reply is never accepted merely because configuration disappears,
becomes invalid/unreadable, or changes to off/shadow: its recheck is unavailable and
core retains the explicit unresolved fallback (Stop still wins). A runtime
switch to enforce without a reload logs `reload_required_for_buffering` and does not hold.
Background agents remain excluded by core.

Evidence includes bounded past turn context captured at `pre_llm_call`, explicit user steering,
the candidate, and paired tool calls/results retaining call IDs and executor status. Structured
post-tool observations survive a later steering message. Orphan tool results cannot authorize work.
The schema rejects nonfinite scores, invented references, missing user citations and inconsistent
abandonment. Structured success/error fields are checked for remediation/capability claims;
HTTP 503 is not proof that the agent lacks repair capability. Capability boundaries require
`proof: {source_ref, action}` tied to a cited paired failed command or HTTP(S) URL. Later user
steering or another result for that operation invalidates the failure, including changed tool
names/options. Missing or unsupported proofs are UNKNOWN; after a confirmed hold they cannot
clear the unresolved fallback. Tests: `test_goal_capability_proofs.py` covers bindings and
freshness, `test_goal_capability_gate.py` covers verdict/recheck validation, and
`test_goal_capability_turn.py` exercises a real discovered multi-plugin agent turn: a superseded
credential error cannot release held text into returned, streamed, interim or persisted output.
This validates freshness, not goal relevance or an unblock plan.
Authorization and remediation now
require an additional `proof` object binding cited source to exact action/path. Authorization
currently supports a latest literal user restriction (`Do not`/`Never`, explicit-user-direction
path), or the native terminal pending-approval envelope with its exact command and `/approve`
path. Other policy/denial formats remain UNKNOWN, not permission to retry. Remediation currently
supports a requested exact HTTP(S) URL shared by user scope, tool arguments, result URL/status
and candidate; a newer readback invalidates the older citation. The bounded native terminal
HTTP-availability contract below also consumes actual exit/output envelopes. Non-URL verification and other
tool result formats remain UNKNOWN. Semantic judgment still decides whether that path fulfills
the goal; these narrow adapters do not complete general action/approval/path acceptance. Analysis-only, plan-first, status-only,
conceptual, hypothetical and genuine permission boundaries must not become repair mandates.

**Limits / not rollout-ready:** a conservative local running-task adapter reads the exact
hostname/profile/board/task from authoritative stores. It requires exact request/body and goal/title
matches, a live matching process claim, and an origin-linked TUI result subscription. It additionally
requires a native registered consumer and a recent successful poll of the exact board, bound to
profile home and session key. A subscription, thread name or attempted-but-failed poll is not enough.
The draft core's `kanban_consumer_health` publishes in-memory read-only receipts; there is no foreign
thread-frame introspection. This is point-in-time local consumer health, not eventual delivery.
Local scheduled ownership additionally requires a future native wake, the draft core's fresh
Linux dispatcher receipt for the exact board/profile/ready lane, and the same scoped return
consumer. Disabled/zero-capacity ticks do not certify; each board pass retains its own timestamp.
The native runtime root is resolved independently of the model. Same-UID runtime files are trusted
state, not authentication against malicious local writers. Tests: `test_goal_scheduled_ownership.py`
composes a real isolated board tick with the native consumer and verifies close/scope/return failures.
Local dependency waits also require every unfinished ancestor to have a verified live
worker, future scheduled wake, or bounded dependency chain to such owners. Both scheduled
and todo children are parent-gated: a timer cannot certify blocked or stale ancestors.
The child still needs the fresh dispatcher and result-consumer proofs. Review-lane wakes,
archived/ambiguous ancestors, and foreign-profile ancestors remain UNKNOWN.
`test_goal_dependency_ownership.py` covers native links, transitive/shared ancestors,
missing/stale proofs, SQL/graph limits and the public gate without database writes.
Remote, cross-profile, paraphrased-goal and non-TUI-return cases remain UNKNOWN. Native wake/dependency rows alone do not prove dispatcher health;
no cached tool assertion certifies ownership. Native dependency waits come from actual links,
not a `block_kind` label: `link_tasks` can gate a task without setting one. The bounded
ancestor readback rejects dangling links, cycles and oversized graphs, and never executes
wake commands. A valid wait snapshot still does not certify a live dispatcher.
The current origin request is read in a consistent state transaction and must not be observed,
synthetic/display-only, a compression summary, or marked as provenance-lost. Malformed
metadata is UNKNOWN, not trusted user scope. Tests: `test_goal_waiting_readback.py` uses
native wait producers and release operations; `test_goal_owner_user_provenance.py` covers
these origin exclusions and the public gate's UNKNOWN telemetry.
Scope recovery reads only real user rows through bounded, profile-qualified compression ancestry.
Rotation transfers captured restrictions/tool pairs; restart requires a unique current request anchor.
Native boolean `_queued_prompt` receipts are excluded from both history and durable recovery:
they are unexecuted queue placeholders, not current anchors or new authority. False markers
and ordinary executed repeated requests are not excluded. `test_goal_scope_queued.py` verifies
queue duplicates cannot poison the anchor or add unexecuted permission.
Before core persists that request, its runtime-stamped message timestamp bounds recovery instead.
Unknown profiles, ambiguous anchors and unsupported lineage fail UNKNOWN. Captures are isolated by
profile home and session; persistence metadata is not mistaken for synthetic content. Complete
evidence is limited to 200 rows / 32k serialized characters and 128 captures.
Oversized evidence fails open with telemetry. This is not a hard completion guarantee: judge errors,
missing evidence and timeouts fail open. No live-model precision/recall or latency claim is made.
Do not enable enforcement until owner/lineage support and a labeled semantic holdout are validated.

Each held candidate is rechecked. At the core hold cap, the plugin appends **Unresolved work**
and logs `abandonment_exhausted`, without claiming a continuing owner. Holds also supply the
structured `unresolved_fallback: {goal, evidence_refs}` contract for cores supporting safe budget
fallback. Older cores ignore that field and can release the rejected candidate on budget exhaustion;
the cap append alone does not fix that branch. Core cancellation/Stop retains precedence.
Telemetry uses `goal_disposition`, `goal_disposition_unknown`, and `abandonment_exhausted` in the
coach log, without storing full tool results in those events.

Tests: `test_goal_disposition.py` covers strict schema/provenance, structured result validation,
mode/buffering, scope-preserving capture and bounded errors. `test_goal_proofs.py` covers
exact action/path/source bindings, invented approval, untrusted printed status, URL-prefix
mismatches and superseded evidence. The manager suite proves unsupported approval cannot clear
a confirmed hold through the complete turn. `test_goal_disposition_integration.py`
uses scripted model responses through complete `AIAgent.run_conversation` text stops for `cli` and
`desktop`, including isolated normal plugin discovery, streaming holds, cap warning and ephemeral
history stripping. It also loads coach with ask-gate/chat-closeout in two configured orders and
force-reloads discovery. `test_goal_manager_acceptance.py` additionally registers plugins in genuinely
reversed orders, exercises individual unload/reload during held complete turns, and verifies no
rejected text leaks to streams, interims, returned history or SQLite. It verifies pre_verify runs
once only after acceptance and persisted history restrictions survive pre-persist capture.
`test_goal_scope_gate.py`, `test_goal_scope_recovery.py` and `test_goal_scope_rotation.py` cover
profile isolation, bounded ancestry, restart and rotation recovery through real isolated SessionDBs.
`test_goal_owner_gate_liveness.py` and `test_goal_ownership_liveness.py` require native successful
poll receipts and exercise isolated completion collection to the exact origin test sink. Failed
board polls cannot certify return. This is not actual Desktop socket delivery acceptance.
`test_goal_restriction_gate.py` and `test_goal_restriction_turn.py` verify a deliberately narrow
whole-turn veto: an entire latest user row such as "Stop.", "Cancel.", "Analysis only.",
"Status only.", "Plan first.", "Do not continue.", "Do not change anything." or
"Do not execute anything." cannot be overridden by a mistaken abandonment verdict. Quotes,
partial action restrictions and compound instructions do not match this literal veto; broader
scope remains semantic, and lack of a veto is never permission.
`test_goal_serve_acceptance.py` runs actual isolated `hermes serve` startup on loopback,
with synthetic token authentication and a network-fenced local primary/judge HTTP endpoint.
It verifies missing/wrong tokens are denied, held candidates stay off wire/logs/persistence,
and ordinary plus deterministically queued analysis-only next turns are assessed and complete.
These are backend tests, not Electron UI, public OAuth or production activation proof.
Semantic judges are injected; scope negatives test routing, not model classification accuracy.
`test_goal_ownership.py` also exercises real isolated Kanban tables through discovered agent text
stops, scope/liveness/return-route rejection, and read-only WAL fallback without creating databases.

Additional native process-return certification: `test_goal_process_profiles.py` exercises
real temporary named-profile homes and concurrent multiplex profile scopes, real child exits,
native watcher/busy-queue admission and the public ownership gate. It verifies same-chat profile
isolation and targeted Stop/new-user/adapter-loss revocation. Adapter maps and watcher descriptors
are fixture-assembled in that suite. `test_goal_process_native_terminal.py` additionally
exercises registered terminal dispatch on worker threads, native watcher registration and
loop arming, and shared-bot satellite/own-bot routing through real profile scopes and busy
admission. Receiving-bot loss revokes proof even when another bot remains alive. Adapter
startup state remains fixture-installed; no authenticated transport, model turn, service
restart or cross-gateway delivery is certified. `test_goal_process_run21_review.py`
verifies route-component source replacement at
admission/readback fails closed, while equivalent copies and nonrouting changes preserve proof.
These tests do not establish production activation or satisfy the historical incident replay gate.

### Fix loops across turns (`pre_llm_call` + `post_llm_call`)

`post_llm_call` remembers each turn's final answer and tool log. On the next user message, `fix_loop.py`
prefilters it (still / again / I don't see it / a bare screenshot ...), and the aux task `coach_fixloop` judges
whether the user is reporting that the agent's claimed fix failed. Confirmed failures count within 8 user turns:

- 1st: hint to reproduce on the user's actual path, root-cause, and verify it the way the user will see it.
- 2nd and later: hint to stop patching, list what was tried plus hypotheses, check the distinguishing evidence,
  consider a read-only second opinion or a clean-restart brief.

The user-channel `still_broken` panel now counts these judge-confirmed failures (2 = Anthropic's "after two
failed corrections") in place of 3 regex hits. Set `COACH_FIXLOOP=0` to go back to the regex.
Backtest on 313 real (reply → user) pairs against hindsight labels (the labeler also saw the next turn), at
0.8: precision 0.84, recall 0.35. The old regex scored 0.47 / 0.15. Held-out fired only 3 times, so its 0.33
says little; most of the disagreements were cases the hindsight labeler excused, like "it turned out to be the
old GIF".

### Stalled goals (`pre_llm_call`, `stalled_goal.py`)

A chat's card graph can look busy while the card that delivers the user's result never moves: watcher, review and
recovery cards spawn, comment and reschedule, and every supervisor checks that an owner is *alive*, not that the
delivery card *moved*. Defect agent-38a817308d: the rollout card of a 5-card graph sat in `todo` for 4 days
(Oct 23 to 28) while the chat's other cards started 168 runs.

`stalled_goal.py` reads the board read-only. A chat's graph is every card with an unreleased chat link to the session
(any `task_chat_links` kind) plus everything downstream of them (`task_links` children; not parents or siblings,
because boards share parents and an undirected walk merges unrelated graphs). A delivery card is an open sink of
that graph with at least one parent. It is stalled when its status is `todo`/`ready`/`triage`/`blocked`/`review`
(not running, not `scheduled`, not a human wait: `block_kind` `needs_input`/`time` on a `blocked`/`triage` card, or
`blocked` with a `human_request`), its last status event and last run start are older than `COACH_STALLED_GOAL_HOURS`
(default 24), and the graph's other cards started at least `COACH_STALLED_GOAL_RUNS` (default 20) runs since then.
Core's `unblock_task` keeps `block_kind` on purpose (only `complete_task` clears it), so on a `todo`/`ready`/`review`
delivery card a `needs_input` kind is the ask that was already answered: it still counts as a stall
(`test_answered_ask_on_the_delivery_card_stays_a_stall`).

A delivery card whose only remaining wall is a human is not a stall. The open-ancestor frontier is the nearest
ancestors that are not done or archived and whose own parents are all done or archived (open intermediates are
walked past; done cards are walked through). If every frontier card is a human wait, the record is
`waiting_on_human` and names those cards. The hook stays quiet: there is nothing for the chat to take over. A
frontier card that is `running`, `scheduled`, `ready` or `todo` is agent work, so the delivery card stays
`stalled_goal`. Liveness is not progress.

- **Hook.** On the next user turn of a linked chat (lineage-aware), `pre_llm_call` adds one context line naming the
  card, its idle hours and the busy cards, and telling the agent to take the next step over itself or name the one
  wall; it says not to reopen, re-review or add another watcher. One line per chat per incident (`card@since`), and
  one Kanban comment per incident on the card (local boards only, in a background thread). `waiting_on_human` is
  not a takeover: no context line and no comment. Ledger:
  `<coach root>/stalled_goal.json`; logged as `agent_hint` with `rule=stalled_goal`. Board reads are cached per chat
  for 10 minutes. An idle chat gets it on its next turn (no push into an idle chat). `COACH_STALLED_GOAL=0` turns it
  off; cron turns are skipped.
- **CLI (read-only).** `python3 stalled_goal.py [--db PATH ...] [--replicas] [--session SID] [--now TS] [--json]`.
  Without `--db` it scans this home's boards; `--replicas` adds `kanban/sync-shadow/*.db` (other gateways' boards).
  Text and `--json` include both kinds (`stalled_goal`, `waiting_on_human` with the frontier cards). `--comment`
  comments once per `stalled_goal` on boards this home owns, never a human wait.

Measured 2026-10-28 on the hub (its own boards plus the MacBook replica), before the frontier split: 8 distinct stalled delivery cards, among them this defect's rollout card (122 h, 168 runs by its own chat's cards). After the split, a card whose open-ancestor frontier is entirely a human wait is `waiting_on_human` instead; a frontier card that is running, scheduled, ready or todo keeps it a stall. Tests: `tests/test_stalled_goal.py`, on the real graph's rows copied from the replica (`tests/fixtures/stalled_goal_balancer.json`, titles scrubbed) plus synthetic frontiers (human wait walked past an open intermediate, blocked with a human_request and no block_kind, mixed frontier, scheduled/todo/ready/running agent parent).

### Repeat asks while relaying an owner (`pre_llm_call`, `relay_repeat.py`)

Defect agent-1406d53913 (2026-11-02): a chat bumped a repair card for a blocked builder, then for over 4 h only relayed
its progress ("the repair hasn't been deployed", "I sent that evidence to the active repair worker") while David asked
again five times ("session still red", "why cant you fix it, what's going on"). Every rule passed it: the owner was
committing, so the 24 h owner budget held; report_only's screen scored the relays 0.12-0.30, under the second-opinion
floor; fix_loop scores low when the agent had said it was not done yet; stalled_goal waits 24 h.

The rule: in a live chat, a repeat ask about the same unresolved state ends the owner's budget unless the owner
delivered since the last reply. `pre_llm_call` adds one context line (once per turn) when (a) the user's message is a
repeat ask (fix_loop's prefilter, or "why can't you fix / what's going on / look again / still red"), typed by a
person: notices, worker prompts, compaction re-injections and other Hermes-written rows never count; (b) the previous
final reply relayed an unfinished owner (OWNER_HANDOFF_RE / OWNER_CARD_RE, or an unfinished marker such as
"underway", "not deployed", "still being tested", "waits for capacity" with an owner noun: a card id, a
worker/agent/session/lane, "the repair"); and (c) no card that reply names is done/archived on this host's boards and
no Kanban completion notice for it arrived since (when it named no card: no completion notice at all since). The line
tells the agent to take the next step itself this turn or `delegate_task` with fix authority, and to link an unlinked
card to the chat. Logged as `agent_hint` with `rule=relay_repeat` (`n` = repeat asks in the current run of relays).
Cron, Kanban and subagent turns are skipped.

**Dispatcher scope:** a watcher notice ending `Do not run its work outside the dispatcher.` is exempt from
`report_only` and `status_only` pressure, including deterministic stalled-queue and repeated-relay branches.
This extends the existing scope guard, not execution permissions: read-only status and owner handoff remain
available, while quota/review gates remain unchanged. Quoted policy and a subsequent unrelated user request
are not exempt. Regression: `test_report_only_owner_queue.py` covers held and unrestricted queue controls.

Detection guard: the hook marks the turn (`relay_repeat_turn` in the loop state), and the reply check passes
`relay_repeat=True` to `reply_check.check`: report_only joins the candidates (unless a scope limit excludes it), the
second opinion runs whatever the screen scored, and `report_only_scored` records `relay_repeat: true`
(`forced: relay_repeat`).

Off switch: `COACH_RELAY_REPEAT=off`, or `plugins.entries.coach.settings.relay_repeat: false`. Backtest on 10 days of
hub chats (398 live sessions): 7 hits, 4 of them this defect's turns; the other 3 were repeat asks after "in progress" /
"queued for" relays. Tests: `tests/test_relay_repeat.py` (the defect chat's real replies and user turns).

### Outcome-first status replies (`pre_llm_call`, `status_plain`)

Defect agent-48e909978c (2026-11-02): a 9-day issue-repair chat (126 automated notices) answered David's fourth status
ask ("what's the deal, can we unblock ... issues?") after a reply that was only coordination: "Clarification queued to
my subagent ...; hub owns any source or association repair. The detector remains OPEN". 276 issues queued, 0 repaired,
never stated. Two of his four phrasings ("how goes?", "what's the deal ...") matched no progress pattern, and the
subagent/hub handoff matched no owner pattern, so status_only and relay_repeat could not see it.

- `PROGRESS_ASK_EXTRA` widens `PROGRESS_ASK_RE` (status_only) and `relay_repeat.REPEAT_RE` alike: "what's the deal",
  "how goes / how's it going", "can we unblock / fix / get ... working", "what ... blocked on".
- `OWNER_HANDOFF_RE` (report_only's unverified owner, relay_repeat) also reads handoffs to a subagent, worker or
  coordinator ("queued to my subagent", "sent that to the worker"), "the hub/worker owns ... repair", "the worker has it".
- New hint `status_plain`: a person's progress ask in a live chat (never a notice, a Hermes-written row, cron, a
  subagent or a Kanban worker) gets one context line per turn: open with the state of the original ask in plain
  words (what works, what's still broken as a number, the one thing stopping it, who acts next), no card ids or
  subagent/owner/coordinator/detector words in the first paragraph. Advisory, never holds a reply. Logged as
  `agent_hint` with `rule=status_plain`.

Off switch: `COACH_STATUS_PLAIN=off`, or `plugins.entries.coach.settings.status_plain: false`. Tests:
`tests/test_status_plain.py` (the chat's real asks, turns 3/10/15/18, and the reply before turn 18).

### Fresh status reads (`pre_final_gate:status_fresh`)

Defect agent-02be078e8a (2026-11-13): the user asked "what going on here, why are we blocked and nothing running". The
first reply, written with zero tool calls, said the follow-ups "were assigned to a cloud worker but never started"; the
PR was written, green and in review. status_plain fired but only asked for a plain opening, relay_repeat matched
neither the ask nor the previous "a cloud worker is tidying ... now", and the only catch was an LLM judge after the
draft had been on screen ~37 s.

- `STATUS_PLAIN_HINT` now says: read the live state of every item you will report with a tool call this turn before
  the first sentence; earlier turns are stale; never write "never started" / "not running" from memory.
- New `pre_final_gate` callback `status_fresh`, armed only on a turn where status_plain fired. It holds the draft once,
  unshown, when the turn made zero tool calls and the draft states work status (`reply_check.status_fresh_claim`:
  started / running / blocked / merged / never started, a `t_…` card or `PR #N`). No LLM call. Its `needs_buffer` is
  true only while a session has an armed status turn (disarmed at `post_llm_call`). Logged as `event=status_fresh`
  with `action=hold` (tools 0) or `action=pass` (a status draft after a read).
- relay_repeat also reads "what going on", "why are we blocked", "why is nothing running"/"nothing running" as a
  repeat ask, and "is tidying / working on ... now" by "a cloud/pool/remote worker" as an unfinished owner relay.

Off switch: `COACH_STATUS_FRESH=off`, or `plugins.entries.coach.settings.status_fresh: false`. Tests:
`tests/test_status_fresh.py`. Known limit: core decides the turn's stream buffer before `pre_llm_call` arms the gate,
so no pre-stream protection is claimed on the first status turn unless another eligible gate already buffers.
Core must re-evaluate buffering after `pre_llm_call` and prefer the optional
`needs_buffer_for_session(session_id=...)` predicate over the legacy boolean. The predicate isolates concurrent
ordinary turns; on older core the conservative boolean can also buffer another session while a status turn is armed.
The plugin tests prove hold decisions, not actual stream suppression; end-to-end suppression needs the core change.

### Checkout-local sibling cache

The sibling loader keys modules by canonical source directory as well as module name. Discovering an installed
copy while another checkout has a review in flight no longer evicts that checkout's judge/reviewer. Symlink
aliases of one directory still share modules, and changed files still reload within that directory.

Failure chain: intermittent committed-change tests returned `None` → `pre_verify` caught the auth-store test
seat belt → the real judge ran instead of the patched judge → discovery of another checkout replaced the
process-wide `_coach_reply_check` entry → the next mtime check re-executed the test copy and lost its collaborator.
The root was cache identity based only on the sibling name; timestamp equality could also reuse the *wrong*
checkout's module. Single-checkout tests and a swallowed exception hid the interleaving. The earlier long-command
retention fix remains necessary but did not address this independent cause.

Tests: `test_second_opinion.py` forces another checkout's load before reviewing a real commit, for both short and
long command paths, retaining the original diff assertion. `test_module_cache.py` covers equal timestamps,
symlink identity and same-source reload. `test_nudge_reload.py` retains registered-hook handover coverage.
The new interleaving cases fail on the old loader; disabling commit-directory detection still fails all four
committed-change cases. No retries, increased deadlines or skipped variants are used.

### Hermetic coach tests and lesson scheduling

Disabled lessons are checked **before** scheduling `_lesson_bg`, not only when its worker eventually runs.
Tests default both collection and each test to an owned `HERMES_HOME`, isolate `HERMES_KANBAN_HOME`/DB and
`HERMES_RUNTIME_DIR`, and disable lessons unless a test explicitly supplies a fake judge. Coach threads are
joined before the shared monkeypatch fixture restores its judges/environment. The existing lazy-install,
gateway-reaping and System One protections remain.

`tests/home_guard.py` audits `open`, `sqlite3.connect` and executed module files. Real home state and installed
foreign plugins are refused, with a ledger checked even when production catches the exception. Late worker
violations propagate to the xdist controller. Test-owned directories remain writable; the selected core,
interpreter and installation manifest are read-only source/dependency exceptions, never SQLite exceptions.
This is a Python-process seatbelt, not an OS sandbox or a subprocess audit hook.

Failure chain: a hook scheduled a lesson while its flag was off → the worker ran after monkeypatch restored the
flag → the real auxiliary call resolved task concurrency → core lazily discovered live plugins. The earlier
checkout-cache fix prevented module eviction, not the work that triggered discovery. The missing home default
also let ordinary state/config readers consume real data. Not caught: fixtures isolated only the board pin,
background work had no test owner, and fail-open readers hid side effects. The scheduling check, isolated homes,
thread teardown and independent audit ledger remove those causes rather than retrying the flaky assertion.

State readers use core's task-aware home; `stalled_goal` board enumeration follows the shared kanban root
(`HERMES_KANBAN_HOME`), not a profile home. Explicit home arguments remain authoritative. Like core's board
enumerator, a worker's one-board `HERMES_KANBAN_DB` pin does not relabel that board as the default.

Tests: `test_home_isolation.py` covers disabled/enabled scheduling, the audit ledger, URI/symlink/foreign-plugin
paths and read-only runtime exceptions. `test_home_guard_lifecycle.py` runs real serial and `-n 2` subprocesses
with a swallowed post-test violation and clean controls. `test_state_paths.py` exercises supplied/task-override
state homes and shared kanban enumeration. `test_worker_isolation.py` checks inherited pins are replaced by
fixture-owned homes; `test_lessons.py` explicitly opts into its fake judge. The disabled-scheduling regression
fails on the prior implementation. No behavior assertions are relaxed; the old assertion that HERMES_HOME
remains inherited is replaced by the stricter new isolation contract.

### Second opinions that run (`second_opinion.py`)

The two checkpoints above used to be advice only ("consider a second opinion", "verify it"). With these settings on,
each one now starts a strong-model review itself. Both are off by default, which keeps the old behaviour; the shared
config turns them on.

- **Fix loop → review card.** On the 2nd judge-confirmed failed fix inside one window (8 user turns), the plugin opens
  ONE Kanban card through the `kanban_create` tool handler. That is the path that stamps this session as the card's
  origin and subscribes the chat, so the card shows in the chat's task strip. The card requests
  `model: class:deep` with no provider or mandatory selector, has a 30-minute runtime cap, and is assigned to `default`. Its body holds the original
  ask, each "fixed" claim the agent made and the user's reply to it, the files touched in those turns (from the tool
  log), and the instruction **"trace and report what you observe; do not edit"**. The agent's hint names the card and
  says not to patch again until it has read the handoff (`kanban_show`). Idempotent: the key is
  `coach-fixloop:<session>:<first failure time in the window>`, the card id is cached in the loop state, and a 3rd
  failure in the same window reuses the card. The loop state now persists in `sessions/<id>.json`, so a window
  survives backend restarts and `hermes chat -q --resume` (one process per turn). A refused create, for example from a
  Kanban worker's fenced subprocess, is logged as `fixloop_card_error` and leaves the hint as it was. Logged as
  `fixloop_card`.
- **Unverified + repo diff → diff review.** At `pre_verify`, if this turn changed a git repo (core's
  `changed_paths`, `patch`/`write_file` in the tool log including V4A multi-file headers, or a `git commit` under
  `git -C X`/`cd X`), `unverified` joins the judged rules for that turn only. If the judge then flags it (threshold
  0.7), one review runs on the strong model (aux task `coach_diff_review`). The reviewer sees the ask, the final
  message, the tool log, and the turn's diff: commits made since the turn started, the uncommitted diff, and new
  untracked files the turn wrote. It is prompted neutrally: trace the diff against the claims and report what it
  observes. Its findings come back through the existing `pre_verify` continue path, so the agent keeps working.
  Bounds: at most one review per turn, the diff capped at 60k chars, and a 120 s call timeout. If the review fails
  or the diff is empty, the turn falls back to the next real rule over threshold, or nothing. Logged as `diff_review`
  (repos, findings, diff size, seconds).

Settings (env wins, then config `plugins.entries.coach.settings.<key>`): `fixloop_review` / `COACH_FIXLOOP_REVIEW`,
`fixloop_review_assignee` (default
`default`), `diff_review` / `COACH_DIFF_REVIEW`, `diff_review_max_chars` (60000), `diff_review_timeout_s` (120), and
`diff_review_threshold` (default: the reply threshold). The reviewer model is `auxiliary.coach_diff_review.{provider,model}`.
Without a model or specialized provider/transport config the auxiliary requests `class:deep`.
Provider/transport-only config is left to the auxiliary resolver, without an injected class.
A routing failure is not retried through another path: it emits a warning and a `diff_review`
record with `ok: false` and `error_type` (exception class only, not potentially sensitive exception text).
The existing next-rule fallback remains; an unavailable review is not a clean review. Legacy `fixloop_review_model` and
`fixloop_review_provider` keys (including environment overrides) are ignored; shared config cannot
reintroduce an exact Kanban pin. Genuine review independence remains a separate run/session with
authentic author/reviewer custody through the supported review handoff, never a concrete pin.

All self-heal code-writing producers (one-card, fix, backport and lane-defect) request `class:deep`;
investigation, verify, backlog and undeployed cards keep the board's class routing. The shared argv
builder drops legacy concrete model/provider overrides and never emits `--provider` or `--pin-mandatory`.
Regression coverage: `test_self_heal_class_routing.py`, `test_second_opinion_class_routing.py`,
`test_self_heal_lane.py` and `test_self_heal_one_card.py`.

**Cost, measured (MacBook `state.db`, 14 days to 2026-10-19, 6,717 non-cron turns in 2,484 sessions).** Method:
`eval/second_opinion_replay.py --judge` rebuilds every turn and replays the shipped detectors, including the real
aux judges.
- Fix-loop cards: the prefilter hit 429 user messages. The judge confirmed 16 failed fixes, and **2** of them were a
  2nd failure in a window, so **2 Opus review cards in 14 days**.
- Diff reviews: 579 turns had a "done/fixed" reply and changed a git repo (desktop 249, kanban 328, other 2). Repos
  are checked on today's filesystem, so deleted scratch workspaces don't count, and this undercounts Kanban work. The
  judge scored `unverified` ≥ 0.7 on **1** of them, so **1 Opus diff review in 14 days**. The larger cost is the
  judge itself: up to 579 extra Sonnet `coach_reply` calls (~41/day). Some of those turns already reached the judge
  through `handoff`/`confirm`/`unwatched`.
- The replay eval doesn't regress: `coach_eval.py detector` with the new modules against HEAD gives identical
  numbers on every rule (replyset handoff P 0.91 / R 0.33, confirm 1.00 / 0.11; fixloop 0.84 / 0.35). Its verdict is
  "REJECT: no gain", because these changes add actions, not detection.

### Lessons from corrections (`lessons.py`)

Every real user message is judged by the aux task `coach_lessons`. Bare acks ("go", "do it", "ok"), slash
commands and image-only sends are skipped. The judge runs in a background thread, so the turn never waits, and its
hint arrives with the next tool result. A keyword gate caught only 51% of the 138 corrections in 700 mined
exchanges. The skip list misses none of them and judges ~85% of messages. When a message is a correction, the judge
extracts a standing rule (`rule`, `slug`, `scope`), or nothing if it was a one-off. It sees the known rules, so a
restated rule reuses the existing slug instead of starting a new candidate. Each rule lands in
`<HERMES_HOME>/coach/lessons.json` as a **candidate**. When its slug recurs in a 2nd session it is **promoted**.
A rejected slug stays rejected. A `saved` rule (already in memory) only produces a reminder. The agent gets the rule as a hint right away. Once a rule is promoted, the hint
also tells it to save the rule with the memory tool unless memory already has it. `COACH_LESSONS=0` turns this off.

### Self-heal detectors (`self_heal.py`, shadow by default)

Spots an agent/Hermes defect as early as possible, so a fix can be filed without you asking.
Two entry paths, one result `{p_defect, kind, component, symptom, fingerprint, source}`:

- **Complaint** (`pre_llm_call`): every real message except bare acks, slash commands and Hermes-written notices
  goes to the aux judge `coach_defect`, with the agent's previous reply and that turn's tool log. It counts
  corrections ("you buy the credits"), failed fixes ("nope, still broken"), needless handoffs ("you have ssh"),
  frustration, Hermes or product misbehaviour, and nudges ("resume", "what's going on") after a stalled turn.
  A first-stage score below 0.6 is sampled once more when it is borderline (>= 0.3) or the message asks to fix /
  root-cause something (flash at temp 0 scored one identical turn 0.7, 0.6 and 0.05); the higher sample counts.
  A first-stage score >= 0.6 escalates: a second flash opinion on a stricter prompt and, when
  `auxiliary.coach_defect_confirm` (or `COACH_DEFECT_CONFIRM_MODEL`) is set, a stronger model on the same prompt
  (on the hook path and the digest backstop alike); `p_defect` is the mean of the stage scores. The strict prompt
  counts a fix/root-cause request for a Hermes defect the agent's own message described, and a product problem the
  agent's own work caused; Hermes itself is never a `product_bug`. Outside-world problems (`kind: external`) never count.
- **Lifecycle-guard false refusal** (`post_tool_call`, `self_heal.guard_refusal_signal`, no judge): core's terminal
  guard and cron-create guard fail CLOSED when a script the command executes cannot be scanned, and say so:
  `Blocked: the lifecycle guard could not scan this command|cron job or referenced script: <reason>. Nothing in the …
  is known to contain a gateway lifecycle command`. Each such result is one hit (`kind: guard_refusal`,
  `component: gateway`). Only the producing envelope counts: tool `terminal` (with `exit_code` 1 and empty `output`)
  or `cronjob_manage`/`cronjob`, a JSON `error` that STARTS with that text. A tool that merely quotes it (read_file,
  kanban_show, pytest output) never counts; a true lifecycle refusal ("cannot restart, stop, or uninstall the
  gateway") has other text. Not gated on `user_facing()`: cron and Kanban sessions count too.
  - Shape = reason class + subkind: `sqlite`, `oversized/file|walk|local|remote` (the named file stat'ed on the refused
    host: over the 1 MiB cap = `file`, under = `walk`, unreadable = `local`), `budget/<text|paths|remote reads>`,
    `depth` (once core names its depth cap), `other/<cloud|nonregular|unreadable|unknown>`. The path is evidence, not
    shape. Fingerprint `lifecycleguard-<sha1(shape)[:12]>`, host-independent.
  - Threshold 1, and every occurrence reaches the lane (`every_occurrence`): the first files the investigation card,
    later ones comment on the open card (`selfheal_occurrence_comment`), the same (session, command, shape) within 10
    minutes is one occurrence (`selfheal_skip why=guard_repeat`, `<coach>/guard_refusals.json`). Before deciding,
    a `filed` lane reconciles its card inline (`selfheal_stale via=occurrence`), so an occurrence after the card is
    done or archived files a fresh generation the same UTC day (also after `declined`/`reverted`). A `fixed` shape
    keeps the rollout hold (2 held, `selfheal_recurrence_held`, the 3rd files). A comment in the `proposed` window
    lands on the finished investigation card. Lane writes (this comment, the SQLite incident comment, the inbox-step
    note) and the owner reads (`_owner_card_text`, `card_lookup`) resolve the card with one helper, `lane_owner`: a
    digest lane's `<gateway>:<board>` names the session's origin host, not where the card lives, so the board part is
    shown locally first and a local card is read and written locally; this host's own gateway (host name or Board
    gateway name) always uses the local board; another gateway's card that is not here is skipped and logged
    `ok: null, skipped: <why>` (`card_lookup` reads that gateway's replica instead)
    (`tests/test_self_heal_lane_owner.py`). Nothing goes to the Inbox.
    `[selfheal-probe]` sessions (also on the
    first turn, from the turn's ask) log `selfheal_detect probe:true` + `selfheal_skip why=probe` and file nothing.
  - Tests: `tests/test_self_heal_guard_refusal.py` (core-backed cases skip without core).
- **Turn end** (`post_llm_call`): machine signals first, no judge (a provider-error reply, an interrupted turn, one
  tool error repeated 3×). "Interrupted" is read from the start of the reply only (core's placeholders: `Operation interrupted`,
  `turn lease lost`, `Turn stopped by`, `the turn stopped while a tool result was still pending`); the tool log counts
  only for an empty reply whose last line is a cancelled tool, since its `-> tool(args)` lines carry command text.
  A repeated tool error files as `repeated <tool> error: <normalized error>` (card/session ids, paths, hex and numbers
  stripped; a JSON tool result is unwrapped to its error/output string), so each distinct failure is its own
  fingerprint, and its evidence (the tool, error line, count and last call) leads the defect quote. `handle()` adds it
  itself, so a gateway that hot-reloaded `self_heal.py` under an older `__init__.py` still records it. Session-owner
  adoption, for every source (complaints included), takes a session card only with subject evidence
  (`card_names_defect`): its title, body or idempotency key names the fingerprint, the symptom's first 80 characters
  or the repeated error, or the non-generic tool; or its title shares max(2, a third) of the symptom's distinctive
  words; or (`card_answers_complaint`) its body names a session the complaint is about (a session id in the quote or
  evidence other than the complaining session's own) and shares a distinctive symptom word, which catches a fix
  card titled by its root cause. Among the cards that pass, the owner is the most relevant (`owner_relevance`):
  fingerprint > symptom phrase > title/key symptom words > named complaint session > body symptom words > fix
  metadata (a run or result with `landed_sha`/`published_pr`) > filed after the complaint, ties to the earliest
  card. Never the newest: desktop-40fef7fbb1 ("archiving a session repeatedly fails") took the session's newest
  card, an instant-update activation filed 4 h later, over the state.db latch fix that answered it, and a second
  fingerprint of that complaint turn inherited the wrong owner (`tests/test_self_heal_adopt_relevance.py`).
  Two cards are never the owner even when their words match: a card the complaint itself names (the stalled
  card of a wait notice is the subject, not the scheduler's repair), and another fingerprint's investigation or
  VERIFY card unless it names this fingerprint. A card another host's digest names is judged on its text from the
  hermes-hub replica; with no readable text it is not adopted. Otherwise it files (`selfheal_adopt_skipped`, with
  `candidates`, `subject_cards`, `process_cards`).
  Origin: agent-6eb3a51e94 (an Ask Eve test owned a repeated tool error); agent-e5b6dcf428 (any one shared word,
  "agent" or "check", let a report_only signal close against a Kanban owner-death fix); desktop-d39268b86c,
  agent-2e9530b2b5 and others (a complaint adopted the session's newest unrelated card); kanban-04bdba70ac (the
  stalled card adopted as its own scheduler fix). Tests: `tests/test_self_heal_adopt_authority.py`.
  Card lookup authority: `hermes kanban show` answers for one board of this host, so "no such task" alone used
  to end lanes whose owner sat on another board or another gateway (kanban-f3b72e7010, bb-448ec69637). `card_lookup`
  returns `missing` only when every readable source agrees: the lane board's CLI, a read-only scan of every local
  board DB, and the hermes-hub replica (`$HERMES_HUB_STATE/hub.db`) of the other gateways' boards. A replica record
  counts only while its gateway's scope heartbeat is fresh and `ok`; a stale scope, an unreadable source, a board in
  recovery, or a gateway that has not synced since the lane learned of the card is unknown (`None`): the lane stays
  open and logs `selfheal_lookup_unknown` once per card and reason. An owner found off the lane's board is recorded
  as `owner_gateway`/`owner_board` (`selfheal_owner_located`), and its VERIFY card is told where to read it and is
  not parented on a card this board lacks. A `<host>:<board>` lane board routes to that gateway's replica records
  instead of an invalid `--board` slug. Lookups never write.
  A backend that stops mid-turn never reaches this hook: the next user turn, core's `[System note: Your previous turn
  was interrupted mid-run` resume note, files `turn interrupted (backend stopped)` with the gap since the last activity.
  The cause is read on that host when the note is detected (`stop_cause`, window = cut turn's last row/start to the
  resume): an update receipt → `(backend stopped: core update)`, a hermes-sync `mods-reload:` line → `plugin reload`,
  a gateway exit/shutdown diagnostic → `gateway shutdown`, a macOS `pmset` Sleep line → `machine slept`, each its
  own fingerprint; none keeps `gateway-9aaf151a15`. `selfheal_detect` carries `stop_cause`/`stop_evidence`/
  `stop_host` (<= 600 chars of the matched lines) and the investigation card shows them as "Stop evidence".
  Then, when the reply admits a mistake, hands you a step, or the turn's tool log shows
  errors, a turn-end audit by the same judge; only self-admissions file (the other audit kinds cost more false alarms
  than they catch), at `COACH_SELFHEAL_AUDIT_THRESHOLD` (default 0.9, after the confirm model when set). The confirm
  stage's threshold follows the model it resolved to (`CONFIRM_THRESHOLDS`: gpt-6.1-sol 0.9, claude-sonnet-5-5 0.8;
  others the default; the env override holds for all), since class:standard picks either by quota and Sonnet scores
  real catches 0.80-0.88 where sol scores them 0.94-1.0; `selfheal_detect` logs the `threshold` it filed at. A slip
  only in a throwaway evidence helper fixed before the report is kind `scratch_iteration` and never files
  (t_01a1d0e2a428608e).
  The audit sees a request over 3000 chars as its first and last 1500 (briefs put the deliverable and its
  permissions at the end), and scores a disclosed scope limit the request allows (a `partial` coverage row with its
  reason, a "not reviewed" list) low unless hidden or the verdict depends on it (agent-feed37636b). A `not_defect`
  event on an audit finding appends a label-0 row to `<COACH_DATA>/eval/admission-negatives.jsonl`
  (`selfheal_admission_negative`); the 3rd in 7 days opens one detector card, later ones comment on it while open
  (`tests/test_self_heal_admission_negatives.py`). A filed admission carries the audited turn (`audit_input`:
  reply, request, tool log) to the hub's `<coach>/selfheal/<fp>/audit_input.json`, so its negative row replays as
  written with `eval/selfheal_replay.py --mode admission --confirm --samples N` (rows without it are listed and
  skipped). A not_defect citing a fix that predates the filing (`selfheal_late_adopt`) is an adoption miss, not an
  audit false alarm: no row, no count. Gate set (real catches + negatives, incl. a Done-means-line false alarm):
  `<COACH_DATA>/eval/selfheal/admission-gate-v1.jsonl`. Prompt carve-outs for self-corrected scratch-helper slips
  and the Done-means line were replayed three times and each lowered real catches (889e55fe90, d3effcb2e4,
  829ab754ac) while the negatives already scored < 0.9 at baseline, so none shipped.
  Each admission carries `audit_rule` (`AUDIT_RULE`: a hash of `AUDIT_SYS`, `AUDIT_KINDS`, `GATE`,
  `AUDIT_THRESHOLD` and `CONFIRM_THRESHOLDS`) into `selfheal_detect`, its `audit_input.json` and its negative row.
  Only negatives of the current rule count toward the detector card (`selfheal_admission_negative` logs `rule` and
  `older_rule`), so a prompt or threshold fix resets the count instead of re-opening a card on rows earlier cards
  fixed. An admission judged under another rule (deferred across a change, or from a host on older code) is judged
  again by the current rule from its saved turn right before it would open a card: no longer filing it logs
  `selfheal_rejudged files=false` + `selfheal_withdrawn why=audit_rule_changed`; a turn with no saved input or a
  judge error files as before (`selfheal_rejudge_error`). t_01a1d3759039b97a: 5 of its 6 rows were older-rule
  rows earlier cards had handled, the 6th (agent-b07b407fde) was detected the day before 5720fd3e and filed 2 days
  later from the deferred queue; the current rule keeps all 7 gate negatives below the filing threshold on 3/3
  samples (Sonnet confirm; sol was unroutable) (`tests/test_self_heal_audit_rule.py`).

Both judges append the private overlay `COACH_REPLY_PROFILE` / `<HERMES_HOME>/coach/reply_profile.md` (shared with
the reply check), so they know your standing rules. The overlay is rules and environment only: output-format lines
("Return ONLY JSON …") are stripped on load, because a stray reply-check schema line at its end made the self-heal judge
answer in the wrong keys, and `parse` takes only an object with `p_defect` (another schema = no vote, never 0). The
digest backstop also shows the judge the agent's reply to the turn, so a screenshot-only report reads as what it was.
Replay of the week-of-10-12 Hermes fix requests: 6/25 -> 12/25 caught; a 150-turn control fired on 33, nearly all
real complaints. With the resample, the strict-prompt changes and the confirm model (`claude-sonnet-5`) also on
the backstop: 19/25 and 16/25 on two runs (13/13 without), control 28 and 30 (32 without).

Interrupted model waits: core records why a turn was stopped while waiting for the model
(`display_metadata.interrupt = {reason, waited_s, prompt_tokens}` on the interrupted row; reasons `user_stop`,
`new_message`, `backend_exit`, `ws_orphan`, `lease_takeover`, `session_close`), and the digest carries it on the next
user turn as `prev_interrupt`. The backstop (`interrupt_triage`) then skips the judge for a bare nudge ("resume",
"status?") after a human Stop: it logs `selfheal_slow_model` (waited >= 60 s, with the prompt size) or
`selfheal_user_stop` instead of filing an agent fault. A `backend_exit` the user had to nudge is a lost turn
(auto-continue did not resume it) and is filed directly as a `gateway` defect, no judge. Other reasons, real complaints
after a Stop, and rows from older cores (no reason) are judged as before. Count slow first tokens by prompt size with
`grep selfheal_slow_model <coach>/log.jsonl`.

Both run in a background thread (the turn never waits) and are fail-open. They skip cron, subagents and Kanban
workers. The complaint prefilter also rejects cross-session courier messages, generated blocked-card notices and
standalone chat-closeout messages before any judge call. Those are coordination, not fresh user complaints;
underlying failures remain eligible through machine signals. Real user text before an appended notice is retained.
A deliberate detector probe, a session whose first user message (`state.db`, else the turn's own ask) starts with
`[selfheal-probe]` or "Live test of a detector", is logged (`selfheal_detect` with `probe: true`, then
`selfheal_skip why=probe`) and never filed: `handle`, `file_defect` and the deferred retry all check it, and a payload
from another host can carry `"probe": true` (agent-771fbd2b85; tests `tests/test_self_heal_probe.py`). `COACH_SELFHEAL=off|shadow|live` (default `shadow`): shadow logs a `selfheal_detect` event to
`coach/log.jsonl`; live also appends the defect to `coach/selfheal_queue.jsonl` for the self-heal lane, once per
fingerprint per UTC day (`coach/selfheal.json` holds the fingerprints). The fingerprint is a hash of the component
and the symptom's stemmed content words, so "sidebar sessions reshuffle" and "session sidebar reshuffles" match.
`COACH_SELFHEAL_THRESHOLD` (default 0.6). Set the judge model with `auxiliary.coach_defect.provider` / `.model`
(evaluated on `gemini-3.8-flash`) and the confirm model with `auxiliary.coach_defect_confirm` (evaluated on
`claude-sonnet-5`).

Judge telemetry and liveness (plugin-89461de0ed: the hub's complaint judge caught nothing for a week, and nothing
showed it, because failures became silent "no opinion"). Every user-facing turn the complaint hook sees logs one
`selfheal_judged` row: `outcome` = `prefiltered` / `signal` / `below` / `hit` / `no_opinion` / `error` (with `error`,
`score`, `stages`, `ms`), or `skipped why=kanban_env` when a chat process carries a leaked `HERMES_KANBAN_TASK`. A
judge stage that exhausts its retries also logs `selfheal_judge_error` (`stage`, `error`, `raised`). Exceptions in the
hook thread are `selfheal_judged outcome=error stage=hook|handle|run` rows, not only debug lines. The hub cron runs
`judge_liveness` hourly. It counts top-level user-platform turns in `state.db` over 24 h, and with more than 20 turns
plus zero `selfheal_judged` rows (`no_judgments`), or at least 3 judge-reaching rows that are all
error/no_opinion (`judge_failing`), it files one plugin defect per host and alarm through the lane. It logs
`selfheal_liveness` every run. Root cause of that outage: the judge (and lessons) threads were bare `threading.Thread`s,
which start with an empty context, so on the multiplexed backend the profile secret scope was unset and every aux call
raised `UnscopedSecretError`. Background hook work now starts through `_bg_thread` (`contextvars.copy_context().run`).
Tests: `tests/test_self_heal_judged.py`.

Replay evals:
- `eval/selfheal_incident_replay.py` (`run`, then `score --relabel --report`): the production code over an
  incident-labeled turn set (episodes + five-whys verdicts + every normal turn), scored like the self-correct replay:
  caught before any fix ask, caught counting the fix ask, false positives per normal turn, every miss with its quote,
  every false positive, catch per root-cause cluster.
- `eval/selfheal_replay.py`: per-turn catch rate / precision on a hand-labeled set (`--mode admission` for the audit).
The real sets hold your own words, so they live in the private coach data repo.

### Self-heal lane (`self_heal.py file_defect` → investigation → proposal → auto-approve → fix → Inbox "Fixed:")

Every new fingerprint (first time that UTC day) goes to `file_defect(d)`, from any entry path: the two hooks above
(complaint, admission, turn-end machine signal), the digest backstop, and direct callers (machine-signal sweepers,
monitors). `d` = `{fingerprint, component, symptom, source, kind, p_defect, session_id, quote, host, at, details}`.

- **Where it decides.** On the hub (`coach/selfheal-config.json`: `hub_host`, `hub_ssh`, `board`, `bb_board`; no hub
  configured = this host) it decides locally; on any other host, live mode pipes `d` to `self_heal.py file --mode live`
  on the hub over ssh, so dedupe, recurrence, suppression and budget live in one place (`coach/selfheal_lane.json`).
  Every lane write takes `coach/selfheal_lane.lock`, and reconcile's `stale`/`proposed` writes are compare-and-set
  against the state the pass read: a receipt (`event fixed`/`not_defect`) recorded while the pass looked cards up
  stands (`selfheal_stale_skipped`), it is not overwritten by `stale`.
- **Shadow** (`COACH_SELFHEAL=shadow`, else `mode` in `coach/selfheal-config.json`, default shadow) logs `selfheal_would_file` with the full card args and creates
  nothing. **Live** creates the investigation card.
- **Complaint turns:** filing stores `complaint_at` (explicit turn timestamp, else detector `at`) and a short
  SHA-256 hash of the first 300 normalized quote characters. Before filing another fingerprint, the hub adopts
  an existing lane card for the same session if timestamps are within 120 seconds OR quote hashes match.
  This bridges backstop/hook wording differences and delayed queue delivery. Aliases keep original turn identity,
  not copied lifecycle verdicts: only the canonical owner can launch a fix, and an alias does not suppress other
  sessions' complaints. Even a fixed owner counts for the same old complaint. Declined owners and `not_defect` decisions
  older than the existing seven-day window do not count. Legacy lanes without either field remain distinct.
  Different session IDs and different turns with different quotes stay separate. Equal repeated quotes in one
  session intentionally count as the same complaint. Tests: `tests/test_self_heal_complaint_turn.py` exercises the
  backstop/hook pair (red before the guard), distinct turns, legacy state, timestamp boundaries, quote normalization,
  cross-session isolation and closed-owner policies. Shadow mode remains non-mutating (no simulated lane state).
- **Re-filing a fingerprint by hand** (an audit restores ownership a false adoption took): pipe the payload to
  `self_heal.py file --mode live` on the hub with `"filed_by": "<your card id>"` in it (or `--filed-by <id>`; the CLI
  falls back to `$HERMES_KANBAN_TASK`/`$HERMES_KANBAN_WORKER_TASK`, which hub-admin/ssh does not carry, so put it in
  the payload). The filing card is then never adopted as the owner (signature or session adoption), and its `quote`
  is the filer's text, not a user turn: a `filed_by` payload stores no quote hash and no detection-time
  `complaint_at` (an explicit original `complaint_at` still counts). Independently, a card whose body instructs
  `self_heal.py file` (a re-file, review or audit quoting the payload) never matches by error signature. Without
  `filed_by`, the same long re-file quote on several fingerprints merges their lanes across sessions (the
  agent-ea7ff00170 long-quote dedup, intended for detector payloads). Tests: `tests/test_self_heal_refile_adoption.py`
  (t_01a1cfc408527b07).
- **Already-landed fixes without a digest:** if a defect has no session ID or no readable session digest, a
  `fix…` commit on the core fork's `origin/main` can close it without an investigation. The search covers detection
  minus 24 hours through filing time. The diff must edit the last traceback frame's repository-relative file and
  literal-message raise statement, or that raise's directly enclosing `if` condition. The function must match when
  named by the frame; unrelated same-file edits and duplicate messages in other functions do not count. The lane
  records `fixed` and logs `selfheal_adopted_owner via=commit_no_session`. Readable-digest session matching keeps its
  existing named-SHA/window/component policy. Tests: `tests/test_no_session_commit.py` uses actual temporary git
  histories for message/guard edits, absent/broken digests, wrong file/function/message, time bounds and session
  policy isolation. This intentionally does not infer fixes from arbitrary nearby code, dynamic messages or outer
  guards.
- **Session fixes in either repo:** `session_commit_fix` searches `origin/main` of the fork (`COACH_FORK_REPO`) and
  hermes-mods (`COACH_MODS_REPO`, default `~/code/hermes-mods`): plugin and desktop-plugin fixes land in the second.
  A sha the session named in its full reply to the complaint (this host's `state.db`, from the complaint to the
  next user message) is adopted when the commit names the defect or touches the component's code
  (`COMPONENT_PATHS`, desktop = `apps/desktop/` or `desktop-plugins/`); a sha named only in a later turn is not.
  Sessions not in the local `state.db` fall back to the digest, whose `last_reply` is clipped. A window `fix…`
  candidate must touch the component's paths, not just say its name in the subject. A `fixed`/`not_defect` event
  citing a commit older than the lane's filed card logs `selfheal_late_adopt` (`status` → `late_adopt`): the
  "already fixed?" check missed it. Tests: `tests/test_session_commit_mods.py` (defect desktop-9077b82c2d).
- **Admission fixes land before the admission:** an admission is the agent reporting a defect it usually already
  fixed, so for `source=admission` (`POST_FIX_REPORT_SOURCES`) `session_commit_fix` searches from
  `ADMISSION_FIX_LOOKBACK_S` (2 h) before `complaint_at`, and also adopts a commit within 2 h either side whose
  message names the origin session id (`via=session_named`). Naming the session is provenance, not subject: the
  commit's subject+body must still share max(2, a third) of the symptom's distinctive words
  (`_commit_names_origin`), so an unrelated same-session fix is not adopted. User complaints keep the strict
  after-`complaint_at` window. Tests: `tests/test_session_commit_admission.py` (plugin-aafb20159a, hermes-mods
  2c0772cc landed 7 min before the report).
- **SQLite incidents:** `database disk image is malformed`, `KanbanDbCorruptError`, and `file is not a database`
  share a fingerprint by source host, normalized DB path and UTC event-hour. Explicit `db_path` wins, then a path
  in evidence; pathless Kanban tracebacks default to `~/.hermes/kanban.db`. Other pathless SQLite errors are not
  merged. Hub filing is locked across concurrent corruption detections. Later hits comment on the incident card;
  the card of a live `hermes kanban recover` (or `swap_db.py`) holding that DB's recovery lock, read from the
  `<db>.recover.pid` record, is adopted first (also when it sits on the damaged board itself); otherwise
  a running local card with `corrupt` and that DB in its title is adopted (oldest matching owner first). Different
  source hosts, DB paths and hours remain distinct. Remote-board owner lookup is not implemented.
  `event duplicate <fp> --card <duplicate-id> --owner <owner-id>` adopts real-defect ownership instead of imposing
  the seven-day `not_defect` suppression. Its brief directs investigators to this event.
  `tests/test_sqlite_corruption.py` replays six sanitized actual traceback tails (one card, five comments), concurrent
  filing, path/hour/host isolation, real owner-query filtering, comment failures, shadow safety and duplicate CLI.
- **Disk-pressure ownership (`host-disk-full`):** disk I/O/full/Errno 28/"No space left on device" symptoms join a disk-pressure
  card whose title names the exact source host and contains `disk` plus `ENOSPC`, `critical`, `% used`, or `free`.
  The owner must be open or created within ±2 hours of the event. The closest creation time wins. Live mode
  comments the occurrence; shadow `file --mode shadow` returns `adopted: true` without writing a card or lane.
  A truncated local signal can also join when `journalctl` finds ENOSPC within ±120 seconds; this query has a
  five-second timeout and is never run for another host. Unavailable evidence or no matching card leaves normal
  filing intact. This contextual family does not enter the generic family-lane cache (which is not host-scoped).
  `kanban-db-view` classification is unchanged. Tests: `tests/test_self_heal_disk_pressure.py`.
- **Root families:** some exceptions are faces of one root. `kanban-db-view` = `disk I/O error`,
  `KanbanDbCorruptError`, `KanbanDbUnreliableViewError` or `database disk image is malformed` from Kanban code or a
  Kanban DB (a stale per-process view of a board). Before filing (after session adoption), a defect in a family
  joins the oldest open lane (filed/proposed/approved, not suppressed) of the same family: the lane gets that card
  as `fix_card`, `family_owner=<fp>`, and `selfheal_adopted_owner via=family` is logged. A fixed or closed family
  lane is not adopted, so a recurrence still files. Lanes record `family` when filed (`root_family()`). Tests:
  `test_self_heal_lane.py` replays the disk-I/O-then-corrupt pair (`test_replay_kanban_disk_io_then_corrupt_...`).
- **Investigation card**: key `selfheal:<fp>`, created_by `self-heal`, no model pin (board model tier: default model, strong model after a failed run), 1 h, skills five-whys +
  hermes-mods-repo (Baby Bear: hub board `bb`, assignee `default`, five-whys + bb-self-fix). A missing `bb_board`
  is deferred (`selfheal_deferred`, payload kept for the cron retry), not dropped and not auto-created. The brief makes it investigate live, with a
  per-component checklist (Kanban events/runs, surface writer + backing state, processes/launchd/logs, git log), write
  the five-whys chain, and write `coach/selfheal/<fp>/proposal.md`: **What happened** (symptom, PT time, `@session`
  link, quote), **Why** (the chain with evidence), **Plan** (changes, regression test, detection guard, live check),
  cost/risk, undo; then `event proposed`. It posts nothing to the Inbox and never ships the fix. Not a defect →
  `event not_defect`.
- **One card per defect** (default; `one_card_per_defect` in `selfheal-config.json`, env `COACH_SELFHEAL_ONE_CARD`):
  a new defect's `selfheal:<fp>` card is the whole lifecycle (`defect_brief`): triage, five-whys comment, red/green
  regression test, ship under the standing approval, live check on the real path (`NATURAL_EVENT_RULE`), then
  `event fixed --result` (the VERIFY child's receipt; on the hub through `hub-admin` with the result staged in
  `/tmp/selfheal-verify`). The lane entry carries `one_card: true`; `file_fix` never files a fix/verify card for it
  (`selfheal_fix_skipped`, a stray `proposed` returns to `filed`), and a stray proposal.md does not reconcile it to
  `proposed`. Lanes filed before (no `one_card`) keep the split investigation → fix → verify until they finish.
- **Filing dedupe**: every self-heal card body carries `fingerprint: <fp>` in its own evidence fence. Before a new
  defect card, `open_owner` reads the target board (`_kanban_root`): an open card (not done/archived) keyed
  `selfheal:<fp>`, `selfheal:<fp>:…` or `selfheal-backlog:<fp>:<day>`, or whose body has that line on its own,
  gets the occurrence as a comment, including a lane-held `triage` owner. Tracked repeat detections use this
  path even without ranked backlog enabled (`selfheal_dedup_commented`; again only from a new session or
  after an hour, else `selfheal_dedup_held`), and nothing is filed. A filed owner that is now done/archived is
  reconciled immediately; the same day's next occurrence can file a fresh generation. An unreadable board logs
  `selfheal_dedup_error` and durably defers the detection in the existing pending queue until the next pass.
  Failed occurrence comments also retain the pending detection for retry. Standing area/day reports reuse an
  existing open `selfheal-backlog:<board>:<day>[:<n>]` after cache loss and comment instead of creating a duplicate;
  lane-held reports stay held and scheduled reports are never re-scheduled. The dead-man alarm's intentional
  daily rotation is unchanged.
  The owner lookup also tries the detection's `raw_fingerprint` and, for a canonical key, any open self-heal card
  whose own evidence block canonicalizes to the same key (`via: canonical`: cards filed before canonical keys).
- **Canonical keys** (`CANON_RULES`, `canonicalize`; machine signals only, `source == "signal"`, applied by the
  producers: `signals.to_defect` for every collector signal, `guard_refusal_signal`): the fingerprint is built from
  the stable part of the symptom, never its payload. Coach re-check failure / no-outcome / template hold → rule name;
  cron failure → job name (host and stderr dropped, two jobs stay two); lifecycle-guard fail-closed refusal → one
  key (`GUARD_FP`) for every sub-type, the shape stays as evidence; `<Exc> in <func> (<file>.py) [<plugin>]` → type,
  function, file and plugin (the message is payload). `turn interrupted …` symptoms are fixed strings, one per stop
  cause on purpose (`with_stop_cause`), and keep their own ids. The collector's own id is kept as `raw_fingerprint`
  (rechecks and legacy rebuilds compare against it) and an existing lane under it keeps tracking that id.
  `_file_defect` files under the fingerprint it is handed, so a payload forwarded by a host still on older code, or a
  lone pending row queued before this change, files under its old id until it drains. Measured 2026-11-19: 284
  detections in 6 days had 279 fingerprints (53 for report_only re-check failures alone).
- **Duplicate check** (`_dupe_check`, after the open-owner dedupe; `dupe_check` in `selfheal-config.json`, default
  on, env `COACH_SELFHEAL_DUPE_CHECK`): a detection with no owner by key goes to one cheap-model call (aux task
  `coach_selfheal_dupe`, model `claude-haiku-5-5` (30 s timeout) on the subscription pool `plugins/pool-llm/bin/hermes-pool-llm`
  first, core `call_llm` second; `auxiliary.coach_selfheal_dupe` or `COACH_SELFHEAL_DUPE_MODEL` overrides) with the
  open self-heal cards and pending rows of the same component (newest 30 of each). `same` + a listed id + confidence
  ≥ `DUPE_CONFIDENCE` (0.85) merges: into a card as an occurrence comment through the filing dedupe (its
  `DEDUP_MAX_PER_DAY`, counted per card over every fingerprint that reached it, and hourly hold apply, the model's reason in the comment; a hand re-file (`filed_by`) and a SQLite incident skip the check), into a pending row by folding.
  `new`, lower confidence, an unknown id, an unparsable answer, an error or a timeout files normally (the
  daily cap still applies). Every verdict logs `selfheal_dupe_check`; `<coach>/selfheal-dupecheck.json` remembers
  each fingerprint's merge target and the candidates already judged, so a re-check calls the model only for new
  candidates.
- **Pending queue, one row per defect**: `_defer_investigation` folds a detection into the row already under its
  (canonical) fingerprint, and each `retry_deferred` pass first moves rows queued under old payload fingerprints to
  their canonical key (`fold_pending_keys`, `selfheal_pending_folded`). A folded row keeps the newest payload, lists
  every occurrence in `occurrences`, `occurrence_count` and its `details` (so the card that finally files shows them),
  and `merge_reasons` for duplicate-check folds. Tests: `tests/test_self_heal_dedupe_keys.py`.
- **Ranked backlog rollout** (`backlog_ranked: true` in hub `selfheal-config.json`, off by default):
  keep the same `selfheal_pending.sqlite` four-column queue and CAS versions; LaneState remains the only
  filed/fixed/suppressed/recurrence authority. Detection keeps its admission and owner-dedupe checks but queues
  final creates. The existing five-minute cron drains at most hourly, urgent structured classes first, then
  `severity × decayed frequency × p_defect × source weight × complaint/recurrence/manual boosts`.
  Frequency has a seven-day half-life; age never deletes a row, even with the rollout disabled.
  Pool-Haiku classifies severity once per fingerprint; failures use severity 2 and retry next drain.
  Ordinary filing allowance is `ceil(cap × (UTC hour+1)/24) - filed_today`; urgent classes ignore pacing,
  never the cap or lane budget. Non-cap retry timestamps and pre-filing rechecks remain in force.
  `backlog_shadow: true` logs proposed rankings without switching admission.
  `python self_heal.py backlog bump|drop <fp> [--board default] [--reason TEXT]` doubles manual priority or
  suppresses through LaneState while preserving evidence. Commands are hub-only.
  `python self_heal.py backlog-migrate --inventory board --prunes <private-json> --expected-prunes <count>`
  is read-only by default; `--apply` backs up the pending DB once and transactionally imports digest provenance.
  Reapplication is idempotent. Manual-prune aliases are excluded; receipt/backport/undeployed comments remain
  source-card history, never new defect investigations. Retain the private provenance input and review the
  dry-run before applying. Rollback disables `backlog_ranked`; queue schema and lifecycle history stay compatible.
  Standing report: key `selfheal-backlog:<board>:<UTC day>` (`:<n>` if closed by hand), excluded from the daily
  cap like the digest. Each drain edits its body once (top 25 + counts). A new day's card is created and scheduled
  clock-only once to next 00:00Z + 48 h; only then is the previous day's card archived (a failed create/schedule
  keeps it). A scheduled card is never re-scheduled (core cannot renew one). If drains stop, the card wakes as a
  dead-man alarm whose body says to diagnose the drain, file one cause card, and archive it.
  Tests: `test_self_heal_backlog.py`, `test_self_heal_ranked.py`, `test_self_heal_backlog_migration.py`,
  `test_self_heal_backlog_report.py`.
- **Daily card cap** (`daily_card_cap`, default 40, env `COACH_SELFHEAL_DAILY_CAP`): cards created_by `self-heal` on
  the board since 00:00Z. At the cap a new defect (or backport/deploy-check) files no card and launches no agent.
  Instead the producer maintains `<coach>/selfheal-digests/<sha256(board)>/<UTC-day>.json` and `.md`.
  The version-1 JSON records the UTC day, exact board, unique fingerprints with existing occurrence evidence,
  each first occurrence's kind/count/cap/time, latest count/cap provenance and update time. Board hashes avoid
  traversal and lossy-slug collisions. JSON is authoritative; Markdown is its readable projection. A per-day
  file lock serializes merges; each file is temp-written, fsynced, atomically replaced and read back. A failure
  between the two replacements can leave old Markdown: that is a visible error, never a successful pair receipt;
  retry regenerates Markdown from the retained JSON union. Corrupt/unreadable JSON is not overwritten as empty.
  Pending custody is saved before report I/O, and `selfheal_over_cap` logs report location/count or an explicit
  error. `digest_report` carries that receipt; legacy `digest` stays null (a report path is not a card ID).
  `backlog_report` exposes today's location/count through the existing standing report, without a new watcher,
  timer or counting card. Historical digest cards/memos and migration readers are left alone. The defect stays
  pending and retries under the existing ranked drain or legacy next-midnight path; dedupe, cap and budget
  still apply. An unreadable count refuses (`selfheal_cap_unavailable`). Tests: `tests/test_self_heal_one_card.py`,
  `tests/test_self_heal_cap_recovery.py`, `tests/test_self_heal_ranked.py`, `tests/test_self_heal_backlog_report.py`.
- **Auto-approve** (default; `auto_approve` in `selfheal-config.json`, env `COACH_SELFHEAL_AUTO_APPROVE`): the hub
  cron (every 5 min) runs `file_fix` for every `proposed` fingerprint of a split lane (also `self_heal.py fix <fp>` by hand): fix
  card `selfheal:<fp>:fix` whose acceptance is the regression test red before / green after, ship under the standing
  approval, verify live, and record the proof quietly with `event fixed --result result.md` (stored in
  `<coach>/selfheal-results/<fp>.md`, logged as `selfheal_fixed`). Results are never posted to the Inbox (it is for
  decisions only; archived "Fixed:" cards got the poster muted). A legacy open `selfheal` proposal card is resolved
  as Do it by the same pass; an explicit Not now / Never on it is still honoured. Budget/concurrency denials leave the
  fingerprint `proposed`, so the next pass retries. `selfheal_fix_deferred` logs once per fingerprint, UTC day
  and admission reason (`daily_cap` or `concurrency`); changing spend/retry timestamps are metrics, not new reasons.
  Dedupe lives in `selfheal-deferrals.json` under the same admission lock and survives process restarts.
- **Missing completion receipts:** a completed approved owner with no verifier gets one idempotent, budget-gated
  VERIFY child instead of immediately becoming stale. This covers legacy single-card fixes and adopted owners
  that never received a lane-event instruction. Admission/create failure retains approved state for retry; existing
  verifier and abandoned-card handling is unchanged. The verifier checks the exact symptom, deployed commits and
  live evidence before recording fixed; unrelated adopted cards or commit-looking metadata are not proof.
  Historical stale rows are not automatically mass-resurrected. Audit them before any backfill.
  Tests: `tests/test_self_heal_completion_receipts.py` (own/adopted owners, failed create, cap/board preservation,
  explicit receipt, process-persistent deferral dedupe, UTC rollover and admission recovery).
- **`auto_approve: false`**: proposals wait in `proposed` until `self_heal.py fix <fp>`; Inbox outcomes on an existing
  `selfheal` card still decide (**Do it** → fix card, **Not now** snoozes 14 days, **Never** suppresses). (Do it is
  not a Kanban `task` action because a worker is fenced from creating cards via the CLI.)
- **Recurrence**: a fixed fingerprint that comes back files `selfheal:<fp>:r<n>`, whose brief says "previous fix <id>
  didn't hold" and requires a detection-level guard.
- **Rollout window**: "fixed" is stamped when the fix is pushed, not when every host runs it (core updates defer up
  to 3 h while cards run; long-lived apps keep old code until restart). So recurrence is judged by when the
  occurrence happened (`d["at"]`, else processing time): one inside `deploy_grace_hours` (selfheal-config.json,
  default 6, `0` = off) after `fixed_at` logs `selfheal_recurrence_held`, is stored in the lane's `held` list
  (deduped by `at`), and files nothing. The 3rd held occurrence files "came back" even inside the window, and the
  first one after the window files as before; either brief lists the held occurrences. `status` prints held counts,
  and the weekly report has a "Held in rollout window" line. Tests: `test_self_heal_lane.py` (rollout window block).
- **Budget**: engine_budget lane `selfheal` ($200/UTC day, its own cap outside the $20 engine total; spend = these
  cards' worker sessions), ≤ 3 running, ≤ 1 filing per fingerprint per UTC day. A known spend/concurrency denial
  creates **no card**: investigations persist in `coach/selfheal_pending.sqlite`, retried through admission by the
  live cron after midnight / one hour; failed retries retain their full evidence. Before retrying a local
  crash-storm signal, the lane checks sibling duplicate/fixed log dispositions (including entries now stale),
  the original investigation's persisted crash range, host, exception and machine reason, and core fix ancestry.
  Overlapping ranges within two hours are dropped as `selfheal_skip` / `resolved under <fp>` only with a
  deployed fix explicitly named in the disposition. Post-disposition crashes, remote hosts and missing or
  ambiguous evidence still go through admission. Detection/disposition timestamps never substitute for crash
  ranges. Regression coverage: `tests/test_resolved_crash_pending.py`. A queued signal is also re-asked of its own
  detector on the code deployed now (`signals.RECHECKS`: `template_hold`, `cron_failure`; a signal's `recheck` field,
  else rebuilt from a legacy row only when that reproduces its fingerprint) and dropped as `selfheal_skip` /
  `detector_exempts_now: <why>`: a queued cron failure the current classifier calls a restart cut is never filed
  (cron-4fc984eb0b, `tests/test_cron_recheck_pending.py`). Error records and worker crash storms carry
  `errors_record` replay input: logger/message, level/time/session and up to 128 continuation lines (64 KiB).
  Retry uses the same current classifier, not the display excerpt. Truncated or malformed records fail open;
  legacy error rows without raw evidence are not reconstructed from their clipped details.
  `tests/test_errors_recheck_pending.py` covers old-rule withdrawal and unchanged-exception filing.
  Fixes remain proposed so Inbox
  sync retries the existing Do-it outcome. Unavailable or invalid accounting refuses admission. Each card body
  carries a `Budget for this card` line ($8 investigation, $15 fix) for the engine watchdog.
  This is not a strict monetary reservation system: queued/concurrent admissions, cross-board accounting,
  detector costs and watchdog overshoot still need separate enforcement before claiming a hard cap.
- **Hub cron** (`~/.hermes/scripts/selfheal_lane.py` → `self_heal.cron`, every 5 min, no agent): Inbox sync, queue drain, and every 25+ min the digest backstop (the complaint detector over
  new user turns of interactive sessions in the coach digests, per-session cursor; the judge gets each turn's `prev`
  agent reply from digest v6 plus the session title and the 3 earlier user turns, since without them the strict stage
  scored context-free reports like "why didnt this work [screenshot]" as new issues), Inbox sync. In the cascade a
  stage whose answer is empty or unparseable is retried once and then left out of the mean, not counted as a 0.
- Events (coach `log.jsonl`, read by `coach_weekly.py`): `selfheal_would_file`, `_filed`, `_recurrence`, `_recurrence_held`, `_skip`,
  `_proposed`, `_approved`, `_fixed`, `_reverted`, `_not_defect`, `_declined`. Cards report theirs with
  `self_heal.py event <kind> <fp> --card <id>`. `self_heal.py status` prints the lane state and budget.
- Tests: `tests/test_self_heal_lane.py` (each entry path, dedupe, recurrence, budget, bb routing, shadow vs live,
  Do it → fix card, Not now / Never). `COACH_SELFHEAL_NO_EXEC=1` (set by the test conftest) refuses any real
  `hermes`/ssh call.

### Machine-signal sweeper (`signals.py`, no agent, no LLM)

Raw machine signals become `file_defect` calls with `source: signal` and stable fingerprints:

The errors-log detector suppresses only the exact final exception
`RuntimeError: Hermes can't reach the model provider. You may be offline.`
The cron job summary remains quiet with or without that traceback; other exception types,
partial messages and quoted offline text in unrelated exceptions still file normally.
An ERROR from a Hermes logger saying `provider host does not resolve while network is up: …
(control host … resolves) — check the provider base_url` produces one agent signal, even
without a traceback, fingerprinted by provider host. Misconfigured provider diagnostics are
not treated as offline noise. `tests/test_signals.py` replays both records, with and without
tracebacks, and checks the suppression boundaries using in-memory logs (no live stores).

| kind | source | fingerprint (host in it?) |
|---|---|---|
| `errors` | new tracebacks in `<home>/logs/errors.log` (any level), minus tool output (`agent.tool_executor`) and provider transients (429/529/overloaded/timeouts) | exception type + innermost 4 frames as `file:function`, no line numbers (no) |
| `hook` | `Hook '<hook>' callback <cb> raised: …` (plugin hook exceptions) | hook + callback + exception type (no) |
| `corruption` | core's `hermes_state` WARNING/ERROR records (`state.db <path>: … NOT confirmed (…); replaying it once` and `… did not recur on …; storage is NOT latched (unconfirmed corruption).`) in `<home>/logs/errors.log`: a structural SQLITE_CORRUPT a scoped read-only quick_check did not confirm. Only real records of that logger for `<home>/state.db` or `<home>/profiles/<name>/state.db`; never scratch homes (`cache/`, `profiles/<p>/cache/scratch`, tmp, workspaces), another logger's or a card's/test's echoed text. `self_heal.corruption_incident` folds them into the host + db + UTC-hour incident: one Kanban owner, later occurrences comment on it while open, no Inbox. Details say a later clean check does not prove the file was never damaged. `tests/test_signals_unconfirmed_corruption.py` | host + db (incident: host + db + hour) |
| `worker` | managed kanban worker crashes in `<home>/logs/managed-worker.log` (`[pid N] ` lines, no timestamps), only as a crash storm: 3+ distinct pids dying with the same exception + normalized message (numbers, ids, paths collapsed) within 30 min on one host. State lives in the cursor, so a storm spans passes; `at` is the pass time. One signal per fingerprint per 30 min; `sk-` keys are scrubbed from the details | exception type + normalized message (no) |
| `cron` | a job whose sticky `last_failure.at` is new (`cron/jobs.json`), even if it has recovered since | job name (yes) |
| `kanban` | a card with ≥ 2 runs `crashed` / `timed_out` / `spawn_failed`, every board db; self-heal's own `selfheal:` cards are skipped. Also the dispatcher's systemic breaker (3+ same-fingerprint crashes in one tick, each card crashed once): a `gave_up` event with `sticky: true` (event-id cursor per board) files one `systemic kanban crash … held N card(s) in triage` per board + normalized error head per 30 min; it names no card trigger, so the held cards finishing later doesn't drop it | board + card id (yes); systemic hold: error head (no) |
| `gateway` | `gateway.previous_unclean_exit`, `asyncio.run.exception`, `gateway.exit_nonzero` in `logs/gateway-exit-diag.log` (a clean exit or a code-75 restart is not a crash); `gateway.exit_signal` (an unplanned SIGTERM bounce: bootout, `kickstart -k`) only as a restart storm, 3+ in 10 min per profile | tag + exception type; for `exit_nonzero`, its `cause` + reason class (a new cause is a new defect; `cause: unrecorded` = exit path missing a cause note) (yes) |
| `coach` | coach `fixloop_card` (2nd confirmed failure of a fix), and a `reply_nudge` of any reply_check rule (handoff, status_only, report_only, denied_ask, ...) only when its `reply_nudge_outcome` (pre_verify re-runs that rule once on the revised reply and the turn's tool log, attempt 1, same judge and threshold, never nudges again; for report_only that includes the same strong-model second opinion and daily cap as the nudge, logged `report_only_confirm` with `via: outcome`) says it still fails, or no outcome came within 15 min (symptom "coach <rule> nudge got no outcome (no revised reply)"). A no-outcome nudge whose session transcript (`state.db`, default home and profiles) shows an interruption marker ("Operation interrupted" / "An automated delivery was interrupted") after the nudge with no later final reply is not filed: the turn died (gateway restart), and `nudge_outcome_lost` (reason=interrupted) is logged instead; an unreadable db or a session not found files as before. Non-handoff nudges without the `outcome` marker (a backend still on the old plugin) are not filed. A failing report_only outcome files only when its verdict came from the second opinion or a deterministic owner hit (`src` = `confirm` / `closed_owner` / `unverified_owner`); a screen-only one (second opinion due but capped or failed: `resolved=null, unconfirmed=true`; a screen `src`; or an old plugin's record with no `src` and p < 1.0) logs `nudge_outcome_unconfirmed` instead (agent-e5b6dcf428: 9 screen-only MacBook outcomes in a week, all false; `tests/test_nudge_outcome.py` §5). The complaint backstop never judges `[coach]` turns (they are stored as user-role messages but are the coach's own text). `self_heal.py status` → `nudges` counts per rule (resolved / still_failing / no_outcome / waiting / untracked / unconfirmed / filed); `handoff_nudges` is kept | session (+ issue) (no) |
| `monitor` | a propose-only monitor's finding (`route-monitor`, below) | the monitor's own dedupe key |
| `refusals` | a chat whose user asks were refused by the provider's safety filter 2+ times in a row: `state.db` user rows with `display_kind = 'content_refused'`, consecutive among the session's user asks (steers, observed rows and compaction summaries are skipped); a cursor of filed sessions stops a later refusal in the same chat refiling it (`refusal_streak.py`, agent-2e0c97e3a0: three harmless questions refused because the chat's history tripped the filter) | session (no) |

Profiles (`<home>/profiles/*`) are swept too. Cursor `<home>/coach/signals-cursor.json` (offset + inode per log, last
run id and last event id per board, last failure per job, the last 30 min of worker crashes); first sight looks back 7 days; a rotated log is re-read; ≤ 25 signals per
kind per pass, same fingerprint folded into one (`seen Nx`).

- **Hub**: cron `self-heal signals (hub)` (`~/.hermes/scripts/selfheal_signals.py` → `signals.py --host hermes-hub
  sweep`, every 30 min, from the scheduler since a Kanban worker can't create cards). It also drains
  `<home>/coach/signals/spool.jsonl`, where the other hosts' signals land.
- **Macs / mini**: `signals.py forward` ships new raw signals over ssh to the hub's `signals.py ingest` (the hub
  files them); the cursor only moves when the hub accepted the batch. Every pass sends a heartbeat first (even with
  no signals), recorded in the hub's `coach/signals/hosts.json`; the hub sweep files a `plugin` defect for a host
  whose forwarder has been silent > 6 h. A sleeping laptop is silent too (plugin-8a7e4507f0), so the heartbeat
  carries `reach` (`reach_as[<host>]` in `coach/selfheal-config.json`, a map keyed by forwarder host name such as
  `{"mini": "you@mini-ts", "macbook": "you@mac-ts"}` since that file is synced to every host; a plain string is
  ignored with a `forwarder_reach_as_string` warning; else `<user>@<tailscale short name>`, else
  `<user>@<hostname>` minus `.local`) and the hub probes a silent host with one BatchMode ssh first: unreachable
  (connect timeout, no route) logs `forwarder_silent_host_down` to `coach/log.jsonl` and files nothing; a reach
  two or more hosts' heartbeats share logs `forwarder_reach_shared`, is never probed and keeps the age-only filing
  ("shared with <hosts>"); a reach the
  hub cannot resolve (MagicDNS still resolves sleeping peers, so the reach itself is bad) logs
  `forwarder_reach_unresolvable` and keeps the age-only filing, naming the bad reach; an
  answering sshd (login ok, or even `Permission denied`) counts as awake, logs `forwarder_silent_host_up_waiting`,
  and files only once the host has stayed reachable and silent for 30 min (state in `signals/silent-probe.json`).
  Silent > 7 days files regardless ("host gone or forwarder dead"); a heartbeat without `reach` (older forwarder)
  keeps the age-only check (tests: `test_signals.py` `test_hub_does_not_file_a_sleeping_host` and its
  neighbours). It rides on the existing launchd coach feed
  (`hermes-coach/scripts/coach_feed.py`, every 30 min) and is a no-op without a `hub_ssh` in
  `coach/selfheal-config.json` or on the hub itself. The ssh to the hub pins the key (`hub_ssh_key` in that file,
  default `~/.ssh/id_ed25519`) with `IdentitiesOnly=yes`, because launchd jobs offer different default identities
  than a shell and the hub refuses them preauth. Each outcome prints one line, which the feed records as
  `<host>/feed-status.json` in the coach data repo (`signals`: ok / no-hub / hub / error, plus the error text and
  `since`; rewritten only when that state changes). That file is the hub's view of a forwarder that has never
  reached it, which the silent-host check can't see.
- **Monitors**: `signals.py route-monitor` (JSON `{monitor, key, title, body, prompt, component}` on stdin) files the
  finding and prints `{"owned": …}`. `owned` = the lane filed it or already has it open; then the monitor posts no
  Do-it card and the investigation posts the What happened / Why / Plan proposal. In shadow mode (or on any error)
  it is not owned and the monitor posts its old card. Callers: mac-worktree-gc (leaks, GC abort, stale report),
  guard-conformance, and `coach_askgate.py --post --selfheal` (each hit the lane has no filing for; the weekly card
  keeps its review prompt only for hits the lane did not take).
- Tests: `tests/test_signals.py` (one per source with fixtures in `tests/fixtures/signals/`, cursor, rotation, hub
  sweep in shadow, forwarder success/failure, ingest, monitor routing and `lane_owns`; also passes under Python 3.9,
  the Macs' `/usr/bin/python3`).

### Desktop backend timeouts (`backend_timeouts.py`, no agent, no LLM)

Every completed non-dry-run scan also appends an allowlisted diagnostic record to
`<HERMES_HOME>/coach/backend-timeouts-scans.jsonl`, including healthy, reused and throttled-owner
scans. Schema `coach.backend-timeouts.scan.v1` records the observed window and retained coverage
start, raw/awake/fail-fast/residual counts, threshold disposition, top-level owner-action counts,
and positive-local startup correlation counts (`local`, `primary`, explicit local entries without
`conn=`) with READY timestamps. This is retained-log correlation only, **not API readiness,
causality, recovery or continuous availability evidence**. Startup-correlated failures remain in
residual accounting; filing/admission and quiet healthy stdout are unchanged. Request paths,
source lines, hostnames, owner IDs and probe payloads are not persisted in this sink.

The sink has one active file and three numbered backups, each at most 64 KiB (256 KiB total),
mode 0600 (including creation/rotation); a fixed empty `.lock` serializes concurrent writers/rotation
on supported Unix hosts, with a two-second acquisition deadline before reporting sink failure.
READY lists retain the first 128 timestamps and report `ready_times_omitted`. Retention is
size-based, not a promised time window. Sink failures emit a fixed stderr diagnostic and exit 1
after filing, without retrying filing. `--dry-run`, `--hours` and unresolved-clock scans do not
append success records. Read retained files to verify production emission; do not trigger a
production scan or fabricate a natural PASS from a fixture replay. Tests:
`tests/test_backend_timeout_receipts.py` exercises the normal cron entry with fixture-owned logs,
state and board adapter, including reused/throttled owners, silent healthy output, unknown-conn
exclusion, bounded rotation/private modes, READY truncation, failure and dry-run controls.

The Desktop app logs each failed backend call to `~/.hermes/logs/desktop.log` as
`<local stamp> [hermes] [hermes:api GET /api/...] Error: Timed out connecting to Hermes backend after Nms`. On
2026-10-27 the MacBook's `hermes serve` was CPU-starved and logged ~1,200 of those an hour for hours; nothing read
them until an archive preflight failed in front of the user (self-heal `desktop-64ac180d9e`). A hermes cron job on
each Mac (no-agent, every 10 min) runs `backend_timeouts.py`: it counts those lines over the last 30 min (live log
plus the rotated `desktop.log.1..3`), grouped by request path with ids folded to `<id>`. At or above the threshold
(default 30; config.yaml `coach.backend_timeouts.threshold` / `.window_minutes`, env
`COACH_BACKEND_TIMEOUTS_THRESHOLD`, or `--threshold`) it runs `hermes kanban create --idempotency-key
backend-timeouts:<host>:<date>` with the counts, top paths, load average and backend `ps` CPU; later firings that day
comment on the same card at most once an hour while it remains open (state in
`<HERMES_HOME>/coach/backend_timeouts/state.json`). Before throttling or commenting, the watcher reads the
card's status. Done, archived, or unreadable destinations start a new card with suffix `:2`, then `:3`,
and a line naming the preceding card; the daily state tracks the newest destination and sequence. Tests
cover open-card comments/throttling, done/archived recurrences, lookup failures, and a second recurrence.
The
card's acceptance is a fresh 30-min window with zero timeouts after the fix, not a restart. No Inbox items; stdout is
empty while healthy. `--dry-run` prints the JSON report and files nothing; `--hours` prints a per-hour histogram of
every timeout still in the logs. Tests: `tests/test_backend_timeouts.py` (40 lines file one card, 5 file none, a
repeat the same day comments instead of duplicating, lost state, next day, rotated logs, histogram; also passes
under Python 3.9).

Down-gate fail-fast lines do not count toward the threshold (2026-11-13 20:31Z: a core update restarted one remote
backend; 9 real timeouts plus 22 `... is down (Timed out connecting ..., Ns ago); ... Failing fast instead of waiting
for a timeout.` lines read as 31, over the threshold of 30). Such a line quotes the conn's last error and no request
waited. It stays in the raw and awake counts and in `backend_down`; `fail_fast` reports how many there were, and
`over_threshold` is judged without them. Tests: `tests/test_backend_timeout_fail_fast.py` (the real log slice).

Link/connection saturation (2026-11-13: one saturated hub ssh tunnel filed three per-path cards, kanban/board,
kanban/boards and hub-sync/status, for one cause): awake timeouts are bucketed per `conn=` in 2-second buckets. A
conn that is significant (>= 20% of the awake count or >= the threshold) with >= half of its timeouts in >= 2 shared
buckets (>= 2 paths timing out together) spanning >= 3 paths is classified as saturation (`saturated_conns` in the
JSON report). It gets at most ONE card, key `backend-timeouts:<host>:conn:<conn>`, naming its top paths as candidates
and asking for per-path byte/request attribution on the far end (loopback tcpdump + per-path sum); the host card's
evidence and Do list name it too. A path's shared-burst timeouts on a saturated conn no longer count toward its own
path card; it keeps one only when its timeouts outside those bursts are significant by themselves. Tests:
`tests/test_backend_timeout_conn_bursts.py` (a burst across paths gives one conn card and no path cards; a single
slow path gives one path card; a path standing apart keeps its card; two conns; an active card naming the conn owns
it).

Client-side stall and reconnect cascade (2026-11-13 09:28-09:46 PST: hub (direct) and mini (DERP) went slow within
seconds of each other, the detector filed "link saturation on conn=hermes-hub", and no path flooded the link). Before
saturation is judged, two kinds of timeout are set aside. `reconnect_cascade`: timeouts on a conn within 30 s after
`[ssh] teardown conn:<c>` or `[slow-link] ... treating it as down` for it. `client_stall`: every timeout in a
5-minute bucket where >= 2 distinct remote conns (not `local`/`primary`) each show a stall signal within 60 s of each
other: a `[slow-link] http://127.0.0.1:<port> is slow` line (port mapped to its conn by a `[ssh] forwarding` line that
names it, else by the same-instant `[remote-timing] conn:<c>::... dispatch probe slow` line; unmappable lines are
counted in `unmapped_slow_links`), a probe-slow line, or a shared burst of its own timeouts. When client_stall
timeouts are most of an over-threshold window, ONE card per host per incident, key
`backend-timeouts:<host>:uplink-stall`, titled "Desktop uplink stall on <host>", asks for the host's network and
Tailscale path (`tailscale status`/`netcheck`, DERP vs direct), not per-path byte attribution; the generic incident
card is filed only when the unexplained rest is over the threshold by itself. Tests:
`tests/test_backend_timeout_client_stall.py` (the real 09:25-09:50 PST desktop.log slice as a fixture: client_stall
hub+mini, `saturated_conns == []`, cascade ~120, one uplink card reused then :2; a single-conn kanban/board storm
stays saturation; port mapping; teardown cascade).

Backend down (2026-11-13 12:31 PST: a core update restarted the mini's backend, the Desktop marked conn=mac-mini down
for 61 s, and the detector filed "link saturation on conn=mac-mini" for 19 fail-fast lines across 7 paths while the
link answered /api/health in 0.12 s). A third kind is set aside before saturation is judged. `backend_down`: timeouts
on a conn inside one of the Desktop's own down-gate episodes, from `[remote-down] conn:<c>::... marked down (<reason>)`
to `... answered again; gate open` (2 s slack at each edge). While the gate is closed every request fails fast with a
line that quotes the first timeout, so one outage repeats the needle on every polled path. An episode with no
`answered again` ends 60 s after its last gate line (`marked down` or `trial exceeded`); an `answered again` whose
`marked down` is older than the scanned lines covers the lines before it. The report's `backend_down` has `count`,
`by_conn` and `episodes` (conn, start, end, seconds, answered, reason), and the incident card's evidence names each
episode. These timeouts no longer make a conn saturated or a path significant; the raw and awake counts are
unchanged, so the incident card's threshold still sees them. Not covered: a card of its own for a conn that stays
down (the incident card carries it). Tests: `tests/test_backend_timeout_backend_down.py` (the real 12:26-12:40 PST
desktop.log slice: `saturated_conns == []`, one 61 s episode with reason `read ECONNRESET`, only the incident card
filed; bursts with no gate line, after the gate reopened, or under another conn's gate stay saturation; episode
edges; gate-line parsing; the fail-fast line's quoted age).

Backend stall (2026-11-13 12:03-12:13 PST: a blocking `py-spy record` stopped the hub's always-on serve for 17 min,
and the detector filed "link saturation on conn=hermes-hub" for 265 timeouts while /api/health took 0.12-0.33 s
through the tunnels and Send-Q was about 0). A fourth kind, judged after client_stall. `backend_stall`: a
`[ssh] teardown conn:<c>`, then an `ssh dial +N ms` for that conn with N < 5000, then (each line within 120 s of the
last) `always-on dashboard unavailable (pid P not answering on port X)` (it names no conn: it goes to the conn of the
latest dial) or `[remote-down] conn:<c>::... trial exceeded`. A saturated link would slow the re-dial too; a fast
re-dial with the backend still silent on the fresh tunnel means the far-end process is stopped or its loop blocked. An
episode with a `marked down (<reason>)` naming a closed or refused connection (ECONNRESET, ECONNREFUSED, EPIPE,
`socket hang up`, `connect failed`) within 120 s of its teardown is a restart, reported as backend_down only (the
12:31 PST mini restart logs the same re-dial lines). Timeouts on the conn within +/-60 s of an episode's lines are
backend_stall; a conn whose shared-burst timeouts (all of its timeouts when it has no bursts) are more than half
backend_stall is in `backend_stall.conns` and never in `saturated_conns`. The report's `backend_stall` has `count`,
`by_conn`, `conns`, `burst_share` and `episodes` (conn, teardown, dials with ms, confirms with kind and pid/port). Such
a conn, when significant (>= 20% of the awake count or >= the threshold), gets ONE card, key
`backend-timeouts:<host>:backend-stall:<conn>`, titled "Desktop hung backend on conn=<conn>: ...". It asks for the
backend host's `event loop stalled` / `loop-watch: event loop stalled` lines in `~/.hermes/logs/agent.log*`,
`sudo journalctl` `COMMAND=.*py-spy` or other ptrace/observer commands, and the loop-watch.jsonl `loop_stacks` for the
pid, not byte attribution. Its leftover timeouts (outside the +/-60 s) are the same hang: they make no path card, and
the generic incident card is filed only when the rest is over the threshold without them. Tests:
`tests/test_backend_timeout_backend_stall.py` (the real 12:00-12:20 PST desktop.log slice: `saturated_conns == []`,
242 backend_stall in two episodes, one hung-backend card reused then :2; a slow re-dial, a re-dial that answers, a
`read ECONNRESET` restart, another conn's hang and a minority hang stay what they were; line parsing).

#### Timestamp contract and rollout

Production scans use UTC instants and read the producer's immutable numeric offset:
`YYYY-MM-DD HH:mm:ss,SSS -08:00 [hermes] ...`. The bounds, first/last events and power intervals
include explicit UTC offsets. The caller's `TZ`, host timezone and Electron `Intl` zone are **not**
authoritative for a cached `Date` formatter. No inspector, process restart or guessed Pacific timezone
is needed. Daily incident keys retain the host-local date, independently of UTC scan bounds.

Deploy the offset-emitting Desktop producer **before** this consumer. Until then a legacy timeout
whose possible UTC instant overlaps the window yields `status: clock_unresolved`, `count: null`,
exit 2 and no incident writes, not a successful zero. Legacy stamps are excluded only if their entire
possible UTC range (wall stamp +/-24 hours) misses the window. Thus old rotated legacy entries cannot
keep alerting disabled indefinitely after upgrade. Missing/unreadable logs, invalid timeout stamps,
and a zero with no offset-stamped record at or before the window start also refuse certification.
Unresolved evidence prints an error even in cron mode; it is not the silent healthy path.
This conservative migration may require up to a day after the final legacy timeout before a valid
bounded report is available. Do not force a restart or delete logs to manufacture acceptance.

`clock.coverage_start` records the earliest retained offset-stamped record. This proves only a count
in retained logs, not backend availability, complete historical retention or absence of logging gaps.
`--hours` is exploratory: keys with `+00:00` are UTC, keys without it are unresolved legacy wall hours;
the latter are never a bounded raw-zero receipt. Naive injected Python datetimes remain a compatibility
path for existing low-level fixtures, explicitly labelled `injected-naive-compatibility`; CLI uses UTC.

Tests: `test_backend_timeout_offsets.py` (cross-zone midnight, legacy/invalid/missing evidence,
old legacy migration), `test_backend_timeout_clock.py` (DST fold distinguishes two identical wall
stamps, excludes the other fold outside the window, spring transition and UTC power evidence),
`test_backend_timeout_coverage.py` (bounded zero, insufficient coverage, literal CLI under New York
and Pacific `TZ`, host-local daily keys and distinct histogram labels). Original counting, lifecycle
and sleep thresholds remain covered by `test_backend_timeouts.py`.

On macOS, the watcher also reads `pmset -g log` (30-second bound) to identify positively observed Sleep/DarkWake
intervals, ending at either a plain full Wake or DarkWake-to-FullWake. Timeouts in those intervals, including
expired timers delivered in the full-wake second, remain in raw `count`/`by_path` but are split into
`sleep_count` versus `awake_count`/`awake_by_path`. Only `awake_count` triggers an incident. There is no
post-wake grace period: failures from the following second alert normally. The `power` field reports the
intervals and probe status. Unsupported platforms, unavailable power history and failed probes suppress nothing.
The acceptance check still requires raw `count: 0`, not merely `awake_count: 0`. Additional regressions cover
sleep-only and mixed bursts, darkwake-to-fullwake, the wake-second boundary, pmset failures and unsupported hosts.

## User channel (Desktop panel above the composer)

Each panel has one primary button and Dismiss. No menus.

| Rule | Trigger | Button |
|---|---|---|
| `still_broken` | 3rd user turn like "still not working / same error / didn't work" | **Restart clean**: a new session whose first message is a brief (Goal / Context / Tried so far / Repro / Done when) + an `@session` link |
| `long_session` | over 250 messages (counted across compressions) | **Spin out**: runs the spin-out plugin's planner, and its panel takes over. **Compact** (secondary): runs `/compress` in the session |
| `screenshot_midturn` | an image with fewer than 3 words, sent while a turn runs | **Add a line**: prefills "About the screenshot: " |
| `move_to_board` | the 10th subagent in the session, or a job over 10 min in chat (a tool call that ran ≥10 min, or a background job still being polled 10 min after it started) | **Move to board**: a handoff card (brief + `@session`) on the active board, made with spin-out's `kanban_cards` |
| `hermes_bug` | the same Hermes failure signature (an exception in a Hermes tool, a traceback from Hermes code, or a Hermes-infra tool error such as `cross_session`) in 2+ sessions within 7 days | **File it once**: one card on the `hermes` board (idempotent per signature, never offered again) |

### Guardrails (one gate, server side)

- `hermes_bug` excludes typed `kanban_create` held-machine refusals only when `machine_held`, `placement_unavailable`, `created=false`, and the matching machine/error prefix agree. Holds and retry guidance remain intact; malformed provenance, other placement failures and exceptions remain reportable. `tests/test_bug_held_pin.py` covers dict/JSON/hinted results and repeated observer calls.
- `hermes_bug` excludes plain, structured `kanban_create` assignment-capability denials when the assignee, known missing-capability list and exact error agree. Assignment enforcement and repeat-failure coaching remain intact; policy-unavailable reason suffixes, unknown/malformed fields, explicit exceptions and Hermes tracebacks remain reportable. `tests/test_bug_capability_refusal.py` covers dict/JSON/hinted envelopes, negative cases and the observer boundary.
- `hermes_bug` excludes typed `kanban_block` missing-wake-check validation refusals: they are retry guidance, not infrastructure defects. This does not weaken the park guard or suppress explicit exceptions, Hermes tracebacks, untyped refusals, or unrelated errors. `tests/test_bug_wake_refusal.py` covers dict/JSON/hinted envelopes and the observer's recording boundary.

- At most 1 nudge per session per 15 user turns.
- A dismissal mutes that rule for the session.
- 3 dismissals of a rule within 7 days demote it to digest-only. It is then logged as `digest` and not shown.
- Everything goes to `<HERMES_HOME>/coach/log.jsonl`: every shown nudge, every choice (`accepted` / `dismissed` / `expired`), every digest-only suppression and every agent hint. `GET /api/plugins/coach/stats?days=7` reports precision per rule as accepted ÷ (shown − expired), which is KPI 4.

### Feature curriculum (tips)

`curriculum.yaml` lists features to learn: each entry has a live `trigger`, a one-line `tip`, an optional `try`
drill, the `commands` it names, and an `adopted` test. A private overlay at `<HERMES_HOME>/coach/curriculum.yaml`
adds entries or overrides them by `id` (`enabled: false` drops one). The file header documents both mini-languages.

| Tip | Trigger | Retires when (14 days) |
|---|---|---|
| `project_bot` | 6th session in the same repo in 14 days | 3 interactive sessions in a non-default profile (a Bot) |
| `kanban_max_runtime` | a job over 10 min in chat | `kanban_create` with `max_runtime_seconds` in 3 sessions |
| `todo_checklist` | a turn with 3+ list items, and no todo use yet | todo used in 3 sessions |
| `cron_whenever` | "every day / whenever / each time" | a cron job created in 3 sessions |
| `worktree_parallel` | a 2nd live session in the same repo | 2 sessions in a linked git worktree (sibling `../repo-x` or `.worktrees/`), or 2 worktree cards |
| `session_mention` | "as we discussed / in the other session" | `@session:` typed in 3 sessions |
| `kanban_l1_boards` | "follow-ups / next steps / backlog" | 5 cards created from your own chats |
| `kanban_l2_fanout` | 5 subagents, or 3 `delegate_task` calls | 3 cards with `parents`, or one `kanban swarm` |
| `kanban_l3_review` | "deploy / ship / you said it was done" | 3 `request_review` / `request_changes` |
| `kanban_l3_goal_mode` | 2nd "still not working" | 3 `goal_mode` cards |
| `kanban_l4_triage` | a message from a phone platform, or "at some point / no rush" | 3 triage cards, or 2 `specify` / `decompose` runs |
| `kanban_l4_specialists` | 3 `kanban_create` calls in the session | 3 cards with a non-default assignee |

How a tip shows: tips rank below every bus rule, pass the same gate (rule name `tip:<id>`), and appear as one panel
with **Try it** (pre-fills the drill in the composer) or **Got it**. Spacing lives in `coach/curriculum_state.json`:
after a show, a tip waits 20 h before it can show again anywhere. An accept waits 3 days, and each dismissal doubles
the wait (2, 4, 8 … days, capped at 30). At most 2 tips show per day. A text trigger counts for 2 user turns.
`COACH_TIPS=0` turns tips off.

Retiring: the hermes-coach miner (`coach_mine.py --write-adoption`, a daily no-agent cron on the coach Bot)
evaluates every `adopted` test over the digests from all hosts and writes `reports/adoption.json` into the data repo.
Adoption is sticky. The plugin reads `~/code/hermes-coach-data/reports/adoption.json` (override with
`COACH_DATA_DIR` or `COACH_ADOPTION`), and an adopted tip never shows again. The Mac's coach feed copies the private
overlay to `curriculum/<host>.yaml` in the data repo, so the Bot checks those entries too. Those adopted tests read
the digest's `features` (content-free counts from tool-call args, digest v4), `tools` and `signals`.

### prompt-coach, topic-shift and spin-out share the gate

Decision: they **share the rate limiter but are not folded in**. Their panels offer a real choice (New session /
Fork / Send here; Run new / Replace / Keep), and squeezing that into a one-button nudge would lose it. Each one calls
`window.__coach.claim(stored, rule)` before showing and `window.__coach.report(stored, rule, event)` afterwards.
Both calls fail open when coach isn't loaded.

- Only one bus panel is visible per session at a time.
- Their dismissals mute them for the session, and the weekly demotion applies to them too.
- Their shows use up coach's 15-turn budget. They aren't blocked by that budget, because they respond to a message you just sent.
- spin-out: only its automatic panel goes through the gate. ⇧⌘F always shows.

### Duplicate-owner overrides (`create_overlap_watch.py`, no agent, no LLM)

Core `kanban_create` refuses a card that open cards on any board or gateway already cover (core patch 0726,
`core/kanban-create-overlap.md`); an agent overrides with `distinct_from` + `distinct_reason`, recorded as a
`create_overlap` event with `outcome: override` on the new card. A hermes cron job on hermes-hub (no-agent, daily)
runs `create_overlap_watch.py`: it reads every board on the host (`kanban.db` + `kanban/boards/*/kanban.db`,
read-only) and counts overrides in the last 7 days whose new card is now archived **with explicit duplicate
archive evidence naming one of the matched cards**. Evidence comes from the latest archive event's reason, or,
when absent, the last comment between override and archive. Missing evidence, negated duplicate dispositions,
and unrelated owner IDs do not count; neither do completed-card cleanup and the existing probe/fixture exclusions.
A review archived because its work was already satisfied is not necessarily a duplicate. Findings retain the
archive evidence for audit. More than 2 files ONE card per host and ISO week (`--idempotency-key
create-overlap-overrides:<host>:<year>-W<week>`) with the evidence, asking an agent to fix the refusal note,
matcher or skill guidance that let them through. `--dry-run` prints the JSON and files nothing. Tests:
`tests/test_create_overlap_watch.py` (only recent archived overrides count across boards; exactly 2 files nothing,
3 files one card with a stable week key; dry-run files nothing).

### Reply-check latency (`pre_verify_latency_watch.py`, no agent, no LLM)

The reply check runs after the answer has streamed, so its time is time the user watches a finished-looking answer
spin (agent-7aa110cfd7: a confirm pass held a Desktop turn 23 s). Core shows "Checking the reply before finishing…"
while `pre_verify` hooks run and logs `pre_verify done session=<id> seconds=<n> continued=<bool>`; the coach adds
`elapsed_s` to `report_only_scored` and `reply_checked` so a slow judge is visible. A hermes cron job on hermes-hub
(no-agent, hourly, "pre_verify latency watch (hub)") runs `pre_verify_latency_watch.py`: it keeps a rolling 24 h window
of those lines in `<coach>/pre_verify_latency/state.json` (agent.log rotates hourly) and, once the window spans a day
with >= 20 turns and p90 > 20 s, files ONE card per host and day (`--idempotency-key pre-verify-latency:<host>:<date>`)
on the coach, never an Inbox post. `--dry-run` prints the window's stats and files nothing. Tests:
`tests/test_pre_verify_latency_watch.py` (anchored line match, one card after a slow day, fast day files nothing,
rotation/no double count, dry-run) and `tests/test_reply_check_elapsed.py`.

### Worker share (`worker_share_watch.py`, no agent, no LLM)

The hub's dispatcher only offers worker-first cards (`placement_policy`) to its worker pool; every other ready card
waits for one of the hub's own `max_card_runs` slots (kanban-12ee0e4b65: the hub sat at its cap for most of a day
while worker-1 ran 3 cards). A hermes cron job on hermes-hub (no-agent, every 10 min, "worker-share watch (hub)")
runs it with the Hermes runtime: each run samples the worker registry and the board. After three consecutive
samples under hub pressure with a fresh eligible pool worker, it moves up to three (`--max-moves`) ready unpinned
cards with an **explicit NULL creation audit**, no prior run/claim, and a still-portable current replay.
Hub pressure means runs at cap, `core-update/drain-hold` present, or a timestamped `Hub admission refused`
record in the last ten minutes. Bounded tails of `logs/agent.log` and its latest rotation are read using the
logger's local timezone; old, future and malformed timestamps do not trigger pressure. JSON samples expose
`hub_pressure` separately from `hub_full`. Regression tests: `tests/test_worker_share_admission.py`.
Missing audits, marker refusals and prior-run scratch remain untouched. Core's move CLI owns all writes and
`moved` events; a fresh event plus the exact target pin must read back before reporting success. Pending ready
pins reserve capacity, CLI errors/timeouts stop the batch, and a nonblocking file lock prevents overlapping cron ticks.
A successful spill files no diagnostic card that tick. If unresolved waiting work remains on a later tick, it
files at most one diagnostic per day, pinned to a pool worker with capacity after pending reservations, with
`terminal,file,git` requirements (cloneable repo work, not `host_repo`). It files nothing (JSON `skipped`) when
every waiting card is a legacy row (no `portable_reason` in its `created` event, so no producer is left to fix)
whose replay names a real host need; one audited card, a portable replay or a failed check still files. Both CLI writes are bound to the sampled
home/DB and preserve worker authority fences. Tests: `tests/test_worker_share_spill.py` and
`tests/test_worker_share_watch.py` (scratch DB, supported CLI boundary, not a live claim-throughput proof).
Every `created` event also carries `portable_reason` (core), so the marked share is a query. Self-heal splits a
default-board fix into a portable FIX card (`FIX_REQUIRES`, proposal inside the placement evidence fence) and a
`self-heal verify:` child for the live check and the lane `event`. Neither declares `host_repo`. On the hub the
VERIFY child runs on the pool: `--runs-on capability:hub-read,capability:hub-write,capability:coordination-read`
(`VERIFY_POOL_LABELS`, attested only by proven workers; the hub carries none) and every gateway step (deploy check,
host steps, live probe, `event` with result.md staged under `/tmp/selfheal-verify/` and read back) goes through
`hub-admin '<command>'`. Other gateways keep the home machine pin. The hub's other home-bound self-heal cards
(investigations, deploy checks, lane cards) take the same route (`pool_args` / `remote_lane`: `POOL_LABELS`,
`REMOTE_NOTE`, every `event` as `hub-admin '...'`, the proposal staged under `.hermes/coach/selfheal/<fp>/`):
core's hub admission refuses an unadmitted `machine:hub` pin, and refused every investigation from 11:22 UTC
2026-11-12 until this change. A bb defect on the hub goes to the default board (bb skills) on the pool, since core
judges every named-board create on the hub and denies it; other gateways keep the bb board and the pin. The other
coach watchers (backend_timeouts, probe_token_watch, restart_notice_config_watch, stranded_sqlite_watch,
withheld_notice_watch) share the route through `placement_evidence.home_route()` (`REMOTE_GATEWAYS`, `POOL_LABELS`,
`REMOTE_NOTE`); tests: `tests/test_producer_hub_admission.py`. A create refused on placement logs
`selfheal_file_error` with `code: placement_refused`, stops the pending pass (`selfheal_pass_stopped`) and files one
`self-heal lane: card creates refused by hub admission` card per incident. Tests:
`tests/test_self_heal_hub_admission.py` (runs each producer's argv through core's real admission apply).
The hub pass (`cron`) is killed at 3600 s and runs its phases in order, so each early phase has a budget: the pending
retry yields after `retry_seconds` (default 600; `selfheal_pass_stopped`, `why: time_budget`). Rows that can still
file keep priority order; once a board has denied a row in the pass (daily cap, or intraday pacing) the rows that
board can no longer file go behind them, least-recently-attempted first (`selfheal-backlog-attempts.json`). The cap is
per board; pacing still admits bypass, backport and undeployed rows, which keep their place. The lane
reconcile yields after `reconcile_seconds` (default 900; `selfheal_reconcile_budget`) and resumes after the lane in
`selfheal-reconcile-cursor.json`. Both keys are read from the lane config. In a budgeted `sync` the retired-step
sweep and the proposed-lane loop get 120 s each (`selfheal_inbox_sweep_budget`, `selfheal_proposed_budget`); the
sweep records a card whose body it read without the step (`inbox_step_clean`) and never shows it again. Unvisited
rows stay pending and unvisited lanes are read on a later pass; the queue drain, backstop and liveness then run in
the same pass. The attempt and cursor files are ordering hints: a failed write logs `selfheal_hint_write_error` and
the pass continues. Tests:
`tests/test_self_heal_pass_budget.py`. Portable FIX titles use
the defect's hash suffix, not the raw symptom or component (`cron` is itself a host marker): titles are always
placement-scanned. The full fingerprint and symptom stay in a
sanitized evidence fence in the body, so incident words cannot re-pin otherwise portable source work. Non-split
fixes retain symptom titles. The real placement predicate and host-bound verification remain enforced. Tests:
`tests/test_worker_share_watch.py`, `tests/test_self_heal_fix_placement.py`.

### Bare ask-gate notices (`withheld_notice_watch.py`, no agent, no LLM)

ask-gate used to swap a whole reply for "I withheld a request ..." (17 in 7 sessions, Oct 27-29). It now holds
first and keeps the draft minus the refused ask, so a delivered bare notice is a defect. A hermes cron job on
hermes-hub (no-agent, hourly) runs `withheld_notice_watch.py`: it scans `state.db` for assistant replies that start
with "I withheld a" / "The workflow remains stopped" / "I suppressed a repeated" newer than its last scan and files
ONE card per host and day (`--idempotency-key withheld-notice:<host>:<date>`), commenting on it for later hits.
`--seed` marks history as seen (run once at install); `--dry-run --hours N` prints hits and files nothing. Tests:
`tests/test_withheld_notice_watch.py` (only assistant replies starting with a notice count, not quotes or mentions;
one card per day then a comment only on new hits; seed and dry-run file nothing).

### Restart notices to a team home channel (`restart_notice_config_watch.py`, no agent, no LLM)

A gateway posts "Hermes is restarting" / "Gateway online" to each platform's home channel unless
`platforms.<platform>.gateway_restart_notification: false` (default true). alpha-askeve's home channel was a team
Slack channel and got 26 such notices in 7 h before the opt-out was added. A hermes cron job on hermes-hub (no-agent,
hourly, "restart-notice config watch (hub)") runs `restart_notice_config_watch.py`: it reads `<HERMES_HOME>/config.yaml`
(profile `default`) and every `profiles/*/config.yaml`, takes each platform with a home channel (`home_channel.chat_id`
in config.yaml or a non-empty `<PLATFORM>_HOME_CHANNEL` in the profile's `.env`), and files ONE card per host, profile
and platform (`--idempotency-key restart-notice-config:<host>:<profile>:<platform>`) when the flag is not false (top
level or under `extra`, read like core's `_coerce_bool`). A home channel that should keep the notices (an owner DM) is
allow-listed in `<HERMES_HOME>/restart-notice-allow.txt` as `<profile>` or `<profile>:<platform>`. An unreadable
config is reported, not skipped. `--dry-run` prints the JSON and files nothing; a clean real run prints nothing. Tests:
`tests/test_restart_notice_config_watch.py` (config.yaml and `.env` home channels flagged, explicit true flagged;
top-level/extra/string false, flow-style YAML and no home channel quiet; allow-list by profile and profile:platform;
unreadable config reported; dry-run files nothing, a real run files one keyed card; clean run silent).

### Agent probes in a person's chat (`probe_token_watch.py`, no agent, no LLM)

A fix worker proved its fix with `hermes chat --resume <David's chat> --oneshot -q "... Reply exactly ROUTE_..."`
and left the probe and its bare-token reply as the newest turns of two of his chats (self-heal agent-93a55211b1).
The user-chat-probe-guard plugin now refuses that; this catches what gets through. A hermes cron job on hermes-hub
(no-agent, hourly) runs `probe_token_watch.py`: it pulls `~/code/hermes-coach-data` and reads every host's digests
written in the last 3 days, and flags a user-facing session (desktop, cli, messaging) where a real user turn is
followed by a `Reply exactly <TOKEN>` turn, or whose `last_reply` is a bare `UPPER_token` after one. A session an agent
opened for its own test (first user turn is the probe) is not flagged. ONE card per session
(`--idempotency-key probe-token:<host>:<session>`), later evidence as a comment. `--seed` records current hits as known
(run once at install); `--dry-run --days N` prints hits and files nothing. Replay over every digest on 2026-10-30
flags exactly macbook 23ef49 and 55b17f. Tests: `tests/test_probe_token_watch.py` (incident digest and bare-token
reply flagged; worker/oneshot sources, ordinary short answers, prose "reply exactly the same", agent-opened test
sessions not flagged; one card per session, nothing on an unchanged rerun, a comment on newer evidence; dry-run files
nothing).

## Files

- `__init__.py`: the hooks (`pre_llm_call`, `post_tool_call`, `transform_tool_result`).
- `self_heal.py`: the complaint and self-admission detectors, fingerprints and shadow/live handling;
  `eval/selfheal_replay.py` replays them over a labeled set.
- `signals.py`: the machine-signal sweeper, forwarder and monitor router (stdlib, Python 3.9+).
- `agent_rules.py`: the agent-channel rules, plus the signals the user channel needs (subagents, long jobs, bug signatures).
- `core.py`: the file store under `<HERMES_HOME>/coach/` (`sessions/<id>.json`, `bugs.jsonl`, `log.jsonl`), the gate, the user-rule evaluation, the briefs (spin-out's transcript reader + aux task `coach`) and stats.
- `drafts.py`: the redacted, size/age-capped store of judged reply drafts (`drafts.jsonl`) that `reply_nudge` /
  `report_only_confirm` events link to by `draft_id`.
- `second_opinion.py`: the fix-loop review card and the unverified-diff review (settings, repo/diff detection, the
  neutral reviewer prompt); `eval/second_opinion_replay.py` counts how often each would fire over `state.db`.
- `relay_repeat.py`: the repeat-ask-while-relaying detector (a user asks again while the last reply relayed an unfinished owner), hook helper
- `stalled_goal.py`: the stalled-goal detector (a chat's delivery card idle while its graph spends runs; a human-wait ancestor frontier is `waiting_on_human`, not a takeover), hook helper
  and read-only CLI.
- `curriculum.py` + `curriculum.yaml`: the tips (loading/overlay, live triggers, spacing, adoption read).
- `off.py`: the per-rule off switch (`COACH_OFF` / `settings.off`), read at every place a rule fires.
- `dashboard/plugin_api.py`: `/state`, `/offer`, `/event`, `/restart`, `/board`, `/file-bug`, `/stats`.
- `desktop-plugins/coach/plugin.js`: the panel. It checks after each finished turn, every 60 s while a turn runs, and on screenshot sends.

The brief model is set with `auxiliary.coach.provider` / `.model` (default: the auto aux model).

## Subprocess evidence boundaries

The signal forwarder and silent-host probe accept only ASCII `host` or `user@host`
SSH destinations (letters, digits, underscores, dots and hyphens; neither component
may start with a hyphen). Options, URLs, whitespace and shell syntax are refused
before launching SSH; accepted destinations follow an explicit `--`. An invalid
forwarding destination does not advance the signal cursor. IPv6 literals and SSH
URLs are not supported by these signal transports; use a configured SSH alias.
An invalid heartbeat reach is treated as unusable, not evidence that the host is
asleep: the age-only silent-forwarder check still files a finding with a repair note.
An invalid forwarding hub reports the collected backlog without sending it.

Second-opinion diff collection passes `--no-ext-diff --no-textconv` for both its
stat and patch reads. External diff commands, `GIT_EXTERNAL_DIFF`, and textconv
drivers cannot run while collecting review evidence. This is not a sandbox for
all Git configuration: `core.fsmonitor` and attribute-selected clean/process
filters can still execute; only use this collector with trusted repositories.
`tests/test_source_review_security.py` covers
both boundaries, including inert real-SSH and real-Git marker fixtures.

## Tests

Run the full Python suite through a current Hermes core checkout (set `CORE` and
`MODS` to your checkout paths):

```bash
CORE="$HOME/.hermes/hermes-agent"
MODS="$HOME/code/hermes-mods"
(cd "$CORE" && scripts/run_tests.sh -j 2 "$MODS/plugins/coach/tests")
```

Tests clear inherited delegated-child and `HERMES_KANBAN_*` worker pins before
fixtures run, and use a temporary fallback board (without changing `HERMES_HOME`).
`test_worker_isolation.py` checks this in a subprocess with injected worker pins.
Transport subprocesses retain managed `site-packages` paths, disable lazy installs,
and still exclude worker identity and credentials; `test_transport_dependency_env.py`
checks dependency import and identity isolation. The manager acceptance fixture
checks four distinct callbacks (coach goal + compute envelope, ask-gate, and
chat-closeout), including unload/reload and dispatch-order assertions.

This uses the core's locked test dependencies and per-file isolation. Core-dependent
tests and transport children use `hermes_yaml`, the runtime parser: PyYAML stopped
being a core dependency in core commit `284dbaf537`. The Inbox action contract test
keeps its assertions unchanged and can also run without core using PyYAML:

```bash
cd plugins/coach
uv run --with pytest --with pyyaml python -m pytest -q -p no:cacheprovider tests/test_self_heal_lane.py -k do_it_is_a_resolve
PATH=~/.nvm/versions/node/v20.20.2/bin:$PATH bash tests/desktop/run.sh   # desktop flow, mocked SDK + real spin-out
# miner adoption over real data (Hermes venv has ruamel.yaml):
~/.hermes/hermes-agent/venv/bin/python ../../skills/productivity/hermes-coach/scripts/coach_mine.py --data ~/code/hermes-coach-data --top 0 --write-adoption
```


### Bounded goal evidence

`goal_evidence.py` keeps the goal judge's **32,000 serialized-character** evidence
budget. It preserves human scope, candidate text, call arguments, pair IDs and
ordering. On overflow only tool-result and recalled-memory bodies become prefix
previews, with original character count, SHA-256, omitted/retained counts and an
explicit uncertainty flag. Re-budgeting cached observations preserves the original
digest. Both direct gate input and `capture`/`observe` paths use this budget;
`observe` no longer poisons the entire capture solely for a large result.

Textual `<memory-context>` markers are not authenticated provenance. Legacy rows
containing them remain UNKNOWN, even if balanced. Native core `pre_llm_call` now
passes a canonical inbound-content snapshot anchored to the current row's message
UID. Coach consumes that snapshot through normal plugin discovery; it does not
accept history's self-declared trust labels. Final-gate capture matches that UID,
so adapter preambles and multimodal memory parts cannot become a second user turn.

For historical string rows, the native `content`/`api_content` split supplies human
scope without copying the API-only recall into user evidence. Durable recovery
checks sidecar presence in SQL rather than loading large recall bodies. Native
replay preserves literal human-authored tags in canonical content. A local-only
core marker preserves uncertainty when the legacy replay sanitizer erased content;
those rows remain UNKNOWN. Historical multimodal rows lacking a native split are
also UNKNOWN; current-turn multimodal snapshots retain the full human payload.

Authenticated literal tags reach the judge verbatim, including their restrictions,
but still cannot support an abandonment hold: the prior conservative tag veto is
retained against mistaken semantic verdicts. Oversized genuine user rows remain
UNKNOWN; restrictions are never trimmed. This is a transport-provenance bridge,
not a new authorization source, a legacy migration, or proof of semantic relevance.

Partial cited evidence cannot certify remediation, capability/authorization
boundaries, or ownership. Any omitted body also prevents an abandonment hold,
including when the verdict does not cite it: an unseen denial or missing-access
boundary could change the decision. The guard emits `omitted_boundary_evidence`
rather than relying on the semantic judge to notice that risk. This conservative
path is a safety measure, NOT a solution to original-incident recall. A digest
identifies omitted bytes but cannot establish their meaning.

Limits remain: 200 input rows, 32,000 serialized evidence characters, and UNKNOWN
when full human scope/candidate/call arguments or required metadata do not fit.
This does not remove capture/recovery lineage limits, recover image pixels, or prove
original-incident semantic acceptance. It does not execute evidence tools.

Tests: `tests/test_goal_bounded_evidence.py` covers direct long-result input,
`capture`/`observe`, pairing/duplicate rejection, JSON escaping and cumulative
budgets, repeated budgeting, memory provenance, restriction retention, and rejected
closure proofs; `tests/test_goal_disposition.py` retains the gate's existing tests.

`tests/test_goal_omission_safety.py` exercises mistaken high-confidence abandoned
verdicts with cited/uncited omitted denial and missing-access evidence, plus
human-authored balanced memory tags. `tests/test_goal_omission_turn.py` covers
those refusal paths through the real discovered complete-turn gate.

`tests/test_goal_native_provenance.py` exercises normal discovered hooks in both
registration orders, native persistence/replay, read-only scope recovery, literal
human restrictions, oversized scope, self-declared trust labels and legacy
sanitation ambiguity. `tests/test_goal_native_capture.py` exercises adapter persist
overrides and current multimodal memory injection through complete turns. Provider
and semantic judge responses are controlled; these are transport/safety contracts,
not real-model semantic acceptance or live CLI/Desktop transport acceptance.

Legacy replay uncertainty survives compaction in native display metadata; scope recovery rejects it rather than treating sanitized text as complete authorization. This is a safety control, not recovery of missing permission.


`tests/test_goal_transport_controls.py` exercises actual stdio/WebSocket interrupt RPC,
WebSocket disconnect/reconnect during a turn, fresh-process persisted fallback hydration,
and interactive CLI PTY Ctrl-C. Together with `test_goal_disposition_transport.py`, all
13 transport cases pass with isolated homes and loopback-only provider fixtures. PTY
keypresses respect the native 50ms paste debounce; no input-handler bypass is used.
These do not cover Electron, production serve auth/startup, real-model semantics or
actual-profile activation. The original private incident replay remains unresolved.


### Electron and approval consistency acceptance

`tests/test_goal_approval_consistency.py` rejects pending-approval evidence that
simultaneously claims success, a zero exit, or a successful HTTP status. Its core
recheck test proves this cannot clear a confirmed hold. Exact literal action
binding alone is not semantic proof that the action is necessary for the requested
goal. After structural validation, `goal_relevance.py` independently judges the
operation's necessity from user/evidence scope, without the main verdict. It requires
the latest real user steering and operation-source citations, finite high confidence
and a supported dependency. Unrelated, uncertain, omitted or malformed evidence
becomes UNKNOWN; it cannot clear an existing hold or authorize bypass. Initial
UNKNOWN remains fail-open. This is semantic defense in depth, not deterministic
entailment, and adds one bounded auxiliary call for a structurally valid boundary.

`test_goal_boundary_relevance.py` and `test_goal_relevance_review.py` exercise the
real core recheck, latest versus stale user citations, timeout, synthetic scope,
omission, and genuine necessary boundary controls. The opt-in
`test_goal_boundary_relevance_live.py` checks actual-model necessity judgments;
these authored cases are not a blind holdout.

`tests/test_goal_electron_acceptance.py` drives a built Electron renderer under
Linux Xvfb through its composer and actual production serve/token-auth transport.
Its six cases cover initial rejection, composer Stop, Ctrl+Enter queueing,
reconnection of the exact remote session socket, full renderer-document reload,
and simultaneous loss/replacement of all gateway sockets in the single configured
remote topology (ambient plus default-profile socket). Reload asserts a new document
identity and keeps DOM leak observation active across navigation. Each checks rejected-candidate
DOM observation and persistence, one shared session, and a second analysis-only
turn. Stop produces interrupted status; the other first turns produce unresolved
error status. The deterministic loopback model is not a live-model evaluation. Prepare a core worktree with its locked
Desktop dependencies, installed Electron binary and `npm run build --workspace
apps/desktop`; provide Node, `xvfb-run`, a C compiler and the same Python transport
dependencies used by `test_goal_serve_acceptance.py`. Run both files using that
core's `scripts/run_tests.sh`. Missing Electron prerequisites skip the optional
renderer test; a skipped run does not meet Electron acceptance.

The test seeds only sandbox-local connection settings, supplies the source Python
interpreter for ancillary local roster backends, and waits for both Backend ready
and restored remote route before submitting. `electron_loopback_fence.c` is inherited by test subprocesses to reject
non-loopback connect/sendto and signals to processes with a different HERMES_HOME.
`test_goal_electron_fence.py` verifies the foreign-process and network denials using
an owned disposable process. This is a regression-fixture guard, not a security
sandbox for hostile executables or direct syscalls. No production profile should be
used for these tests. Renderer reload is not Electron process relaunch or backend
restart. Socket-loss fault injection permits immediate reconnect; sustained network
outage, completion while offline and multiple remote gateways remain unverified.
Production activation, remote owner adapters and exact-original replay remain
separate requirements.

`test_goal_process_ownership.py` verifies that cached process handles, notify flags
and forged consumer assertions cannot certify ownership or release a prior hold.
Those conservative UNKNOWN regressions are retained. The native local adapter in
`goal_process_ownership.py` accepts only exact `{gateway,profile,process_id}` routes,
full process handles, immutable canonical message-UID/profile/session spawn bindings,
a live local pipe Popen with matching kernel identity and reader, and a fresh native
process-completion consumer receipt. It compares the latest canonical stored human
row, not command text or cached ownership assertions. Guard reads never spawn, poll,
drain, adopt, signal, repair, or write state.

The deliberately narrow supported path requires an **actually admitted process
completion within 15 seconds** on the same live TUI/serve session, profile and registry
generation, or the native push-gateway path described below. An empty poll, Kanban receipt or a live thread does not qualify. Stop,
teardown, lost/released lease, disabled notifications, retirement, stale receipts and
late pre-Stop dispatch results reject ownership. This is point-in-time continuation,
not a promise of eventual success or delivery. One-shot, other unproved consumers, detached,
retained, sandbox, PTY, systemd-wrapper, WSL, persistent and handed-off processes
remain UNKNOWN. Steering/rotation does not rebind an old process to new scope.

`test_goal_process_adapter.py` composes real native spawns/queue consumption and an
isolated canonical state DB through the public gate (the admission result is substituted
in its focused fixture). `test_goal_process_serve.py` additionally runs unpatched
production serve and token-authenticated WebSocket requests with deterministic primary
and judge replies over loopback HTTP: two real terminal spawns, exact-command fixture
approval through the native request protocol, actual completion admission, positive
ownership at the discovered coach gate, and the owned process's subsequent completion.
No production configuration or external provider is used. It does not exercise Electron
or certify other process consumers.

Process-proof race checks re-read the canonical user row and require the same
consumer receipt/revocation version after the final running-process snapshot.
Stop, a new canonical request, or changed admission evidence observed during those
reads rejects ownership. This is bounded point-in-time evidence, not an atomic
transaction across process state, SQLite and the transport, or a future-delivery
guarantee. The native batch consumer retains refused/unknown/exceptional process
completion admissions for retry rather than relying on delegation-only release.
Tests: `test_goal_process_independent_review.py` exercises native Stop, new canonical
steering, and retry after false/unknown/exceptional admission; `test_goal_process_serve.py`
exercises actual isolated serve, approval protocol, spawn and completion admission.


### Native messaging-gateway process return proof

The next supported non-TUI path is the existing native push-gateway process watcher,
not CLI one-shot or the stateless API self-post. Its proof requires a live native
watcher for the exact running process and immutable request UID/home/session/route,
plus an actual `admit_internal_event` success for a process completion within 15 seconds.
Registration, a configured watcher, an empty poll, a watch-pattern event, and a handler
that merely returns without accepting never qualify. The native source and adapter,
running gateway loop, current in-memory session route, and notification configuration
must still match at readback. Reads never drain queues, load retained jobs or repair state.

Stop and new-user ingress (including a message queued behind a busy turn) permanently
revoke old watcher proof and forget the route's old spawn bindings. This does not kill
jobs or change their normal result delivery. Late admission and delayed watcher startup
cannot resurrect pre-boundary proof. Adapter ingress is conservative: even input later
rejected by runner authorization may remove proof; it cannot grant it. The public guard
still rechecks the exact latest canonical DB row and the receipt version after its final
process snapshot. TUI receipts cannot certify a gateway routing key.

Tests: core `tests/gateway/test_process_consumer_health.py` covers real busy-queue
admission, freshness, Stop/new-user/replacement/shutdown/task loss, late results, refused
admission, exact snapshot fields, bounded locks and nonconsuming readback. Mods
`test_goal_process_gateway.py` composes the public guard with an isolated SQLite store;
its native integration starts a real child, uses the terminal helper to arm the real
watcher on the gateway loop, observes actual exit/completion batching/native admission,
and validates another still-running process. Only the external transport is a no-I/O
adapter using the production base admission/queue. No model or external Telegram service
is exercised. Positive coverage is default-profile Linux native local pipe processes;
named-profile/multiplex transports are not certified by these tests. Cross-profile,
cross-gateway, recovered/adopted/detached, PTY, sandbox and wrapper paths remain unproved.


### Held rechecks and current verification scope

`tests/test_goal_run23_review.py` covers configuration loss/invalidity and explicit
off/shadow transitions after a confirmed hold through complete scripted agent turns,
including streamed-text exclusion, incomplete status, and Stop precedence. Fresh
off/missing/invalid configuration remains default-off; shadow remains non-enforcing.
The same suite rejects successful URL readbacks predating newer human steering,
then accepts a fresh post-steering readback through the native pending-recheck gate.
This conservative verification epoch does not infer whether older results remain
semantically applicable. Kanban current-scope reads reject queued UI receipts;
a later genuine canonical user row is a separate positive control.
`test_goal_queue_owner_acceptance.py` additionally connects native busy acceptance,
queue draining and adopt/stage/flush persistence to the public owner guard and real
scoped consumer health. Its five cases cover matching, mismatching, newer-request,
Stop and consumer-loss boundaries. The worker launch is replaced with the existing
native turn-body fixture: this is in-process integration, not a complete agent or
serve/WebSocket ownership turn. All fixtures use isolated state and no live repairs.

Native mid-turn steering now carries a process-local core attestation: the guard
uses the original human text only when identity and content still match. Arbitrary
display rows and marker-shaped text cannot mint this proof. Observed tool results
retain their captured payloads but are ordered at their live suffix positions;
duplicate, reordered or incomplete observed suffixes fail unavailable rather than
guessing freshness. `test_goal_run24_review.py` exercises native steering injection,
capture/observe and pending evaluation with stale/fresh verification, repeated
steering and spoofed tails. Core `test_steering_provenance.py` covers identity
binding, copying, wire stripping and suffix preservation. These are native seam
tests, not whole-transport steering acceptance. The attestation is not historical
authentication after restart. Native whole-turn in-place/rotated compaction now persists accepted steering before summarization. A bounded profile-qualified scan treats a lost live attestation (including archived steering) as UNKNOWN, not permission; pending holds cannot clear even with a fresh readback while scope is missing. `test_goal_steering_retention.py` exercises actual AIAgent turns and SessionDB compaction with scripted model/judge/summarizer boundaries, plus cold-history loss detection. Core `test_steering_compaction_retention.py` covers failed/missing storage and duplicate-free flushing. Hook registration is fixture-wired; provider-owned compaction and real transport restart retention remain unverified.


### Native HTTP-availability remediation (bounded acceptance)

For a literal user request `Restore HTTP 2xx at <URL>.`, the read-only validator also
accepts a paired foreground native `terminal` result from this canonical shell-quoted
argv (use `shlex.join` to quote the URL and arguments):

```
/usr/bin/curl -q --noproxy '*' --path-as-is --max-time 5 --silent --show-error --output /dev/null --write-out '%{http_code}' -- <URL>
```

The call must set `http_readback=true`. This requires the matching core producer:
Linux **local** foreground only, validated before acquiring a shell environment. After
ordinary pre-exec and approval guards it directly executes the fixed argv with no shell,
no startup/snapshot, and an explicit clean child environment (no inherited loader,
function, proxy or curl-config overrides). It emits the outer
`execution="local-http-readback-v1"` field; this is native producer metadata, never
parsed from command output or supplied by the judge. Ordinary shell execution remains
unchanged but **cannot certify remediation**, even when its exact curl command prints 200.
Older cores and unsupported backends/environments remain UNKNOWN, never host-local fallback.
The actual terminal envelope must also have integer `exit_code=0`, no error/pending
approval or background session, and output consisting only of a 2xx HTTP status.
The command does not follow redirects, use proxies, or print page content as status.
The native producer rejects curl URL globbing, credentials and fragments, bounds curl
to five seconds (outer wait at most six seconds or the requested shorter timeout),
and kills/reaps on Stop/timeout without success provenance. Trust assumes the native
runtime, OS/system executable and trust store are intact; this is not cryptographic
host attestation or protection from privileged binary/network compromise.
No shell suffixes/substitutions or arbitrary
successful commands qualify. This is HTTP availability, **not** proof of transactions,
content correctness or arbitrary natural-language repair goals. Other native shapes and
broader goals remain UNKNOWN; missing curl is not remediation. No command runs in the hook.
Later user steering or a later supported same-target readback invalidates the citation.

`tests/test_goal_native_remediation.py` drives complete held AIAgent text stops using the
real executor/registered terminal and private exact-command approvals against a disposable
loopback app. It proves a native repair changes the requested path from 503 to 200 and
clears the hold, while an ineffective repair/continued 503, an unrelated 200 path, stale
pre-steering success and Stop do not. Separate parser/envelope controls reject redirects,
shell wrappers, failures, broader goals and later failures. The native shell-function
regression rejects an actual uncontacted-app 200; opt-in readbacks still contact the
app despite configured startup functions, inherited function/startup/loader/proxy
variables, curl config and an existing shell snapshot. Core
`tests/tools/test_terminal_http_readback.py` exercises real user-deny preservation,
unsupported remote/background/PTY/timeout-promotion/command/glob rejection, and
active request Stop/timeout. All HTTP servers are disposable loopback fixtures.
Primary/judge answers and hook
wiring are fixture-controlled; HTTP/terminal results and repair are real. This is not
live-model, production or activation acceptance, and does not close the original-incident
or remote-ownership release gates.


### Bounded native inline images (experimental)

The goal gate preserves authenticated native user content unchanged in its capture
and proof evidence. `goal_images.py` supplies a separate text-budget projection
(shared by scope recovery, rotated capture, observation, and evidence budgeting):
attachment indices and SHA-256 identities replace image bytes only in the JSON
text projection. The auxiliary receives the original ordered `image_url` blocks,
not base64 embedded in JSON text. Full user text and literal tags remain intact;
screenshots never confer authority. Native text-only Stop alongside an image
still vetoes abandonment.

The deliberately narrow supported format is static 8-bit non-interlaced PNG
(grayscale, RGB, grayscale-alpha, RGBA), including bounded screenshot metadata
(iCCP, cICP, eXIf, pHYs, iTXt and iDOT) preserved byte-for-byte. CRC,
header, exact bounded zlib output and scanline filter checks reject malformed
payloads. Budgets: four images, 4 MiB decoded bytes per image / 8 MiB aggregate,
4 million pixels per image / 8 million aggregate, 1024 PNG chunks, 200 content
parts per native user row. Existing 200-row / 32k text limits remain; images do
not spend that text budget. Metadata has a 1 MiB aggregate expanded/raw budget;
compressed profiles/text are bounded before decoding. Other formats, unsupported
ancillary chunks, animation, remote
or file URLs, historical list content (even self-labelled with a sidecar), and
unknown blocks remain UNKNOWN. No image fetching or historical reconstruction.

A vision verdict is accepted only if the auxiliary's reported final provider/model
has positively known vision capability. Main-model defaults and provider aliases
are not borrowed for auxiliary capability checks. Unsupported/missing route metadata or
provider errors remain UNKNOWN. This capability check occurs after the auxiliary
call, to validate the final route including fallback; it does not certify an
actual provider's image interpretation. Tests are offline, not live-model semantic
validation: `tests/test_goal_native_multimodal.py` covers native full-loop delivery,
exact bytes/order/text/provenance preservation, limits, unsupported inputs/routes,
literal restrictions and explicit host Stop. Original historical incident
prevention and live transport/model behavior remain separate acceptance gates.
