---
name: try-to-unblock
description: "Use when a card seems to need David. Try agent fixes first."
version: 1.0.0
author: daveey
license: MIT
triggers:
  asks:
    - "this card is blocked on me, can you just handle it?"
    - "get all the cards here unblocked using your best judgement"
    - "why is this waiting on me?"
  not_for: "writing the card once escalation is decided (use generate-unblock-card); a card waiting on another card or a schedule (parents / kanban_schedule)"
metadata:
  hermes:
    tags: [kanban, blocked, human_request, unblock, escalation, decision]
    related_skills: [generate-unblock-card, kanban-orchestrator, kanban-worker, asking-the-user]
---

# Try to unblock it yourself first

A blocked card costs David attention every time a summary renders it. Before one exists, prove that no agent
can clear it. When auditing an automated escalation, trace the actual producer: internal database calls do not
run tool pre-call hooks or load these skills. A timeout, quota failure, offline owner or absent subscriber proves
a delivery/recovery problem, not human-only authority. Keep agent custody and the original answer probe; never
copy an internal handoff into a human_request merely because the owning chat did not answer. The bar is **certainty**: if you are not sure David is needed, he is not. Do the work, apply your
recommendation and say how to reverse it.

Before any `action_request` approval for work in a goal David already approved, run rung a2/a3 first: a
no-deploy, no-spend build card for an approved design is self-unblocked, never an approval request.

Run this every time you are about to:
- publish an `action_request` approval/choice, or route a plan "to David" through another session;
- call `kanban_block` with a `human_request`, or `kanban_create(initial_status="blocked", human_request=...)`;
- relay or re-file an existing blocked card's ask (a session summary, a red sweep, a "Needs you" list);
- end a turn saying something "needs David".

Spend the thinking here. Write the reasoning down in the card's comments (step 5), not in your head.

## Red-session unblock instructions

When the session says “waiting for you” but no unblock card is visible, start with `hermes kanban chat-tasks <chat-id> --json`; filter for triage/blocked rows, retaining gateway, ID and `human_request`. A local-only notice can show every card done while remote origin-linked cards remain held. Read each held card's newest comments on its home gateway before choosing recovery. Resolve already-authorized work and verify the disposition; for a stale ask, use the metadata-only removal below rather than merely commenting that approval exists. Report separately what resumed and what remains held without a user decision. Only genuinely human-only actions get a visible request with recommendation, consequences and unblock/archive meanings. Before archiving, check reverse dependencies and preserve unfinished delivery. Lane pressure alone is not a human-only permission ask.

## 1. Restate the blocker in one sentence

"The card cannot finish because ___." Name the concrete missing thing: a credential, a click on a specific
machine, a choice between named options, money, a permission, another person. If you cannot fill the blank with
something concrete, the card is not blocked on a human. It is unclear work. Re-plan it, don't escalate it.

## 2. Check the premise is still true (live, not from memory)

Read the card's newest comments and runs, the linked PR/CI, and the actual state the blocker refers to (process
alive? file present? token valid? PR merged?). Many asks are already answered, already done, or about a process
that no longer exists.

Match a delayed notice to its exact run or stop before acting. Compare failed-run timestamps with the current
run and newer disposition: a launch failure delivered after a successful replacement is not a new failure.
For a blocked notice, compare the newest block and human_request; an agent CLI block may say `actor: user`.
If superseded, return the existing disposition or replacement-run evidence without another waking comment,
renewal or restart. Successful retry proves resumed execution, not permanent repair. For repeated-park alerts,
compare the actual questions and intervening decisions; a reused fingerprint does not prove an unchanged premise.

Before writing an ask, look for one that already exists. A decision card the owner filed (named in the newest
comments, or a blocked card whose evidence cites this card) is the ask: point at it and never file a second one,
because two asks split David's answer. A live owner chat holds release: message it instead of asking David. Live
means an unreleased link of any kind (`created` counts) to a session with recent `last_activity_at`. Don't go by
`ended_at`: `ws_orphan_reap` leaves it set on chats still in use. A failed `cross_session` send ("no connected
Desktop can reach") only means the message didn't arrive; the owner is not dead. Read the session's
`last_activity_at` in `~/.hermes/state.db` and the card's newest events before filing anything: an owner who is
still active often renews within minutes of its own stop notice.

For a dirty/frozen live checkout (`~/code/hermes-mods`, stalled `mods-pull`, disabled `hermes-core-update.timer`),
check open Aurora cards and open PRs (`gh pr list`, e.g. `hub-overlay/*`) first; if an active card or PR series
already owns publishing/cleaning the diff, attach via `kanban_schedule` (`wake_on_card`) instead of filing a
duplicate A/B decision ask.

For an authorized continuation, run `hermes kanban release <id> --runs <allowance> --note '<goal and boundaries>' --json`
from the owning chat; it records the mandate, renews applicable scope/budget and promotes. Read the stop and ledger
first, preserve historical usage, and verify the resulting state. Do not escalate to a human terminal merely because
a worker could not renew: the owning chat can release under its existing mandate. If this chat lacks authority,
route to the recorded owner. Before a terminal fallback, read the refusal's authentication contract: a window
cannot turn an agent-origin request into an authenticated operator. `allowance_exhausted`, `allowance_in_force`
and `budget_limit_in_force` refuse every agent path, including a `run_in_user_terminal` release and an agent
release after a `relays_user_message` comment quoting David's "release": his chat yes is not the release. Before offering Release, compare the refusal with newer owner dispositions: a genuine exhausted allowance does not override a later decision retaining incomplete work with no renewed ask. If continuation is still requested, run `kanban_offer_release` (returns `already_offered` if stamped) and direct him to its Release control; otherwise use the stale-ask removal below. Use the supported route in
the `kanban-orchestrator` skill's board-write fallbacks reference, section “Identity-sensitive release”.
A fresh authenticated owner mandate, exact-episode `renew-scope`, then `promote` is the explicit alternative;
comments or UI choices alone do not release it.
Before offering or advising Release, read `actionability.private_restrictions`. A Release renews only the newest scope episode, so an older `capability_unavailable` / `restriction_unattributable` entry survives it and the next run stops at once with `execution_restricted`. To find the real blocker, look up the `decision_retained` event whose `payload.episode_uid` matches that entry's `source_uid`. Its `disposition.summary`/`next_step` names the missing capability or decision. Route that to the owner. Use `hermes kanban release <id> --capability-episode <uid>` (repeatable) only once the capability actually exists.
`allowance_invalidated` (the reviewer allowance was voided when the card was re-homed off a dead worker) refuses
every release, including the human Release click, and `kanban_offer_release` returning `already_offered` changes nothing. Don't offer it to David.
Read the card's PR live: if it has merged, have the recorded owner chat either complete the card (remaining gate passes)
or file a fresh successor that carries the remaining acceptance, re-point the children to it and archive the old card.
Message that chat with `cross_session`; the card holds every child until it is disposed of.

On `budget_decision_unread`, read the listed comments and retry with the exact `--seen` ID requested by the refusal.
Do not use your newer handoff comment or the maximum comment ID: the gate acknowledges the newest qualifying
foreign decision, not necessarily the newest comment on the card. A refused call has not released the card; after
success, read back state before retrying anything.
Write the mandate for the goal ("land PR N and complete this card"), never the next step: each ship gate is new,
so a step-sized mandate stops at every one and costs a full owner round-trip per gate. Put ship's follow-ups
(below) inside the round. Review CHANGES, red CI, fixable findings and in-scope design corrections are work to finish, not new scope stops; obtain independent review of the revised approach and continue. Use supported tools when a single tool-policy call is refused. Keep stop conditions closed: provider safety refusal, a human-only physical step, the same error three times, or the authorized run budget; preserve independently enforced holds. Park CI/deployment waits on their actual event instead of spending status-only continuations. Never edit the mandate
after renewing, because its digest is frozen: put a clarification in a new comment, then promote.
If a renewal's landing path ends in `hermes-core-wt ship`, name filing ship's reviewer card in the mandate
(`core-wt-review-request.json`, linked as the card's parent). A worker on a non-default board cannot file it
(`placement_unavailable`, then `board_pinned`), so it stops as same-error-three-times. The owning chat files the
review card itself on `default` with idempotency key `core-wt-review:<repo>#<pr>:<sha>`, then releases the card to
wait for the verdict. Ship rejects a same-card review with exit 3,
and a nearby "no new cards" line will otherwise stall the worker on a decision request. Name ship's proof upload
too: from a worker, ship exits 1 until its emitted pre-land proof is uploaded with the `kanban_attach` tool (CLI
attachment writes are fenced), so list that upload plus the identical ship rerun under "not stops". Likewise ship
exits 1 on unanswered non-blocking review points until rerun with `--review-reply "<answers>"`; list that too.
Its detector also counts the I/O word ("nonblocking open", O_NONBLOCK), so approving reviews of file-handling
code trip it: check each counted point against the head and quote the per-point answers verbatim in the mandate.
Measure a dollar cap from the comment that set it: sum `usage.cost_usd` over the card's `worker_result` events
created after that comment. The spend-budget window and older totals start earlier, so they overstate it.
After a budget grant, inspect actual claim diagnostics: a fresh-window grant can promote while cumulative
claim accounting still says `spend_budget_exhausted`. Have the recorded owner reconcile the supported budget
limit against already-counted usage plus the authorized increment; preserve history, then verify worker binding
and fresh heartbeat, not `ready` or a leftover current_run_id. If `release` says `not_held`, run
`hermes kanban why <id>` and inspect the latest run. For reclaimed-lease triage with no remaining hold,
use `kanban_unblock` after reading newer comments, then verify a new claim/spawn; no budget renewal is needed.
Use `hermes kanban resume <id> --reason <why this owner continues THAT PR>` only for an observed
`respawn_guarded active_pr` hold: a published PR alone does not make `resume` applicable.
The owning chat is an unreleased `created` link, even an archived chat: wake it with cross_session. A shepherd or
desk chat never qualifies, and `origin_session=None` does not mean the card has no owner: read `task_chat_links`.
Never file a core card for an "orphan" release; if renew-scope is not installed yet, wait on the card shipping it. Test each option you would offer against the card
first. Completing it promotes its waiting children. Archiving a safety-refused card does not: the Board keeps
refusing its children (see the withdrawal rule under rung g). Re-scoping or promoting a safety-refused card is
refused.

For an age-generated closeout ask, compare its own scope/evidence with the latest owner disposition: it may quote an earlier ask-removal reason as justification for asking again. A retained-incomplete decision is not missing direction. Reuse an existing correction comment; otherwise record it once. Withdraw only the obsolete `action_request`, then run
`hermes kanban block <id> --metadata-only --human-request null '<reason>'` and read back `human_request`, status and current run. A correction comment alone leaves the ask live. Preserve independent holds: metadata removal is not release, budget renewal or a wake-setting change.
Distinguish **approval received** from **approval applied**: an authenticated approval can remain reserved/unapplied
while the native release gate still holds. Preserve its reservation and exact limits; clear the duplicate ask,
not the approved operation. Unblock only after the required application is verified. Otherwise retain the hold
and route application repair, not another approval request. Report “ask removed; work still stopped” rather than
claiming release.
When a parent and its child carry the same ask, keep it on the card that must finish first (the child cannot run
before its parent) and clear the other one.

Before a Mac permission ask, inspect existing grants (`references/macos-permission-grants.md`). Before declaring phone testing human-only, separate metadata access, developer-service reachability and actual input semantics (`references/physical-device-capability.md`); one unavailable discovery API does not rule out existing authorized routes.

## 3. Walk the self-unblock ladder

Stop at the first rung that works. Each rung is something agents may do without asking.

| Rung | Question | Typical resolution |
|---|---|---|
| a. Standing approval | Does an AGENTS.md rule, memory, or an earlier answer from David already cover this class of action? (e.g. "decide and proceed", merge-when-green, Hermes reversible fixes, GPU up to $25, "get all cards unblocked using your best judgement") | Apply it; cite the rule in the comment. |
| a2. Inside an approved goal | Is this a sub-plan, next phase or new approach for a goal David already approved, within its limits and exclusions (same budget, permissions, safety, acceptance)? Labels such as "needs separate approval" on a card, `executionAuthorized=false` on an earlier answer, a peer saying "I'll put it to David", a runtime nudge to "publish action_request", or a brief that says "on a miss, bring David the stop-or-continue decision" are NOT evidence he is needed. If you recommend Continue, apply it at this rung. Only a Stop recommendation (giving up the goal) or a change to acceptance or budget reaches rung g. A prerequisite in another repo that the approved acceptance cannot be met without (no deploy, spend or new permission) is also inside the goal: a "repository: X only" or "one card" limit bounds the approved card's own changes, not the prerequisites its acceptance needs. File the prerequisite card (search for an existing owner first), link it as the card's parent and keep the full acceptance; don't ask David to widen the repo limit. Write follow-up briefs the same way: file the David ask only on a Stop or a change recommendation. | Get an independent review of the plan, then build it; tell David after, in one line. Don't publish an approval request. |
| a3. Next phase after a finished design | Is it "build what the approved design specifies" (an implementation card, tests only, on existing workers, no deploy, no new spend or authority)? An early "design first, not authorization to implement now" bounds the design phase; once the design is delivered and reviewed, building it inside those safety limits is the goal continuing, not new scope. | File the build card yourself with the design's limits as its exclusions; tell David in one line. Ask only if the build needs a deploy, spend, new permissions or a changed acceptance bar. |
| b. Agent-decidable pick | Is it a choice between options that stays inside the card's limits (no real money, credentials, write/admin permission, other people, safety, irreversible effect, acceptance threshold)? | Pick your recommendation, apply it, comment how to reverse. |
| c. Credential/access | Is the missing capability worker-local or genuinely unavailable to the owning chat too? | Check existing authorized owner routes before escalating. For Mac-local inspection blocked on remote transport, discover the authenticated Desktop gateway with `cross_session(action="list")`; use its returned gateway name, not an SSH alias. Reuse an existing native owner or place a bounded local read-only helper there. Preserve the remote-policy refusal and no-restart/UI-interaction limits. Return raw evidence to the original card for independent verification; native activation alone does not satisfy full UI acceptance. |
| d. Do it differently | Does a different route reach the same acceptance without the blocked step (another host, a test fixture, a read-only proof, a scratch environment, a smaller scope)? Not for a provider safety refusal (`safety_refused`): rewording, promoting, splitting the same work into a new card, or letting the dispatcher's own "retrying unchanged" fallback (`safety_fallback_retry`) finish on another provider is routing around it; "unchanged" does not make the fallback an option. Promote is refused, and the split card's worker stops it as `scope_stopped`. | Re-plan on the card and continue. On a safety refusal, go to rung g: David picks between applying for provider access and dropping that approach for a different design. |
| e. Someone else's work | Is it waiting on another card, CI, a deploy or a time? | `parents=[...]` or `kanban_schedule`, never a human block. |
| f. Human-only, but automatable handoff | Does it need David's hands only to type a password or click a dialog? | `run_in_user_terminal` / `remote_approve_dialog` / `browser_focus` (asking-the-user). That is a live step, not a parked card. |
| g. Scope/acceptance change | Does finishing require lowering the card's acceptance criteria, spending beyond budget, or giving up the goal? A "keep acceptance or waive it" pick where you recommend keeping it is not an acceptance change, and neither is a no-soak/no-more-runs limit set by an operator or spend reviewer that blocks the original acceptance. The owning chat lifts that limit narrowly and records a bounded decision (ask-gate refuses the ask as `owner_recommendation_hold`). | Only this rung, and true human-only steps (physical device, his own re-auth, publishing as him, other people), justify a card. |

### Bounded repeat attempts: the creator or orchestrator decides

**Renewing a spent bounded-attempt limit is not a David ask** when ALL five conditions hold:

1. It is the same kind of action David already approved once for this goal; cite that prior approval.
2. It is cheap: no spend over the standing $20 limit, no rented compute. Repeats do not reset or multiply
   the standing budget; keep cumulative spend inside the approved envelope.
3. It is bounded in time and reversible, with any temporary task-private grants removed and their removal
   read back afterwards. State the time bound and cleanup/readback plan before each attempt.
4. It adds no new OS/TCC permission, credential, or acceptance change, and does not wake or reconfigure a display.
5. It is not destructive.

**The card's creator or orchestrator decides with a `kanban_comment` citing the prior approval, and the card
continues; do not ask David to renew the attempt limit.** If you are the worker rather than that decision owner,
route the pick to the creator or orchestrator, not to David. Record the bound, spend check, reversal/cleanup plan
and repeat count in the comment. Release only the exhausted attempt-limit hold through the supported owner
route; preserve independent safety, spend and permission holds. A comment is not a bypass of runtime guards.

**Loop guard:** stop repeating and comment after 3 repeats of the same failure with no new fix in between.
Name the failure, attempts and evidence; have the creator or orchestrator re-plan or supply a new fix before
another attempt. Exhausting this guard alone is not a David ask or permission to lower acceptance.

**Still David-only:**
- Typing a password or unlocking a Mac.
- Physical clicks on OS permission prompts that agents cannot do.
- New permission classes.
- Spend above the standing limits.
- Acceptance changes.
- Destructive or irreversible steps.

**Pitfall / not for generate-unblock-card:** do not write "Only you can: expand the … limit you approved"
for repeat attempts meeting all five conditions. That is an agent-owned continuation decision, not a human-only
permission; resolve it here before loading generate-unblock-card. If a condition fails, identify the actual new
authority needed rather than treating every spent attempt as a new approval request.

## 4. Decide

- **Resolved at rung a–f** → do it now. Comment on the card: `try-to-unblock: resolved at rung <x>: <what you did>;
  reverse with <how>`. Release only the resolved hold and read back state; preserve independent spend/safety holds.
  Retitle a resolved decision card to
  the work it now owns (`hermes kanban edit <id> --title …`): task notices and chat task lists quote the title, so a
  question title keeps reading as an open ask to David.
- **Rung g** → you are certain David is needed. Write down, for the next skill:
  - the one-sentence blocker (step 1);
  - what you checked (step 2) and what you tried and why each failed (step 3), in plain words: the card's
    why_human says "Tried: …", never "rung a/b/…" (rung letters belong only in your trail comment);
  - the decision David actually owns, phrased as a question he can answer without reading the card's history.
  Then load **generate-unblock-card** and file the card with it.
- **Rung g already answered on a safety-refused card** (a `⏸ … Provider safety refusal retained` notice) → ask no
  one, and nothing promotes, renews or re-files the refused work (rung d). Check that a card carries the recorded pick.
  A decision card's worker only records it, and the owner can read "the decision card is running" as "the pick is
  being carried out". Until a card carries it, every child of the held card waits forever. For a different-design
  pick, the owning chat files the design as its own card (none of the refused approach). It links that card as a
  parent of each child waiting on the held card, and adds a `parents=[that card]` follow-up that archives the held
  card. The held card stays as the record: archiving withdraws it and never completes it. If no card carries the
  pick, message the owning chat. A non-owner never files the carrier itself. If the held card's own deliverable
  already shipped through another card, the owning chat archives it itself after a live read: the merge SHA on the
  hub core, exact-head CI on it, and no unpublished commits in the held card's workspace (`git cherry` against main).
  The trail comment names what stays unclaimed. Archiving releases none of its children: the Board never counts a
  safety-restricted parent as satisfied, even archived (hermes-hub `transitions.ts` `parentsSatisfied` →
  `restrictedPending`). For each child that needs only what another card delivered, `kanban_link` that done card,
  then `kanban_unlink` the held card, and say so in a comment on the child. Leave children with their own holds to
  their owners, noting the edge on their release card. Until core matches the Board (t_01a2060b18ab218d), core keeps
  promoting such a child and the Board keeps demoting it (`claim_rejected parents_not_done`), so re-point in the
  same turn as the archive.

- **David answers the ask** → before writing his verdict or acting on it, re-read the held card's live status
  (`hermes kanban why <id>`). His other chats may have disposed of it minutes earlier, for example by archiving it.
  If they did, his two instructions conflict: record his new answer as evidence only, tell him the card's current
  state, and offer the reversal. Don't act on the archived card, because each write there then needs a
  correcting comment. Once the source is archived, the system moves its spend-stop escalation card to triage,
  where `kanban complete` refuses it ("unknown id or terminal state"). Close it with `hermes kanban archive <id>`
  and withdraw its `action_request` asks.
- **The answered card is homed on another gateway** (`worker-a1/default/default/t_…`) → relay the answer with a
  plain `kanban_comment`: `relays_user_message=true` is refused on origin comments. Then read the card's status
  back. An answer that is delivered does not resume a blocked card on a worker board, and hub `kanban_unblock` reports
  that remote card as unknown. Unblock it on its home gateway with `~/.hermes/bin/hub-worker-exec <worker> --
  <script>`, where the script runs `hermes kanban --board <b> unblock <id>`. Withdraw any duplicate card-derived
  `action_request` for the same ask.

## 5. Verify and report the disposition

Record a new disposition once on the card and read it back. Reuse that receipt for duplicate notices;
additional waking comments restart settled coordination.

Report the changed gate, its evidence and what remains. Check only applicable criteria; N/A is not passed.
Do not reload unrelated skills to count checklist footers: those counts add no execution evidence.

## Done means
- [ ] The concrete blocker was checked live.
- [ ] The disposition records the successful rung and relevant failed alternatives; stop at success.
- [ ] Readback proves the reported outcome: a post-promotion `claimed` event for resumed execution, a valid
      persisted human request, or stale-ask removal with independent holds preserved. Keep scope renewal,
      queue readiness, execution and acceptance separate. A verified renewal followed only by `ready` means
      "scope renewed; queued; execution unverified", not an all-passed unblock.
