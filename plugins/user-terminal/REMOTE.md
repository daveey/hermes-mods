# run_in_user_terminal from a gateway with no screen

## Behavior

On a Linux/cloud gateway (no `osascript`, no cmux) `run_in_user_terminal` is still registered with the same
schema. Calling it opens the usual window on the owner's Mac, runs the command there (right away by default; after `y` when
`user_terminal.confirm` is `remote` or `all`), and
returns status / exit code / output to the remote agent, with the same `pending` + `job_id` resume semantics.

Invariants (each has a test in `tests/test_remote_*.py` or `../session-mentions/tests/user-terminal.test.mjs`):

1. With `user_terminal.confirm: remote|all`, nothing runs without the owner typing `y` in the Mac window
   (default `off`: it runs at once, by the owner's choice). The relayed path only ever calls
   `create_job` + `open_window`; `runner.sh` declines on Enter / `n`.
2. Only the owner's own sessions may call it: every identity the turn has (`HERMES_PLATFORM`,
   session platform/source, the session row's `source`) must be one of `desktop`, `api_server`, `tui`, `cli`,
   `local`. Slack (a shared bot such as a team profile), other messaging platforms, cron and "unknown" are refused
   with a message telling the agent to say it needs the owner, not to hand the command over. The Desktop courier
   checks it a second time.
3. The window says where the request came from: `From another machine: Gateway <gw> · profile <p> · session <id>
   ("<title>")`, and the window title is `Hermes (<gw>/<p>) wants to run a command`. The gateway name is the
   courier's own name for the connection it drained, not a value the remote agent chose. Control characters in the
   command, reason, cwd and origin are shown as `^[`-style text, so a relayed command cannot redraw the window.
   The refusal is by surface, not by person, and stays for the owner's own Slack DM too (arbitrary shell still needs
   the y-window). For that one case, detected from Slack-verified session fields (`owner.slack_user_ids` +
   DM), the refusal text changes: it tells the agent to call `mac_ops_handoff`, which passes a machine problem to
   the owner-only `mac-ops` profile (plugins `slack-workspace` `ownerops.py` + `mac-ops`), and never to hand over
   commands, paste-it steps or keyboard shortcuts. Channels and other users get the old text. Test:
   `test_owner_dm_refusal_routes_to_ops_not_paste_it`.
4. No Desktop courier for that Mac online -> the tool errors at once (no outbox write). A live courier that does
   not claim the request within 15 s -> error and the request is withdrawn.
5. A loaded Mac must not read as "no Desktop connected" or fail the run on one stall
   (`../session-mentions/tests/courier-liveness.test.mjs`). The courier drains each gateway on its own (a stalled
   backend can't hold the others back). Its error backoff (5 s) plus the drain timeout and the tick interval stays
   under `COURIER_FRESH_S` (20 s). A failure in the Desktop's gateway-ticket step comes before the request is sent,
   so it is retried for up to 25 s. A failure after sending (`Timed out connecting…` on `start`) is never retried,
   so nothing can run twice. The result POST back to the gateway is retried, because it is keyed by request id.
6. A relayed command is never started under a second request identity, and its outcome is never reported as "unknown".
   A courier opting into `replay_user_terminal=1` may recover an unanswered START claim on its next drain for
   60 seconds after the original claim (not extended by replay). This covers a renderer restart after pickup.
   The same gateway/request ID reaches the Mac's locked idempotent `/start`, which returns the existing job
   rather than opening another window. In-flight requests are folded within a renderer. Once a result is
   recorded, the persisted claim is marked even if the gateway consumes its result file. Legacy couriers,
   sends, Enter, withdrawals and status polls are never replayed. Claims older than 60 seconds stay lost;
   no command is queued indefinitely after a crash. Tests: `test_terminal_claim_replay.py` and
   `terminal-claim-replay.test.mjs` in session-mentions.
   Existing result-recovery coverage:
   (`test_reconnect_running_job_polls_pending_then_real_result`, `test_unanswered_start_is_never_sent_twice`,
   `test_record_really_lost_says_result_lost_not_unknown_job_id`, `test_lost_job_id_is_found_by_its_request_id`):
   - The gateway records every start in `<root>/cache/user-terminal-relayed/<request id>.json` before sending it
     (request id, the Mac's job_id once it answers, session, hash of command + cwd).
   - The courier passes its request id to the Mac (`origin.request_id`), so the Mac's `/status` finds a job by
     job_id or by request id, and a retried `/start` of the same request returns the existing job.
   - A resume while the Mac's Desktop is away (restarting, updating, asleep), or a status poll nobody claims,
     returns `ok: true, status: pending, courier: offline`: the job and its window live on the Mac.
   - The same command (same cwd) from the same session while an earlier start is still open (its final status
     was never read) polls that start (`not_resent: true`) instead of opening a second window.
   - A poll for a job the Mac has no record of says `result lost: … The command may have run. Do not resend
     it; verify by its side effect`, never `unknown job_id`.

- Withdrawal (`action: withdraw`, job_id = the request id or the Mac's job_id; t_01a1d47bf0506084). Tests:
  `test_withdraw_unclaimed_relayed_request_and_the_reconnecting_mac_never_opens_it`,
  `test_hub_claim_and_withdraw_race_exactly_one_wins`, `test_mac_start_and_withdraw_of_one_request_exactly_one_wins`,
  `test_claimed_then_mac_offline_withdraw_is_queued_and_applied_on_reconnect`,
  `test_withdraw_claimed_running_job_through_a_live_courier`, `test_withdraw_through_an_old_mac_says_nothing_was_withdrawn`,
  `../session-mentions/tests/user-terminal.test.mjs` ("withdraw: ..."):
  - Still in the gateway's outbox (unclaimed): the gateway takes it back with `os.replace` (the plugin's self-contained `_take_back` rename-and-unlink protocol; an `unlink` racing the claim can also succeed on APFS). A start call still waiting on that request answers `status: withdrawn` (`test_start_withdrawn_while_waiting_for_pickup_answers_withdrawn_and_keeps_the_withdrawal`). The courier's claim is `os.replace` of that
    same file, so exactly one wins; a Mac that reconnects never sees it. Ledger `withdrawn`, result `ok`,
    `status: withdrawn`; a later poll by that id reads `withdrawn` without a courier.
  - Already claimed: the withdrawal goes to the Mac as a `user_terminal` request with `args.withdraw_request`;
    the courier sends it to the Mac's own `POST /start` with `origin.withdraw` (so a backend whose routes were
    mounted earlier serves it) and an empty command (so an older Mac module refuses it and opens nothing: the
    gateway then answers `mac_too_old`, nothing withdrawn). On the Mac, `withdraw_relayed` takes the lock
    `start_relayed` holds while it checks and creates the job: no job yet -> a tombstone per (gateway, request),
    and a later start of that request is refused before any job or window; a job -> `withdraw_job` (marker,
    final gate, command group killed). The answer names the job and its Mac job dir.
  - Courier away or not picking up: the withdrawal is queued in the outbox for 1 h (`WITHDRAW_QUEUE_S`, the
    outbox sweep's limit), `status: withdraw_queued`. A Desktop that quit while holding a claimed request already
    dropped it: claimed requests are never delivered again.
  - Pending-job timeouts are unchanged: the Mac's watchdog still withdraws after `user_terminal.max_wait_minutes`
    and marks a job whose window died `abandoned`; the remote card's board is not read from the Mac.

- Focus (`action: focus`, job_id; agent-c92065f334). A window is activated once, when it opens; a job can wait up
  to `max_wait_minutes`, so the user often can't find it later. Focus raises that exact window: the Mac finds
  the runner's tty (`JOB/runners`) and selects the iTerm session or Terminal tab on it, then activates the app
  (`focus_window`). Nothing starts, answers or withdraws. Relayed, it rides `/start` with `origin.focus` (like
  withdraw), and the Mac's answer carries `focus: true`. A courier or Mac from before focus answers without it,
  and the gateway then says to update that Mac, never "focused". Every pending note tells the agent to use focus
  rather than send a link. Tests: `test_focus_*`, `test_pending_note_tells_the_agent_to_focus_not_send_a_link`,
  `../session-mentions/tests/user-terminal.test.mjs` ("focus: ...").
- Enter (`action: enter`, job_id; agent-7e5ac22ea5). Owner flows gate browser steps with `read` ("... then press
  Enter here."), but the user answers in chat ("done"), which the window never hears. Enter presses Return once in
  that exact window (same runner-tty match as focus; iTerm `write text ""`, Terminal `do script "" in t`). It types
  no text and acts only while the command is `running` and its last output line asks for Enter/Return
  (`_ENTER_PROMPT`); the run/decline step, password prompts and y/N questions are refused (`press_enter`).
  Relayed, it rides `/start` with `origin.enter`; only an answer carrying `enter: true` is reported pressed, so an
  old courier or Mac yields "update hermes-mods", never a false press. Pending notes and the schema tell the agent
  to use it instead of asking the user to press Enter. Tests: `tests/test_enter_contracts.py`,
  `../session-mentions/tests/user-terminal.test.mjs` ("enter: ...").

## How it works

```
remote agent ── run_in_user_terminal ──> <root>/session_mentions/outbox/<id>.json   {action: user_terminal, route: <mac>}
Mac Desktop courier (session-mentions plugin.js) drains it (only the courier whose device == route may claim)
   └─> its OWN backend: POST /api/plugins/user-terminal/start  {command, reason, cwd, origin}
                        GET  /api/plugins/user-terminal/status/<job>?gateway=<gw>&wait_s<=25
   └─> POST result back to the remote gateway's /api/plugins/session-mentions/result
remote agent polls results/<id>.json; one start request, then status requests of ≤20 s until done or wait_s.
```

- Target Mac: config `user_terminal.device` (or env `HERMES_USER_TERMINAL_DEVICE`): the Mac's
  `session_mentions.device_name` or any alias (hostname). Unset -> the only live courier; several -> error asking to
  set it.
- A relayed job is readable only with the gateway name that started it, and local (non-relayed) jobs never.
- The Mac's backend mounts the new `dashboard/` routes on first request (hot mount) on a fork core; an older core
  needs one backend restart.

## Setup on a gateway

1. Install + enable `user-terminal` (and `session-mentions`, whose dashboard holds the outbox) on the gateway, and in
   every profile that should have the tool (`plugins.enabled`, plus the `user_terminal` toolset in that profile's
   `platform_toolsets` for the platforms its owner chats on).
2. `hermes config set user_terminal.device <mac device name>` (root, and each such profile).
3. The Mac runs Hermes Desktop with the session-mentions desktop plugin, connected to that gateway.

## Tests

```
cd plugins/user-terminal && uv run --with pytest --with fastapi --with httpx python -m pytest -q -p no:cacheprovider tests/test_remote_relay.py tests/test_remote_withdrawal.py
cd plugins/slack-workspace && uv run --with pytest python -m pytest -q -p no:cacheprovider tests_ownerops.py
cd plugins/mac-ops && uv run --with pytest python -m pytest -q -p no:cacheprovider tests_mac_ops.py
cd plugins/session-mentions && node --test --test-reporter=tap tests/user-terminal.test.mjs tests/courier-liveness.test.mjs
```

## Why (five whys)

```
Problem: a team bot (profile alpha on a cloud gateway) told the owner to run `token_broker_client.py revoke`
  himself and to put a Slack token into AWS Secrets Manager by hand, because its sandbox has no AWS.
Why 1: the bot had no way to run a command on the owner's Mac (AWS SSO, gh, keychain live there).
Why 2: run_in_user_terminal, the confirm-gated way to do exactly that, was not registered on the gateway
  — register() returned early when there is no osascript/cmux (user-terminal/__init__.py:334).
Why 3: the tool assumed the agent runs on the machine whose screen shows the window; nothing carried a
  job from a screenless gateway to the owner's Mac, although the session-mentions courier already
  relays requests between gateways and the owner's Desktop.
Root (happened): no remote transport for owner-confirmed commands; the fallback was "paste this yourself".
Root (not caught): nothing flagged a remote agent handing commands to the owner; the "Commands That Need Me"
  rule existed only in the Mac's AGENTS.md, not in the cloud bot's instructions.
Recurrence: same shape as the sudo "use SUDO_PASSWORD" steer that transform_terminal_output already fixes
  locally: the agent falls back to handing over the command when the tool is missing.
Countermeasures:
- symptom: remote mode of run_in_user_terminal via the courier — proof: test_round_trip_remote_to_mac_and_back.
- root: owner-only gate, origin shown in the window, immediate error without a courier — proof: test_owner_gate,
  test_window_shows_origin_and_neutralises_escapes, test_no_courier_errors_immediately.
- detection: the bot's SOUL/instructions carry the "owner-only or Mac-only commands go through
  run_in_user_terminal, never 'run this yourself'" rule.
```

### Why the relayed job record looked lost (2026-11-13, t_01a1d40fc0dda5c3)

```
Problem: hub session 20261111_200009_edbe39 polled a relayed Terraform apply with job_id 684589fa… and got
  "unknown job_id"; the real result (ran, exit 0, 07:57:50Z) never came back, and the reply read as "never ran".
Why 1: 684589fa… was the courier request id (session_mentions/claimed/<id>.json), not a Mac job id
  (YYYYmmdd-HHMMSS-xxxxxx). The Mac's job 20261112-230727-c18e35 (origin hub-ec2, that session) existed the whole
  time; relayed_status only matched job dir names.
Why 2: the agent no longer had the real job_id. The tool had returned {"error": "interrupted",
  "job_id": "20261112-230727-c18e35"} at 07:08:32Z (hub agent.log), but the transcript holds
  "[interrupted by Hermes update at 07:08:31Z: re-run if still needed]".
Why 3: core's mid-tool update cancel (agent/update_pause_cancel.committed) stamps that text over every
  cancelled call's real result; only a terminal job handed to the background keeps its own.
Root (happened): a tool result's resume handle is discarded by the update-pause cancel, and nothing on the
  gateway kept the request -> job mapping, so the only id left was the courier request id.
Root (not caught): "unknown job_id" is the same text for "never existed" and "record exists, wrong id", and no
  test covered a cancelled or reconnecting relay.
Not the cause: the Desktop restart (quit 23:09 local, back 23:45; the job dir and its detached watchdog
  survived) or the courier reconnect; the hub never stores job records.
Countermeasures: invariant 6 above (ledger, request-id lookup, offline = pending, no resend, "result lost");
  core: keep a cancelled call's own result next to the stamp (follow-up card from t_01a1d40fc0dda5c3).
```

### Why a superseded relayed apply could not be taken back (2026-11-13, t_01a1d47bf0506084)

```
Problem: hub session 20261111_200009_edbe39 superseded relay request e2aafe9a… (a Terraform plan+apply of the
  hermes-worker-asg launch template at d517a63aa1) and `action: withdraw` answered "withdraw is not available
  for a job relayed to the owner's Mac". Running it after the newer cce3417 apply would roll the template back.
Why 1: the MacBook's courier claimed it at 09:50:45Z (session_mentions/claimed/), the tool call was interrupted
  at 09:51:13Z, and the Desktop quit at 09:52:26Z before /start created a Mac job; the ledger stayed `sent`.
Why 2: handle_remote refused every withdraw; the only stop was the Mac's watchdog (max_wait) on a job, and here
  there was no job and no reachable Mac to ask.
Why 3: relayed withdrawal had never been designed: the outbox had cancel() (unclaimed only) but no caller, and
  the Mac had no record of "this request was taken back" for a start arriving later.
Root (happened): an owner chat can queue a request to a Mac but not take it back.
Root (not caught): withdraw was tested only for local and claimed jobs; nothing covered "relayed, then
  superseded, before the Mac reconnects". The new race test also found claim_pending crashing when a request is
  unlinked between its listing and its sort (relay_files `_mtime`).
Countermeasures: the Withdrawal invariant above (outbox unlink vs claim, Mac tombstone under the start lock,
  queued withdrawal for an offline courier) with its tests.
```
