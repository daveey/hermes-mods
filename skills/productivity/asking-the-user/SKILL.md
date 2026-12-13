---
name: asking-the-user
description: "Use when user must act: sudo, sign-in, Inbox, a Mac screen."
triggers:
  asks:
    - "I need you to sign in to this site"
    - "can you click Allow on the mini"
    - "this command needs my sudo password"
  not_for: "a decision filed as a Kanban card (use kanban-orchestrator); driving a page yourself (use the browser tools)"
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [user, handoff, terminal, chrome, screen-sharing, inbox, approval]
    related_skills: [kanban-orchestrator, computer-use]
---

# Handing a step to the user: terminal, Chrome, another Mac, the Inbox

The one-line rules stay in the user's `~/AGENTS.md` ("Commands That Need Me", "Proposing Work (Inbox)"). This
skill is how to carry them out. A decision or approval that should wait on the board is a blocked Kanban card
(`kanban-orchestrator`, "Card mechanics for this user"), not anything here: follow `auto-vetter`.

**Look first:** check supported credentials and authenticated sessions before handing over a step. If live state
contradicts an approved plan, use commit history and `cross_task`/`cross_session` to recover the newer setup's
owner and actual user decision before offering choices: another session may already have resolved the premise.
Do not infer personal execution or authorization from an SSO identity alone. Record the superseding decision on
the existing owners and resume replanning; do not mechanically refresh/apply an obsolete plan or undo newer work.
Before filing an `action_request` for a card's ask, read the card's newest comments for a request id another chat
already published, and the card's named sole owner chat: if either exists, don't file a second one. A named owner
chat counts only if it has had a turn since the ask was filed; a chat with no turn since (reaped, closed) cannot run
the step, so the live owner chat that got the notice runs it itself and comments the result on the card, instead of
deferring to it. A card's action never needs a chat id: the canonical owner-terminal action ("From your own Hermes
chat open the owner-terminal flow for task <id>") puts chat refs in scope (ask-gate refuses one in the action). Duplicates
split the user's answer, and the copy not consumed sits stale in For-you. Withdraw yours as soon as the card shows
the ask was answered elsewhere or the card left `blocked`. If an open ask in this chat's name looks unfamiliar, query
Aurora Control Plane (`GET $HERMES_AURORA_CP_URL/v1/asks?session_id=<session>`) or `hermes sessions outcome <session> --refresh --json`
for the request metadata and note when it was filed, then grep `agent.log` at that minute for `origin=background_review`:
a background-review fork's closing text, which the user never saw, can leave an unintended ask. Check these before
grepping plugin code or transcripts; withdraw the ask unless this chat really needs it. A `session_outcome` wait (or done)
never retires an open request: `hermes sessions outcome <session> --refresh --json` keeps deriving `decision` from it.
Withdraw it with `action_request {"withdraw": ...}`, then rerun that command to confirm. Say an ask is withdrawn only
once the withdraw result reads `withdrawn`; `withdraw.requestId` needs the full UUID (an 8-char prefix returns 404 "Unknown request").
Every `action_request` / `session_outcome(kind=decide)` call opens a For-you request, so publish only a current ask, and only once.
Never wrap a status headline or summary that asks nothing: it opens a request with nothing to answer, which reads as a
duplicate of the real ask until withdrawn. Never publish a duplicate `action_request` for an ask already open in Aurora CP.
When revising a request (reuse `requestId` + `expectedRevision`), resend its existing `aliases` unchanged: the
`kanban` ref of a `decisionCard` request (else 422 "must retain exact producer card aliases") or the origin ref
of a session decision (else 422 "Replacement must preserve aliases"); `aliases: []` is refused. Keep
`scope.sourceRefs` too (dropping it gives 422 "Invalid object fields"). To upgrade a `session_outcome` decide tile into
a plan approval, revise it this way rather than publishing a second request. Before saying nothing waits on the user, read the canonical list in full: when the injected
note says it was truncated, parse the saved file it names, because the head/tail preview can hide an open request.
Also list the blocked cards linked to this chat: ask-gate refuses the claim while any is blocked on the user. Answer
each one the user's standing approvals cover yourself (comment the decision, unblock, read back) instead of
reporting it as theirs.
Never tell the user a choice tile "is in your panel" simply because `action_request` or `/v1/asks` returned 200: a blocked card's ask projects only after the session-panel/Aurora feed refreshes and Desktop renders it. Say it will appear there; claim visible only after a read-only renderer check, or after the user's click is recorded. Publish acceptance fixtures (test tiles) from a disposable scratch chat, never a persistent one.
When told “do it yourself,” remove discretionary blockers, not identity or explicit-deny boundaries. For an
ambiguous acceptance tolerance, test a stricter sufficient bound without redefining the requirement to fit results.

## Confirming a plan: one click, not a typed reply

When only yes/go confirmation remains and no standing approval covers the plan, publish `action_request` with kind `approval`,
the **full exact plan** in `scope.markdown`, `scope.complete: true`, and choices
`{id: "go", label: "Go", effect: "approve"}` and
`{id: "change-plan", label: "Change plan", effect: "revise"}`.
Include all limits, exclusions and expected outcomes. Go approves only that frozen
revision; Change plan grants no execution permission. One go covers the whole plan;
never ask for it again. Never ask the user to type “say go”: if you omit `action_request` with a frozen plan, a
`session_outcome(kind=decide)` choice is no approval substitute. Do not open a duplicate ask after publishing
`action_request`. If a plan is missing, supply it yourself before asking. The runtime same-message recovery is a backstop, not the
publication contract. A runtime notice asking you to publish a draft's plan does not
check standing approvals. When one covers the plan, do the work instead: a request you
publish and then withdraw has already reached the user's For-you queue.

## Physical and sign-in asks

Before filing a physical/on-device/sign-in ask, read `references/physical-asks.md`: search all boards and
relevant gateways for the same device + evidence, reuse its owner, and require `resolved_check` for readable
build/file/waiter prerequisites. Expired flows wake their owner to refresh the same ask, never imply consent.
A console-only step behind the user's own re-auth (password, passkey, emailed sudo code), such as editing a GitHub
App's permissions or creating an App (no REST API: the manifest flow needs a browser), goes to the user as direct
URLs with the exact field values to set in their own browser. Verify the result through the API afterwards. Do not
drive the auth flow in an agent-held pane or tab: they have to authenticate in person regardless, and the user
prefers one link list to a series of half-automated retries.
A report relaying another surface's ask is status, not a new request: name its owning card/surface and do not
republish it as an imperative, action_request or For-you choice in the reporting chat.
A future or conditional step ("when the build is ready you'll get one ask: ...") is a plain sentence, never an
`action_request` or `session_outcome(kind=decide)` ask: opening an ask early lands it in For-you before the prerequisite
is ready, so the user answers "Done" early or asks what there is to test. File the ask only once its prerequisite is
verifiably in place. If an early one is already open, withdraw it.

## Commands that need the user

- Never ask the user to run a shell command themselves: no "run this in your terminal" text and no copy-paste
  instructions. When a command needs them (sudo/password, an interactive login or OAuth, a TTY prompt, their
  terminal's macOS permissions, or anything you won't run unattended), call `run_in_user_terminal`. It opens a
  terminal window and runs the command; do not assume a separate confirmation gate. Read the returned status, exit code and output.
- For an approved owner-chat-only handoff, read the recipe, pins and latest receipts, then establish one operator
  before `run_in_user_terminal`. If coordination is queued or unanswered, read the target transcript AND the actual
  unit/process, invocation receipt and log: another chat may have launched before replying. An active invocation
  takes precedence over missing acknowledgment; do not duplicate it. When a live process's launcher is disputed,
  `chat_history_lookup` the helper name for its job_id and poll it: that binds custody, and an earlier denial proves nothing. For an apply, also inspect the lock holder
  (`fuser <lock>`); preserve worker markers and guards.
  Return verified results to the existing card rather than asking the user to relay them. When a card blocks on
  "from your own Hermes chat open the owner-terminal flow" and this chat IS the user's Desktop chat, the launch is
  yours: run the reviewed recipe through `run_in_user_terminal`, comment the job id and log path, and unblock the
  card; don't relay the ask. Re-read the job's log tail, then post both in one command (`test -s <note> &&
  hermes kanban comment <id> -- "$(cat <note>)" && hermes kanban unblock <id>`): a worker picks the unblocked card
  up within a minute, so an unblock that outlives a failed comment starts it without the job id, and a note
  drafted before a failed post can call a check running after it passed.
  "Approved, unblock" on such a card means run it, then unblock: unblocking alone runs
  nothing (no worker can), and the user-terminal plugin adds `next_step` to that `kanban_unblock` result until a
  ran job or a job-id comment exists after the block. Before extending a bounded service hold, exercise the current updater's read-only
  readiness predicate against the proposed stopped state: a longer hold cannot fix a guard that rejects deliberately
  stopped services. Re-review changed timing and guard compatibility rather than treating duration as the only defect.
  Report the script deadline separately from the service timeout and cleanup allowance; none alone proves restoration.
- Before filing an approval whose limits enumerate targets (machines, origins, repos), run the read-only discovery
  step (a migration's `prepare`, a dry run) first and copy its exact list into the limits: a guessed list that
  discovery later widens forces a stop and a second approval round. If it widens anyway, stop before any write, record
  the `applied` receipt as partial (what ran, what didn't), and file one new request naming the extra targets.
  Never bind that new request to reusing the earlier snapshot of live state ("no re-run of prepare"): a snapshot-CAS
  apply refuses once any row changed, and on a live queue it goes stale within minutes. Scope it as a fresh capture
  immediately followed by apply, and first check (code or runbook) whether apply tolerates ordinary churn; if it
  doesn't, fix the tool before asking.
- An approval is not used up by a refusal before any write. Write retry terms into its limits ("a refusal before
  anything changes doesn't use this approval up: I fix the cause and rerun under it"), never "no rerun without
  asking you". New paths, checkouts, file hashes or launchers are execution details, not a new decision: when the
  run stops before writing, fix it and rerun under the approval David gave, and tell him so in one line. Ask again
  only when a permission limit widens (more targets, data or spend), and name it in a scope line
  `New since your approval: <limit key>: <what widened>`. ask-gate enforces both (`approval_single_use`,
  `approval_reuse` in `plugins/ask-gate/approval_reuse.py`).
- A single-attempt (latched) root runner spends its latch on a preflight refusal, and each refusal costs a fix,
  re-review and relaunch. Before launching, check its review exercised the read-only preflight predicates against
  LIVE state, not fixtures (owner/mode of every file it reads, emptiness or row-state checks on live tables); if
  not, run the ones that need no root yourself, or send it back. Fixture tests pass on a root-owned file or empty
  table the live host doesn't have. After a refusal, read live state back, comment "latch spent, nothing changed,
  approval not consumed" plus the cause, and require a new runner with a new latch and staging directory.
- Owner-route runs to a pool worker: rebuilds can lose the workspace; legacy/unprovisioned slots may change host keys. Receipt-v3 slots retain their provisioned ed25519 key.
  Before launching, re-stage the inputs from the durable hub package and re-hash them on the worker.
  If the Mac refuses with a host-key mismatch, read the worker's `/etc/ssh/ssh_host_ed25519_key.pub` over
  `hub-worker-exec` (SSM, a separate trusted path). Then, in the same window, run
  `ssh-keygen -R <host>`, append that key to `~/.ssh/known_hosts`, and use `ssh -o StrictHostKeyChecking=yes`.
  Never pass `StrictHostKeyChecking=no` or `accept-new`: that blindly trusts whatever host answers.
- A "worker exited unexpectedly" notice on a card with an owner-terminal step is often a finished handoff whose
  block was refused: read the card's newest comments and the newest evidence `HANDOFF.md` before treating it as a
  crash. A runner that is ready, reviewed and unlaunched is yours to launch that turn.
- Serialize owner-context tests with a unique log directory per attempt; if two chats overwrote shared output,
  count the retained coherent logs as one proof and don't rerun just to recreate them.
- `run_in_user_terminal` returning `ok:false` with "`<device>` claimed the request but sent no answer in time" is still
  pending, not failed: call it again with only the `job_id` it returned (the request id) and a wait; never resend
  the command, which would run it twice.
- Recover by `job_id` before resending. Lost/expired SSH jobs require BOTH remote process/write checks and
  launching-Mac process/queued-record checks: remote absence cannot exclude a locally pending invocation.
  Bound searches to `cache/user-terminal`, `cache/user-terminal-relayed` and `session_mentions` under `~/.hermes`;
  match job/recipe, read status/final receipts, and record both gates before retrying. Whole-home scans can time out.
  When David cannot see the terminal, focus the exact job rather than repeat the ask. If focus reports an
  ended/withdrawn job, read its final output: expiry at a pre-write approval prompt is different from partial
  execution. If the step remains needed and nonexecution is confirmed, first re-read the coordinating owner's newest
  comments and messages: a "status-only" or "do not relaunch" instruction there limits you to recording the receipt,
  because a relaunch it didn't sanction becomes a disputed second invocation. Otherwise reopen the guarded recipe,
  focus the new window, and record the replacement job id on the SAME owning card. A window parked at a
  sudo or keychain prompt expires as WITHDRAWN after `user_terminal.max_wait_minutes`. Tell the user which password
  goes in which window in the same turn you launch it, not later. When only recovering an expired window for
  an unchanged ask, reuse its approval card; a request to show the window grants no execution consent. This
  prevents a persistent blocked card from pointing to an expired terminal that no longer exists.
- `run_in_user_terminal` refusing with "`<mac>` has no Hermes Desktop connected to this gateway right now (live
  Desktops: ...)" means that Mac is asleep or offline (confirm: `tailnet_exec` to it times out). Don't re-call it
  each turn: file one blocked `physical` card ("wake the Mac with Hermes Desktop running") whose `resolved_check`
  probes the Mac's tailnet ssh port. When the probe passes the card turns `ready` and would queue for a worker with
  nothing to do: archive it and run the step yourself in that turn. The probe must exit exactly 0 or 1:
  `timeout 8 bash -c '</dev/tcp/<tailnet ip>/22' 2>/dev/null && exit 0 || exit 1`. A bare `timeout` exits 124
  while the Mac is down, and the create is refused `resolved_check_broken`.
- A hub `systemctl --user start|stop` of a gateway unit from the chat's own terminal is refused by the gateway
  self-stop guard; put it in the same `ssh -t ubuntu@hermes-hub '...'` user-terminal command as the step that needs it.
- The window and `cwd` belong to the user's Mac, even from a hub chat. For a reviewed script already on the hub,
  omit the hub `cwd` and run `ssh ubuntu@hermes-hub 'cd <checkout> && <clean-tree/exact-SHA guards> && <script>'`
  through `run_in_user_terminal` (name the user: the Mac's default login for the bare alias is refused with
  `Permission denied (publickey)`); do not copy it to the Mac merely to execute it back on the hub. Stage files with
  `tailnet_copy` only when the command actually needs local Mac files. For a hub-held script that must run
  as root on a THIRD host the Mac can reach (e.g. the mini), `tailnet_copy put` it to the Mac's `/tmp`, have the
  window print its sha256 next to the expected one, `ssh <host> 'cat > /tmp/x' < /tmp/x`, then
  `ssh -tt <host> 'sudo ... > out; rm -f /tmp/x'`, copy the output back to the Mac, and `tailnet_copy get` it;
  passing a hub path to the window fails because the path does not exist on the Mac. `tailnet_copy get` lands at
  `~/.hermes/tailnet/files/<local_name>` on the gateway (its result prints no path); read it there, since a
  `find ~/.hermes` for it times out on the evidence tree. In zsh, write SSH options inline rather
  than in an unquoted variable, which does not word-split.
- `ssh host 'cmd'` runs a non-login shell whose PATH lacks `~/bin` (the hub's `gh`) and `~/.local/bin` (`uv`,
  `ruff`). Start every owner-route hub command with `export PATH=$HOME/.local/bin:$HOME/bin:$PATH;`: a `git push`
  runs the pre-push `scripts/check`, which refuses without ruff and fails the push. A script that
  resolves tools with `which` / `shutil.which` passes under the agent's own terminal, then refuses mid-apply on the
  owner route. Before running a reviewed hub apply this way, check that the package pins absolute tool paths, or
  that its read-only `check` exercises the same lookup. On a hub, also wait for the core-update drain to end before an apply: a drain restarts owner gateways, so the
  owner check fails or the apply rolls back. Test `[ -e ~/.hermes/core-update/drain-hold ]` (it follows the link):
  the path is a symlink to an episode file and is deliberately left dangling when the drain ends, so waiting for
  the path itself to disappear never finishes.
- Remote hosts too: `ssh -t <host> 'sudo ...'`. When the SSH key is refused, run
  `ssh-copy-id -i ~/.ssh/id_ed25519.pub <user>@<host>` there.
- Get a go-ahead in chat first for anything destructive: the window runs the command at once, with no y/N step.
  For an approved destructive apply, run the read-only checks as their own window first, then make the apply
  script re-check its bound state (plan hash, state serial) itself and wait for a typed phrase
  (`printf ... >/dev/tty; read -r ans </dev/tty`): another chat can apply between your two windows, and the
  in-script guard is what stops a second apply.
- In a multi-line `bash <<'EOF'` command, give every `ssh`, `aws` and `terraform` call `-n` or `</dev/null`:
  `ssh` reads the heredoc as its stdin and silently swallows the remaining script lines (exit 0, steps missing).
- Never background a job inside the window (`nohup ... &`, `disown`): it dies when the window's command returns and
  leaves no log, while the tool reports exit 0. Run it in the foreground with a long `wait_s`; when the call times
  out the job keeps running, so keep waiting with its `job_id`. Say a retry is running only after reading its log.
- ask-gate refuses a final reply that hands such a step back.
- The `user-terminal` plugin's `pre_tool_call` guard (`ask_command_guard.py`) refuses `kanban_ask_human`, `inbox_post`
  (`ask.action`), `action_request` and `session_outcome` asks that tell the owner to run or paste a command (sudo, a command
  in a code span, "run:", "in your terminal"). The refusal means: call `run_in_user_terminal` yourself, block the card only
  on its `job_id`, and file a human ask only for a true decision or a GUI/physical step with no command in it.

## Chrome steps

- Before asking the user to do anything in the Chrome that `browser_exec` drives (sign in, 2FA, captcha, click,
  approve), bring that window and tab to the front with `browser_focus` (deferred: `tool_call` name
  `browser_focus`, optional arg `match` = a URL/title substring).
- Say the tab is already in front only when `browser_focus` returned the tab you are asking them to use. A `match`
  that hits no tab returns `focused: false` plus the open tabs: open the page first, then focus it.
- `browser_focus` can return `focused: true` with `shown_on_main_display: false` / `app_activated: false`: the
  agent Chrome is on a gateway's virtual display (hub: Xvfb `:99`) and the user sees nothing. Never say "it's in
  front" then; open the private noVNC view on the user's Mac instead (`references/hub-chrome-viewer.md`).
- If the user says they can't see the window or page, or reports a sign-in error without naming the site, look at
  the browser (`browser_cdp` `Target.getTargets`, then read the tab's text) before you answer. Never ask "which
  sign-in?" or repeat the ask unchecked. An OAuth callback showing "invalid state" usually means the login page was
  opened too long ago: decode the callback's `state` (base64 JSON with `exp`), navigate the tab to the app's own URL
  for a fresh login, and ask them to finish within its validity window.
- Judge a sign-in as done from the browser (URL past the login host, Access/session cookies present), not from
  the user's "Done" or "don't see it" on an earlier prompt.
- The browser-focus plugin also focuses automatically for sign-in/sign-up pages and for replies that name the page
  they ask the user to use. Don't skip the call on that assumption.
- When the user is done there, send the window back with `browser_focus` `{hide: true}`. A sign-in tab hides itself
  once the login completes, and shown windows auto-hide after 20 min.

## Another Mac's GUI

- Before asking the user to click a permission prompt on another Mac ("X would like to access...", Allow/OK), try
  it yourself: `tool_call` name `remote_approve_dialog`, args `{host}` (hosts: `remote_screen_hosts`). It only
  approves allowlisted requesters and refuses password prompts. If it returns `blocked` or `click_ignored`, ask the
  user, with the Screen Share button it gives you.
- To look at or click anything else on another Mac, use `remote_screenshot` / `remote_input` (all deferred: call
  via `tool_call`, no search needed). Never type a password or code with `remote_input`.
- Whenever you ask the user to do something in another Mac's GUI, put a clickable Screen Share button next to the
  instructions: a standalone `::screenshare{host="verified-host-or-ip" label="Computer name"}` directive, not
  inside a code fence.
- Discover and verify an address that is reachable from the user's local Desktop. Never invent one, and never
  assume a gateway-only SSH alias resolves there. Use a DNS name or IPv4 address, optionally with a port; the
  button does not support IPv6.
- The button opens Screen Sharing on the user's local Desktop through its client OS, even for a remote-gateway
  chat. Never launch it on the remote gateway, and never auto-open it without a click. If the target is not a Mac,
  or the client lacks a VNC handler, say so and explain the right remote-desktop fallback.
- Commands still go through `run_in_user_terminal`. Screen Share is for GUI interaction, not a substitute for the
  command approval flow.
- A macOS Automation prompt ("... wants access to control Terminal") in front of a `run_in_user_terminal` window is
  ONE human step: "click OK, then type the password in the window that opens". The job waits `awaiting_consent` and
  opens the window by itself after the click (retries every 15 s until max wait). Keep waiting with its `job_id`;
  never add "unblock the card" or "reply done" so an agent retries (coach `consent_relay` holds that reply).
- When the user answers "done" on a password/prompt step but the result is still absent, don't just re-ask. First check
  that their input actually reached the prompt: look for auth attempts (`log show --last 60m --predicate 'process ==
  "sudo"'`), and `sample` the app hosting the prompt. Terminal.app whose main thread sits in
  `CA::Context::commit_transaction` at 0% CPU (and `open -a Terminal` fails with -1712) is hung and swallows every
  keystroke; the user sees a beachball. If `ps -t <tty>` shows the stuck prompt is its only session, kill Terminal,
  reopen the same `.command` file with `open`, confirm a fresh `sample` is idle in `_BlockUntilNextEventMatchingListInMode`,
  then ask once more for the password in the new window.

## Inbox posts

- The Inbox is only for a decision only the user can make. Anything an agent can fix (red CI, a broken job, a stuck
  card) is a Kanban card, never an Inbox card, and never both for the same thing. Monitors and crons follow this too.
- Post when you find something worth doing that needs the user's go-ahead while they are not in the conversation
  (cron jobs, Kanban workers, audits). Use `inbox_post` (deferred: `tool_call` name `inbox_post`, no search
  needed) with:
  - `title`, and `body` (what you found, with evidence);
  - `accept_prompt`: a self-contained instruction that runs on "Do it";
  - a stable `key` for recurring findings;
  - `ask={interaction, why_human, action}`. `interaction` is one of approval | credential | publish_as_david |
    physical | preference; `why_human` says why only the user can do it; `action` is the exact thing they do.
- A post without `ask` is refused (`ask_missing`), and the error shows the shape. Repost with `ask`, or use a Kanban
  card if an agent can do the work.
- A Kanban worker whose card has a `human_request` gets `ask` filled in from it automatically.
- Don't post status or finished work. Exception: a recurring summary the user explicitly asked for. Give it its
  own resolve-typed card type and a dedicated poster in `~/.hermes/inbox/posters.yaml` (JSON:
  `{"<poster>": {"owner": "cron", "allowed_types": ["<that type>"]}}`), or it is refused `poster_unregistered`.
  Keep status/defect words out of its title ("sent to", "failed", "stuck"): agent-owned titles are matched
  against them and refused `content_status`. Dry-run with `ask_contract.reason(...)` from `~/.hermes/plugins/inbox`.
  Write "the user asked for this; exception to the no-status rule" in the posting code, the skill and the cron
  prompt: unattended runs otherwise apply the general rule and strip the post out.
- The noise breaker: the inbox refuses a poster whose last 3 cards the user archived untouched, and files a card to
  fix that poster.

## Reading the answer

- A bare "go" / "yes" after a reply that recommends several decisions approves all of them. Act on each one. Don't
  take it as approval of only the first and re-ask the rest: that costs the user another round trip.
- ask-gate's injected "already answered or dismissed" list prints each recorded answer after `->`. If runtime provenance or `core.runtime_notice` identifies a notice, it is not a user answer: keep the ask open and never act on it as decided. The text fallback recognizes leading `[`/`<`, or Unicode `So`/`ℹ` followed by an optional variation selector, whitespace and `[`. If a notice leaked through, fix the gate's check (`hermes-mods-repo-plugin-design`).
- Use `session_outcome(kind=decide)` tiles for asks that may wait: `clarify` returns `cancelled` if the user sends another message first. A tile gone from open asks was answered:
  find its receipt in "Canonical user decisions" before re-posting. Never re-call `session_outcome(kind=decide)` for a
  still-open question: each call mints a new request the user sees as a duplicate.
- A decision receipt for an answer you already acted on (recorded it in a commit or card before the receipt came):
  verify the effect is live (remote head, comment id), then go acknowledged → reserved → applied with that existing
  evidence. Do not redo the effect to "apply" it.
- Passing the user's answer on to a card that asked them: post it with `kanban_comment(relays_user_message=true)`
  (another gateway: `cross_task action=comment relays_user_message=true`), once per answer, from the chat the user
  answered in. Only that mark tells the card's no-progress budget a person answered; a plain comment or a bare
  unblock counts as an idle run, and five such runs stop the card. A `no_progress_relay_suspect` event on a card
  means an answer was relayed without the mark: re-post it marked.

## Done means

- [ ] An optional offer is worded "Optional: I'll keep X; say if you want Y." in a plain sentence, never under a
  "Decision for you:" header or as an `action_request`, and is not restated next turn so no spurious For-you request
  opens and the chat is not painted red. A choice that really blocks you gets a direct question instead ("Should I add it? yes/no").
- [ ] No `action_request` wraps a future step ("once the build is on your phone…"): its prerequisite is verifiably done now, else it's a plain sentence. Re-check every reply, not just the first.
- [ ] No reply asks the user to paste or run a command; `run_in_user_terminal` was used instead.
- [ ] No reply restates an open ask outside the ask itself, as a bare reminder ('… still need you') or as a line in a status or batch reply's 'waiting on you' list: the open tile already shows it. ask-gate refuses such a reply; delete the line (or re-send unchanged only if it is a different decision), and mention the ask again only with a new fact: a status change, deadline or cost.
- [ ] Every Chrome ask came after a `browser_focus` that returned that tab shown on the user's display (else the noVNC view was opened).
- [ ] Every other-Mac GUI ask tried `remote_approve_dialog` first (for prompts) and carries a verified `::screenshare` button.
- [ ] Every Inbox post is a user-only decision with `ask` set; agent-fixable work went to a Kanban card.
